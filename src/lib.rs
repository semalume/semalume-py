use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};
use semalume::format::{
    apply_edits, format_document, format_on_type, format_range, FormattingModel,
};
use semalume::present::{
    presentation_value, render_docx, render_docx_xml, render_editor_tokens, render_latex,
    render_pdf, StyleContext,
};
use semalume::semtokens;
use semalume::{serialize, AppearanceProfile, Lexicon, PositionEncoding, ThemeArtifact, Vocabulary};

mod models;
use models::*;

pyo3::create_exception!(semalume_py, EngineError, PyException);
pyo3::create_exception!(semalume_py, SchemaError, EngineError);
pyo3::create_exception!(semalume_py, ChecksumError, EngineError);
pyo3::create_exception!(semalume_py, CompatibilityError, EngineError);
pyo3::create_exception!(semalume_py, GrammarError, EngineError);
pyo3::create_exception!(semalume_py, InputError, EngineError);
pyo3::create_exception!(semalume_py, NotFoundError, EngineError);
pyo3::create_exception!(semalume_py, MissingArtifactError, EngineError);
pyo3::create_exception!(semalume_py, InvalidArtifactError, EngineError);
pyo3::create_exception!(semalume_py, IoError, EngineError);

fn error_class_for_code(code: &str) -> &'static str {
    match code {
        "io" => "IoError",
        "json" | "artifact_kind" | "unsupported_schema" | "missing_field"
        | "invalid_manifest" | "unsupported_manifest_schema" | "invalid_canonical" => "SchemaError",
        "checksum_mismatch" | "blob_checksum_mismatch" | "artifact_checksum_mismatch" => {
            "ChecksumError"
        }
        "runtime_incompatible" | "vocabulary_version_mismatch" => "CompatibilityError",
        "grammar_pairing" => "GrammarError",
        "artifact_not_installed" => "MissingArtifactError",
        "unknown_entry" | "unknown_language" | "unknown_document" => "NotFoundError",
        "invalid_theme" | "invalid_lint" => "InvalidArtifactError",
        "parse_failed" | "invalid_delegate" | "invalid_edit" | "version_constraint"
        | "lock_mismatch" | "unsupported_encoding" => "InputError",
        _ => "EngineError",
    }
}

fn python_error(error: semalume::SemalumeError) -> PyErr {
    let code = error.code();
    let message = error.to_string();
    let payload = error.payload();
    let payload_json = payload.to_string();
    let details_json = payload["details"].to_string();
    let raised = match error_class_for_code(code) {
        "IoError" => IoError::new_err(message),
        "SchemaError" => SchemaError::new_err(message),
        "ChecksumError" => ChecksumError::new_err(message),
        "CompatibilityError" => CompatibilityError::new_err(message),
        "GrammarError" => GrammarError::new_err(message),
        "InputError" => InputError::new_err(message),
        "NotFoundError" => NotFoundError::new_err(message),
        "MissingArtifactError" => MissingArtifactError::new_err(message),
        "InvalidArtifactError" => InvalidArtifactError::new_err(message),
        _ => EngineError::new_err(message),
    };
    Python::attach(|py| {
        if let Ok(json) = py.import("json") {
            if let Ok(loads) = json.getattr("loads") {
                let value = raised.value(py);
                let _ = value.setattr("code", code);
                if let Ok(payload_obj) = loads.call1((payload_json.as_str(),)) {
                    let _ = value.setattr("payload", payload_obj);
                }
                if let Ok(details_obj) = loads.call1((details_json.as_str(),)) {
                    let _ = value.setattr("details", details_obj);
                }
            }
        }
    });
    raised
}

fn load_style_context_inputs(
    theme_json: &str,
    vocabulary_json: &str,
    profile_json: Option<&str>,
) -> Result<(ThemeArtifact, Vocabulary, Option<AppearanceProfile>), semalume::SemalumeError> {
    let theme = ThemeArtifact::from_json(theme_json)?;
    let vocabulary = Vocabulary::from_json(vocabulary_json)?;
    let profile = profile_json
        .map(AppearanceProfile::from_json)
        .transpose()?;
    Ok((theme, vocabulary, profile))
}

