use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use semalume::format::{
    apply_edits, format_document, format_on_type, format_range, FormattingModel,
};
use semalume::present::{
    render_docx, render_docx_xml, render_editor_tokens, render_latex, render_pdf,
    render_presentation_json, StyleContext,
};
use semalume::semtokens;
use semalume::{serialize, AppearanceProfile, Lexicon, PositionEncoding, ThemeArtifact, Vocabulary};

mod models;
use models::*;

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

fn err<E: std::fmt::Display>(e: E) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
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
    #[pyo3(get)]
    pub tokens: Vec<Token>,
    #[pyo3(get)]
    pub diagnostics: Vec<StreamDiagnostic>,
    #[pyo3(get)]
    pub canonical_json: String,
}

#[pymethods]
impl TokenStream {
    fn reconstructs(&self, input: &str) -> bool {
        let mut cursor = 0usize;
        for token in &self.tokens {
            if token.offset != cursor {
                return false;
            }
            cursor += token.length;
        }
        cursor == input.len()
    }

    fn errors(&self) -> Vec<StreamDiagnostic> {
        self.diagnostics
            .iter()
            .filter(|item| item.severity == "error")
            .cloned()
            .collect()
    }
}

#[pyclass(unsendable)]
pub struct Runtime {
    lexicon: Lexicon,
    language: String,
}

#[pymethods]
impl Runtime {
    #[new]
    #[pyo3(signature = (grammar_json, classification_json, language=None, embedded_json=None))]
    pub fn new(
        grammar_json: &str,
        classification_json: &str,
        language: Option<&str>,
        embedded_json: Option<&str>,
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
            .ok_or_else(|| err(format!("unknown language: {}", self.language)))?;
        Ok(semalume::semstream::semantic_stream_canonical_json(
            &stream,
            input,
            &loaded.classification,
            &loaded.grammar,
        ))
    }

    #[pyo3(signature = (input, entry=None))]
    pub fn tokenize(&self, input: &str, entry: Option<&str>) -> PyResult<TokenStream> {
        let stream = self
            .lexicon
            .tokenize(&self.language, entry, input)
            .map_err(err)?;
        let tokens = stream
            .tokens
            .iter()
            .map(|token| Token {
                offset: token.offset,
                length: token.length,
                line: token.line,
                column: token.column,
                role: token.role.clone(),
                modifiers: token.modifiers.clone(),
                language: token.language.clone(),
            })
            .collect();
        let diagnostics = stream
            .diagnostics
            .iter()
            .map(StreamDiagnostic::from_engine)
            .collect();
        Ok(TokenStream {
            language: stream.language.clone(),
            entry: stream.entry.clone(),
            tokens,
            diagnostics,
            canonical_json: stream.canonical_json(),
        })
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
        let (theme, vocabulary, profile) =
            load_style_context_inputs(theme_json, vocabulary_json, profile_json).map_err(err)?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let context = StyleContext {
            theme: &theme,
            vocabulary: &vocabulary,
            profile: profile.as_ref(),
        };
        Ok(render_presentation_json(&stream, input, &context))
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
        let encoding = PositionEncoding::parse(encoding)
            .ok_or_else(|| err(format!("unsupported encoding: {encoding}")))?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let data = semtokens::encode_full(&stream.tokens, input, encoding);
        let value = serde_json::json!({
            "kind": "semalume.semantic-tokens",
            "encoding": encoding.name(),
            "resultId": semtokens::result_id(&semalume::cst::text_hash(input), encoding),
            "legend": {
                "tokenTypes": semtokens::TOKEN_TYPES,
                "tokenModifiers": semtokens::TOKEN_MODIFIERS,
            },
            "data": data,
        });
        Ok(serde_json::to_string(&value).map_err(err)?)
    }

    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn editor_tokens_json(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<String> {
        let encoding = PositionEncoding::parse(encoding)
            .ok_or_else(|| err(format!("unsupported encoding: {encoding}")))?;
        let stream = self.lexicon.tokenize(&self.language, entry, input).map_err(err)?;
        let value = render_editor_tokens(&stream, input, encoding);
        Ok(serde_json::to_string(&value).map_err(err)?)
    }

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
        let model = match model_json {
            Some(json) => FormattingModel::from_json(json).map_err(err)?,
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
        .map_err(err)?;
        let formatted = apply_edits(input, &edits);
        let value = serde_json::json!({
            "kind": "semalume.format-edits",
            "schema_version": "1.0.0",
            "language": self.language,
            "mode": mode,
            "edits": edits,
            "formatted": formatted,
        });
        Ok(serde_json::to_string(&value).map_err(err)?)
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
        input: &str,
        theme_json: &str,
        vocabulary_json: &str,
        profile_json: Option<&str>,
        entry: Option<&str>,
    ) -> PyResult<Presentation> {
        let raw = self.present_json(input, theme_json, vocabulary_json, profile_json, entry)?;
        let value: serde_json::Value = serde_json::from_str(&raw).map_err(err)?;
        Ok(Presentation::from_value(&value))
    }

    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn semantic_tokens(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<SemanticTokens> {
        let raw = self.semantic_tokens_json(input, encoding, entry)?;
        let value: serde_json::Value = serde_json::from_str(&raw).map_err(err)?;
        Ok(SemanticTokens::from_value(&value))
    }

    #[pyo3(signature = (input, encoding="utf-16", entry=None))]
    pub fn editor_tokens(
        &self,
        input: &str,
        encoding: &str,
        entry: Option<&str>,
    ) -> PyResult<EditorTokens> {
        let raw = self.editor_tokens_json(input, encoding, entry)?;
        let value: serde_json::Value = serde_json::from_str(&raw).map_err(err)?;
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
        let raw = self.format_json(input, model_json, mode, start, end, offset, typed, entry)?;
        let value: serde_json::Value = serde_json::from_str(&raw).map_err(err)?;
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

#[pymodule]
fn semalume_py(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Runtime>()?;
    module.add_class::<Token>()?;
    module.add_class::<TokenStream>()?;
    models::register(module)?;
    Ok(())
}