fn err<E: Into<semalume::SemalumeError>>(e: E) -> PyErr {
    python_error(e.into())
}

#[pyclass]
#[derive(Clone)]
pub struct Token {
    #[pyo3(get)]
    pub offset: usize,
    #[pyo3(get)]
    pub length: usize,
    #[pyo3(get)]
    pub line: usize,
    #[pyo3(get)]
    pub column: usize,
    #[pyo3(get)]
    pub role: String,
    #[pyo3(get)]
    pub modifiers: Vec<String>,
    #[pyo3(get)]
    pub language: Option<String>,
}

#[pyclass]
pub struct TokenStream {
    #[pyo3(get)]
    pub language: String,
    #[pyo3(get)]
    pub entry: String,
    // Python lists are built once at construction; a `#[pyo3(get)]` Vec
    // would clone the whole vector on every attribute access.
    #[pyo3(get)]
    pub tokens: Py<PyList>,
    #[pyo3(get)]
    pub diagnostics: Py<PyList>,
    #[pyo3(get)]
    pub canonical_json: String,
    token_spans: Vec<(usize, usize)>,
}

#[pymethods]
impl TokenStream {
    fn reconstructs(&self, input: &str) -> bool {
        let mut cursor = 0usize;
        for (offset, length) in &self.token_spans {
            if *offset != cursor {
                return false;
            }
            cursor += length;
        }
        cursor == input.len()
    }

    fn errors(&self, py: Python<'_>) -> PyResult<Vec<StreamDiagnostic>> {
        let mut out = Vec::new();
        for item in self.diagnostics.bind(py) {
            let diagnostic = item.cast::<StreamDiagnostic>()?.borrow();
            if diagnostic.severity == "error" {
                out.push(diagnostic.clone());
            }
        }
        Ok(out)
    }
}

#[pyclass(unsendable)]
pub struct Runtime {
    lexicon: Lexicon,
    language: String,
}

fn convert_token_stream(
    py: Python<'_>,
    stream: semalume::TokenStream,
) -> PyResult<TokenStream> {
    let mut token_spans = Vec::with_capacity(stream.tokens.len());
    let tokens: Vec<Token> = stream
        .tokens
        .iter()
        .map(|token| {
            token_spans.push((token.offset, token.length));
            Token {
                offset: token.offset,
                length: token.length,
                line: token.line,
                column: token.column,
                role: token.role.to_string(),
                modifiers: token.modifiers.clone(),
                language: token.language.clone(),
            }
        })
        .collect();
    let diagnostics: Vec<StreamDiagnostic> = stream
        .diagnostics
        .iter()
        .map(StreamDiagnostic::from_engine)
        .collect();
    Ok(TokenStream {
        language: stream.language.clone(),
        entry: stream.entry.clone(),
        tokens: PyList::new(py, tokens)?.unbind(),
        diagnostics: PyList::new(py, diagnostics)?.unbind(),
        canonical_json: stream.canonical_json(),
        token_spans,
    })
}

fn load_compiled_plan_json(
    lexicon: &mut Lexicon,
    json: &str,
) -> Result<(), semalume::SemalumeError> {
    let plan = semalume::compiled::CompiledPlan::from_json(json).map_err(|detail| {
        semalume::SemalumeError::InvalidManifest {
            kind: "semalume.compiled-plan".to_string(),
            detail,
        }
    })?;
    lexicon.register_compiled_plan(plan);
    Ok(())
}

#[pymethods]
impl Runtime {
    #[new]
    #[pyo3(signature = (grammar_json, classification_json, language=None, embedded_json=None, compiled_plan_json=None))]
    pub fn new(
        grammar_json: &str,
        classification_json: &str,
        language: Option<&str>,
        embedded_json: Option<&str>,
        compiled_plan_json: Option<&str>,
    ) -> PyResult<Self> {
        let language = language
            .map(str::to_string)
            .or_else(|| {
                serde_json::from_str::<serde_json::Value>(classification_json)
                    .ok()
                    .and_then(|value| {
                        value
                            .get("language")
                            .and_then(|item| item.as_str())
                            .map(str::to_string)
                    })
            })
            .unwrap_or_else(|| "language".to_string());
        let mut lexicon = Lexicon::new();
        lexicon
            .load_language_from_json(&language, grammar_json, classification_json)
            .map_err(err)?;
        if let Some(json) = compiled_plan_json {
            if !json.trim().is_empty() {
                load_compiled_plan_json(&mut lexicon, json).map_err(err)?;
            }
        }
        if let Some(json) = embedded_json {
            if !json.trim().is_empty() {
                let entries: Vec<serde_json::Value> =
                    serde_json::from_str(json).map_err(err)?;
                for entry in entries {
                    let lang = entry
                        .get("language")
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default();
                    let grammar_json = entry
                        .get("grammar_json")
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default();
                    let classification_json = entry
                        .get("classification_json")
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or_default();
                    if !lang.is_empty() {
                        lexicon
                            .load_language_from_json(lang, grammar_json, classification_json)
                            .map_err(err)?;
                    }
                    if let Some(compiled) = entry
                        .get("compiled_plan_json")
                        .and_then(serde_json::Value::as_str)
                    {
                        if !compiled.trim().is_empty() {
                            load_compiled_plan_json(&mut lexicon, compiled).map_err(err)?;
                        }
                    }
                }
            }
        }
        Ok(Self { lexicon, language })
    }

    #[pyo3(signature = (input, entry=None))]
    pub fn semantic_stream_json(&self, input: &str, entry: Option<&str>) -> PyResult<String> {
        let stream = self
            .lexicon
            .tokenize(&self.language, entry, input)
            .map_err(err)?;
        let loaded = self
            .lexicon
            .language(&self.language)
            .ok_or_else(|| {
                err(semalume::SemalumeError::UnknownLanguage {
                    language: self.language.clone(),
                })
            })?;
        Ok(semalume::semstream::semantic_stream_canonical_json(
            &stream,
            input,
            &loaded.classification,
            &loaded.grammar,
        ))
    }

    #[pyo3(signature = (input, entry=None))]
    pub fn tokenize(
        &self,
        py: Python<'_>,
        input: &str,
        entry: Option<&str>,
    ) -> PyResult<TokenStream> {
        let stream = self
            .lexicon
            .tokenize(&self.language, entry, input)
            .map_err(err)?;
        convert_token_stream(py, stream)
    }

    pub fn precompile(&self) -> usize {
        self.lexicon.precompile()
    }

    #[pyo3(signature = (inputs, entry=None))]
    pub fn tokenize_batch(
        &self,
        py: Python<'_>,
        inputs: Vec<String>,
        entry: Option<&str>,
    ) -> PyResult<Vec<TokenStream>> {
        let requests: Vec<(&str, Option<&str>, &str)> = inputs
            .iter()
            .map(|input| (self.language.as_str(), entry, input.as_str()))
            .collect();
        self.lexicon
            .tokenize_batch(&requests)
            .into_iter()
            .map(|stream| convert_token_stream(py, stream.map_err(err)?))
            .collect()
    }

    #[pyo3(signature = (input, theme_json, entry=None))]
    pub fn render_html(&self, input: &str, theme_json: &str, entry: Option<&str>) -> PyResult<String> {
        let theme = ThemeArtifact::from_json(theme_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        Ok(serialize::render_html(&stream, input, &theme))
    }


    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn present_json(
        &self,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<String> {
        let value = self.present_value(input, theme_json, vocabulary_json, profile_json, entry)?;
        Ok(value.to_string())
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn render_latex(
        &self,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<String> {
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(render_latex(&stream, input, &context))
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn render_pdf<'py>(
        &self,
        py: Python<'py>,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(PyBytes::new(py, &render_pdf(&stream, input, &context)))
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn render_docx<'py>(
        &self,
        py: Python<'py>,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(PyBytes::new(py, &render_docx(&stream, input, &context)))
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn render_docx_xml(
        &self,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<String> {
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(render_docx_xml(&stream, input, &context))
    }


    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn semantic_tokens_json(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<String> {
        Ok(self.semantic_tokens_value(input, encoding, entry)?.to_string())
    }


    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn editor_tokens_json(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<String> {
        Ok(self.editor_tokens_value(input, encoding, entry)?.to_string())
    }

    #[allow(clippy::too_many_arguments)]

    #[pyo3(signature = (input, model_json=None, mode="full", start=None, end=None, offset=None, typed=None, entry=None))]
    #[allow(clippy::too_many_arguments)]
    pub fn format_json(
        &self,
        input: &str,
        model_json: Option<&str>,
        mode: &str,
        start: Option<usize>,
        end: Option<usize>,
        offset: Option<usize>,
        typed: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<String> {
        Ok(self.format_value(input, model_json, mode, start, end, offset, typed, entry)?.to_string())
    }

    #[pyo3(signature = (input, entry=None))]
    pub fn semantic_stream(
        &self,
        input: &str,
        entry: Option<&str>,
    ) -> PyResult<SemanticStream> {
        models::semantic_stream_from(&self.lexicon, &self.language, input, entry)
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, profile_json=None, entry=None))]
    pub fn present(
        &self,
        py: Python<'_>,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<Presentation> {
        let value = self.present_value(input, theme_json, vocabulary_json, profile_json, entry)?;
        Presentation::from_value(py, &value)
    }

    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn semantic_tokens(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<SemanticTokens> {
        let value = self.semantic_tokens_value(input, encoding, entry)?;
        Ok(SemanticTokens::from_value(&value))
    }

    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn editor_tokens(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<EditorTokens> {
        let value = self.editor_tokens_value(input, encoding, entry)?;
        Ok(EditorTokens::from_value(&value))
    }

    #[pyo3(signature = (input, model_json=None, mode="full", start=None, end=None, offset=None, typed=None, entry=None))]
    #[allow(clippy::too_many_arguments)]
    pub fn format(
        &self,
        input: &str,
        model_json: Option<&str>,
        mode: &str,
        start: Option<usize>,
        end: Option<usize>,
        offset: Option<usize>,
        typed: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<FormatResult> {
        let value = self.format_value(input, model_json, mode, start, end, offset, typed, entry)?;
        Ok(FormatResult::from_value(&value))
    }

    #[pyo3(signature = (input, entry=None))]
    pub fn cst(&self, input: &str, entry: Option<&str>) -> PyResult<Cst> {
        models::cst_from(&self.lexicon, &self.language, input, entry)
    }

    #[staticmethod]
    #[pyo3(signature = (theme_json, vocabulary_json, profile_json=None))]
    pub fn render_css(
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
    ) -> PyResult<String> {
        let theme = ThemeArtifact::from_json(theme_json).map_err(err)?;
        let vocabulary = Vocabulary::from_json(vocabulary_json).map_err(err)?;
        let profile = profile_json
            .map(AppearanceProfile::from_json)
            .transpose()
            .map_err(err)?;
        Ok(serialize::render_css(&theme, &vocabulary, profile.as_ref()))
    }

    #[pyo3(signature = (input, theme_json, vocabulary_json, mode="truecolor", entry=None, profile_json=None))]
    pub fn render_ansi(
        &self,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        mode: &str,
        entry: Option<&str>,
        profile_json: Option<&str>,
    ) -> PyResult<String> {
        let theme = ThemeArtifact::from_json(theme_json).map_err(err)?;
        let vocabulary = Vocabulary::from_json(vocabulary_json).map_err(err)?;
        let profile = profile_json
            .map(AppearanceProfile::from_json)
            .transpose()
            .map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        Ok(serialize::render_ansi(
            &stream,
            input,
            &theme,
            mode,
            &vocabulary,
            profile.as_ref(),
        ))
    }
}

// Typed payloads are built from the engine values directly; the JSON
// strings are a single serialization of the same value, never a re-parse.
impl Runtime {
    fn present_value(
        &self,
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<serde_json::Value> {
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(presentation_value(&stream, input, &context))
    }
    fn semantic_tokens_value(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<serde_json::Value> {
        let encoding = PositionEncoding::parse(encoding)
            .ok_or_else(|| err(semalume::SemalumeError::UnsupportedEncoding {
                encoding: encoding.to_string(),
            }))?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let data = semtokens::encode_full(&stream.tokens, input, encoding);
        Ok(serde_json::json!({
            "kind": "semalume.semantic-tokens",
            "encoding": encoding.name(),
            "resultId": semtokens::result_id(&semalume::cst::text_hash(input), encoding),
            "legend": {
                "tokenTypes": semtokens::TOKEN_TYPES,
                "tokenModifiers": semtokens::TOKEN_MODIFIERS,
            },
            "data": data,
        }))
    }
    fn editor_tokens_value(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<serde_json::Value> {
        let encoding = PositionEncoding::parse(encoding)
            .ok_or_else(|| err(semalume::SemalumeError::UnsupportedEncoding {
                encoding: encoding.to_string(),
            }))?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        Ok(render_editor_tokens(&stream, input, encoding))
    }
    fn format_value(
        &self,
        input: &str,
        model_json: Option<&str>,
        mode: &str,
        start: Option<usize>,
        end: Option<usize>,
        offset: Option<usize>,
        typed: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<serde_json::Value> {
        let model = match model_json {
            Some(json) => FormattingModel::from_json(json).map_err(|detail| {
                err(semalume::SemalumeError::InvalidManifest {
                    kind: "formatting".to_string(),
                    detail,
                })
            })?,
            None => FormattingModel::generic(&self.language),
        };
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let edits = match mode {
            "range" => format_range(
                &stream,
                input,
                &model,
                start.unwrap_or(0),
                end.unwrap_or(input.len()),
            ),
            "on-type" => format_on_type(
                &stream,
                input,
                &model,
                offset.unwrap_or(0),
                typed.unwrap_or(""),
            ),
            _ => format_document(&stream, input, &model),
        }
        .map_err(|detail| err(semalume::SemalumeError::InvalidEdit { detail }))?;
        let formatted = apply_edits(input, &edits);
        Ok(serde_json::json!({
            "kind": "semalume.format-edits",
            "schema_version": "1.0.0",
            "language": self.language,
            "mode": mode,
            "edits": edits,
            "formatted": formatted,
        }))
    }
}

#[pymodule]
fn semalume_py(module: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = module.py();
    module.add("EngineError", py.get_type::<EngineError>())?;
    module.add("SchemaError", py.get_type::<SchemaError>())?;
    module.add("ChecksumError", py.get_type::<ChecksumError>())?;
    module.add("CompatibilityError", py.get_type::<CompatibilityError>())?;
    module.add("GrammarError", py.get_type::<GrammarError>())?;
    module.add("InputError", py.get_type::<InputError>())?;
    module.add("NotFoundError", py.get_type::<NotFoundError>())?;
    module.add("MissingArtifactError", py.get_type::<MissingArtifactError>())?;
    module.add("InvalidArtifactError", py.get_type::<InvalidArtifactError>())?;
    module.add("IoError", py.get_type::<IoError>())?;
    module.add_class::<Runtime>()?;
    module.add_class::<Token>()?;
    module.add_class::<TokenStream>()?;
    models::register(module)?;
    Ok(())
}
