use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use serde_json::Value;

use semalume::cst::{self, Cst as EngineCst};
use semalume::tokenize::Diagnostic as EngineDiagnostic;
use semalume::validate as engine_validate;
use semalume::{Lexicon, Vocabulary};

use crate::{err, Token};

fn str_field(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_string()
}

fn opt_str_field(value: &Value, key: &str) -> Option<String> {
    value.get(key).and_then(Value::as_str).map(str::to_string)
}

fn opt_usize_field(value: &Value, key: &str) -> Option<usize> {
    value.get(key).and_then(Value::as_u64).map(|number| number as usize)
}

fn string_list(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

#[pyclass]
#[derive(Clone)]
pub struct StreamDiagnostic {
    #[pyo3(get)]
    pub code: String,
    #[pyo3(get)]
    pub severity: String,
    #[pyo3(get)]
    pub message: String,
    #[pyo3(get)]
    pub rule: Option<String>,
    #[pyo3(get)]
    pub offset: Option<usize>,
    #[pyo3(get)]
    pub end_offset: Option<usize>,
    #[pyo3(get)]
    pub line: Option<usize>,
    #[pyo3(get)]
    pub column: Option<usize>,
    #[pyo3(get)]
    pub end_line: Option<usize>,
    #[pyo3(get)]
    pub end_column: Option<usize>,
}

impl StreamDiagnostic {
    pub fn from_value(value: &Value) -> Self {
        Self {
            code: str_field(value, "code"),
            severity: str_field(value, "severity"),
            message: str_field(value, "message"),
            rule: opt_str_field(value, "rule"),
            offset: opt_usize_field(value, "offset"),
            end_offset: opt_usize_field(value, "endOffset"),
            line: opt_usize_field(value, "line"),
            column: opt_usize_field(value, "column"),
            end_line: opt_usize_field(value, "endLine"),
            end_column: opt_usize_field(value, "endColumn"),
        }
    }

    pub fn from_engine(diagnostic: &EngineDiagnostic) -> Self {
        Self {
            code: diagnostic.code.clone(),
            severity: diagnostic.severity.clone(),
            message: diagnostic.message.clone(),
            rule: diagnostic.rule.clone(),
            offset: diagnostic.offset,
            end_offset: diagnostic.end_offset,
            line: diagnostic.line,
            column: diagnostic.column,
            end_line: diagnostic.end_line,
            end_column: diagnostic.end_column,
        }
    }
}

#[pymethods]
impl StreamDiagnostic {
    fn error(&self) -> bool {
        self.severity == "error"
    }

    fn warning(&self) -> bool {
        self.severity == "warning"
    }

    fn __str__(&self) -> String {
        let location = match self.line {
            Some(line) => format!(" ({}:{})", line, self.column.unwrap_or(1)),
            None => String::new(),
        };
        format!("{}: [{}] {}{}", self.severity, self.code, self.message, location)
    }
}

#[pyclass]
#[derive(Clone)]
pub struct SourceIdentity {
    #[pyo3(get)]
    pub encoding: String,
    #[pyo3(get)]
    pub byte_length: usize,
    #[pyo3(get)]
    pub sha256: String,
}

#[pyclass]
#[derive(Clone)]
pub struct Provenance {
    #[pyo3(get)]
    pub grammar_checksum: String,
    #[pyo3(get)]
    pub grammar_source_hash: String,
    #[pyo3(get)]
    pub semantics_checksum: String,
    #[pyo3(get)]
    pub semantics_source_hash: String,
    #[pyo3(get)]
    pub vocabulary_version: String,
    #[pyo3(get)]
    pub engine_name: String,
    #[pyo3(get)]
    pub engine_version: String,
}

#[pyclass]
#[derive(Clone)]
pub struct SemanticStream {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub schema_version: String,
    #[pyo3(get)]
    pub language: String,
    #[pyo3(get)]
    pub entry: String,
    #[pyo3(get)]
    pub source: SourceIdentity,
    #[pyo3(get)]
    pub provenance: Provenance,
    #[pyo3(get)]
    pub tokens: Vec<Token>,
    #[pyo3(get)]
    pub diagnostics: Vec<StreamDiagnostic>,
    #[pyo3(get)]
    pub id: String,
}

impl SemanticStream {
    pub fn from_value(value: &Value) -> Self {
        let source = value.get("source").cloned().unwrap_or(Value::Null);
        let provenance = value.get("provenance").cloned().unwrap_or(Value::Null);
        let tokens = value
            .get("tokens")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .map(|token| Token {
                        offset: opt_usize_field(token, "offset").unwrap_or(0),
                        length: opt_usize_field(token, "length").unwrap_or(0),
                        line: opt_usize_field(token, "line").unwrap_or(0),
                        column: opt_usize_field(token, "column").unwrap_or(0),
                        role: str_field(token, "role"),
                        modifiers: string_list(token.get("modifiers")),
                        language: opt_str_field(token, "language"),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let diagnostics = value
            .get("diagnostics")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(StreamDiagnostic::from_value).collect())
            .unwrap_or_default();
        Self {
            kind: str_field(value, "kind"),
            schema_version: str_field(value, "schema_version"),
            language: str_field(value, "language"),
            entry: str_field(value, "entry"),
            source: SourceIdentity {
                encoding: str_field(&source, "encoding"),
                byte_length: opt_usize_field(&source, "byte_length").unwrap_or(0),
                sha256: str_field(&source, "sha256"),
            },
            provenance: Provenance {
                grammar_checksum: str_field(&provenance, "grammar_checksum"),
                grammar_source_hash: str_field(&provenance, "grammar_source_hash"),
                semantics_checksum: str_field(&provenance, "semantics_checksum"),
                semantics_source_hash: str_field(&provenance, "semantics_source_hash"),
                vocabulary_version: str_field(&provenance, "vocabulary_version"),
                engine_name: str_field(&provenance, "engine_name"),
                engine_version: str_field(&provenance, "engine_version"),
            },
            tokens,
            diagnostics,
            id: str_field(value, "id"),
        }
    }
}

#[pymethods]
impl SemanticStream {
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

#[pyclass]
#[derive(Clone)]
pub struct TokenLegend {
    #[pyo3(get)]
    pub token_types: Vec<String>,
    #[pyo3(get)]
    pub token_modifiers: Vec<String>,
}

#[pymethods]
impl TokenLegend {
    fn type_name(&self, index: usize) -> Option<String> {
        self.token_types.get(index).cloned()
    }

    fn modifier_names(&self, mask: u32) -> Vec<String> {
        self.token_modifiers
            .iter()
            .enumerate()
            .filter(|(index, _)| (mask & (1u32 << index)) != 0)
            .map(|(_, name)| name.clone())
            .collect()
    }
}

fn legend_from_value(value: &Value) -> TokenLegend {
    let legend = value.get("legend").cloned().unwrap_or(Value::Null);
    TokenLegend {
        token_types: string_list(legend.get("tokenTypes")),
        token_modifiers: string_list(legend.get("tokenModifiers")),
    }
}

fn data_from_value(value: &Value) -> Vec<u32> {
    value
        .get("data")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_u64)
                .map(|number| number as u32)
                .collect()
        })
        .unwrap_or_default()
}

#[pyclass]
#[derive(Clone)]
pub struct SemanticTokens {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub encoding: String,
    #[pyo3(get)]
    pub result_id: String,
    #[pyo3(get)]
    pub legend: TokenLegend,
    #[pyo3(get)]
    pub data: Vec<u32>,
}

impl SemanticTokens {
    pub fn from_value(value: &Value) -> Self {
        Self {
            kind: str_field(value, "kind"),
            encoding: str_field(value, "encoding"),
            result_id: str_field(value, "resultId"),
            legend: legend_from_value(value),
            data: data_from_value(value),
        }
    }
}

#[pyclass]
#[derive(Clone)]
pub struct EditorTokens {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub schema_version: String,
    #[pyo3(get)]
    pub encoding: String,
    #[pyo3(get)]
    pub result_id: String,
    #[pyo3(get)]
    pub legend: TokenLegend,
    #[pyo3(get)]
    pub data: Vec<u32>,
}

impl EditorTokens {
    pub fn from_value(value: &Value) -> Self {
        Self {
            kind: str_field(value, "kind"),
            schema_version: str_field(value, "schema_version"),
            encoding: str_field(value, "encoding"),
            result_id: str_field(value, "resultId"),
            legend: legend_from_value(value),
            data: data_from_value(value),
        }
    }
}

#[pyclass]
#[derive(Clone)]
pub struct FormatEdit {
    #[pyo3(get)]
    pub start: usize,
    #[pyo3(get)]
    pub end: usize,
    #[pyo3(get)]
    pub new_text: String,
}

#[pyclass]
#[derive(Clone)]
pub struct FormatResult {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub language: String,
    #[pyo3(get)]
    pub mode: String,
    #[pyo3(get)]
    pub edits: Vec<FormatEdit>,
    #[pyo3(get)]
    pub formatted: String,
}

impl FormatResult {
    pub fn from_value(value: &Value) -> Self {
        let edits = value
            .get("edits")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .map(|edit| FormatEdit {
                        start: opt_usize_field(edit, "start").unwrap_or(0),
                        end: opt_usize_field(edit, "end").unwrap_or(0),
                        new_text: str_field(edit, "newText"),
                    })
                    .collect()
            })
            .unwrap_or_default();
        Self {
            kind: str_field(value, "kind"),
            language: str_field(value, "language"),
            mode: str_field(value, "mode"),
            edits,
            formatted: str_field(value, "formatted"),
        }
    }
}

#[pymethods]
impl FormatResult {
    fn changed(&self) -> bool {
        !self.edits.is_empty()
    }
}

#[pyclass]
#[derive(Clone)]
pub struct CstNode {
    #[pyo3(get)]
    pub id: u64,
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub field: Option<String>,
    #[pyo3(get)]
    pub path: Option<String>,
    #[pyo3(get)]
    pub start: usize,
    #[pyo3(get)]
    pub end: usize,
    #[pyo3(get)]
    pub role: Option<String>,
    #[pyo3(get)]
    pub modifiers: Vec<String>,
    #[pyo3(get)]
    pub language: Option<String>,
    #[pyo3(get)]
    pub recovery: bool,
    #[pyo3(get)]
    pub trivia: bool,
    #[pyo3(get)]
    pub children: Vec<usize>,
}

impl CstNode {
    fn from_engine(node: &cst::CstNode) -> Self {
        Self {
            id: node.id,
            kind: node.kind.to_string(),
            field: node.field.as_deref().map(str::to_string),
            path: node.path.as_deref().map(str::to_string),
            start: node.start,
            end: node.end,
            role: node.role.as_deref().map(str::to_string),
            modifiers: node.modifiers.clone(),
            language: node.language.as_deref().map(str::to_string),
            recovery: node.recovery,
            trivia: node.trivia,
            children: node.children.clone(),
        }
    }
}

#[pymethods]
impl CstNode {
    fn leaf(&self) -> bool {
        self.children.is_empty()
    }

    fn length(&self) -> usize {
        self.end.saturating_sub(self.start)
    }
}

#[pyclass]
#[derive(Clone)]
pub struct Cst {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub schema_version: String,
    #[pyo3(get)]
    pub text_hash: String,
    #[pyo3(get)]
    pub complete: bool,
    #[pyo3(get)]
    pub root: usize,
    #[pyo3(get)]
    pub nodes: Vec<CstNode>,
}

impl Cst {
    pub fn from_engine(tree: &EngineCst) -> Self {
        Self {
            kind: tree.kind.to_string(),
            schema_version: tree.schema_version.to_string(),
            text_hash: tree.text_hash.clone(),
            complete: tree.complete,
            root: tree.root,
            nodes: tree.nodes.iter().map(CstNode::from_engine).collect(),
        }
    }
}

#[pymethods]
impl Cst {
    fn root_node(&self) -> Option<CstNode> {
        self.nodes.get(self.root).cloned()
    }

    fn node(&self, index: usize) -> Option<CstNode> {
        self.nodes.get(index).cloned()
    }

    fn node_by_id(&self, id: u64) -> Option<CstNode> {
        self.nodes.iter().find(|node| node.id == id).cloned()
    }

    fn children_of(&self, index: usize) -> Vec<CstNode> {
        self.nodes
            .get(index)
            .map(|node| {
                node.children
                    .iter()
                    .filter_map(|child| self.nodes.get(*child).cloned())
                    .collect()
            })
            .unwrap_or_default()
    }

    fn text(&self, input: &str, index: usize) -> String {
        self.nodes
            .get(index)
            .and_then(|node| input.get(node.start..node.end))
            .unwrap_or("")
            .to_string()
    }
}

#[pyclass]
#[derive(Clone)]
pub struct ThemeRef {
    #[pyo3(get)]
    pub id: String,
    #[pyo3(get)]
    pub version: String,
    #[pyo3(get)]
    pub checksum: String,
}

#[pyclass]
#[derive(Clone)]
pub struct ProfileRef {
    #[pyo3(get)]
    pub id: String,
    #[pyo3(get)]
    pub checksum: String,
}

#[pyclass]
#[derive(Clone)]
pub struct PresentationStyle {
    #[pyo3(get)]
    pub foreground: Option<String>,
    #[pyo3(get)]
    pub background: Option<String>,
    #[pyo3(get)]
    pub bold: bool,
    #[pyo3(get)]
    pub italic: bool,
    #[pyo3(get)]
    pub underline: bool,
    #[pyo3(get)]
    pub overline: bool,
    #[pyo3(get)]
    pub strikethrough: bool,
    #[pyo3(get)]
    pub superscript: bool,
    #[pyo3(get)]
    pub subscript: bool,
    #[pyo3(get)]
    pub highlight: Option<String>,
    #[pyo3(get)]
    pub font_family: Option<String>,
    #[pyo3(get)]
    pub font_style: Option<String>,
    #[pyo3(get)]
    pub font_weight: Option<String>,
    #[pyo3(get)]
    pub font_width: Option<String>,
}

impl PresentationStyle {
    fn from_value(value: &Value) -> Self {
        let flag = |key: &str| value.get(key).and_then(Value::as_bool).unwrap_or(false);
        Self {
            foreground: opt_str_field(value, "foreground"),
            background: opt_str_field(value, "background"),
            bold: flag("bold"),
            italic: flag("italic"),
            underline: flag("underline"),
            overline: flag("overline"),
            strikethrough: flag("strikethrough"),
            superscript: flag("superscript"),
            subscript: flag("subscript"),
            highlight: opt_str_field(value, "highlight"),
            font_family: opt_str_field(value, "font_family"),
            font_style: opt_str_field(value, "font_style"),
            font_weight: opt_str_field(value, "font_weight"),
            font_width: opt_str_field(value, "font_width"),
        }
    }
}

#[pyclass]
#[derive(Clone)]
pub struct PresentationSpan {
    #[pyo3(get)]
    pub offset: usize,
    #[pyo3(get)]
    pub length: usize,
    #[pyo3(get)]
    pub text: String,
    #[pyo3(get)]
    pub role: String,
    #[pyo3(get)]
    pub modifiers: Vec<String>,
    #[pyo3(get)]
    pub language: Option<String>,
    #[pyo3(get)]
    pub style: PresentationStyle,
}

#[pyclass]
pub struct Presentation {
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub schema_version: String,
    #[pyo3(get)]
    pub medium: String,
    #[pyo3(get)]
    pub vocabulary_version: String,
    #[pyo3(get)]
    pub theme: ThemeRef,
    #[pyo3(get)]
    pub profile: Option<ProfileRef>,
    #[pyo3(get)]
    pub media: Vec<String>,
    // Built once as a Python list; a `#[pyo3(get)]` Vec would clone the
    // whole vector on every attribute access.
    #[pyo3(get)]
    pub spans: pyo3::Py<pyo3::types::PyList>,
}

impl Presentation {
    pub fn from_value(py: Python<'_>, value: &Value) -> PyResult<Self> {
        let theme = value.get("theme").cloned().unwrap_or(Value::Null);
        let profile = value
            .get("profile")
            .filter(|item| !item.is_null())
            .map(|item| ProfileRef {
                id: str_field(item, "id"),
                checksum: str_field(item, "checksum"),
            });
        let spans: Vec<PresentationSpan> = value
            .get("spans")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .map(|span| PresentationSpan {
                        offset: opt_usize_field(span, "offset").unwrap_or(0),
                        length: opt_usize_field(span, "length").unwrap_or(0),
                        text: str_field(span, "text"),
                        role: str_field(span, "role"),
                        modifiers: string_list(span.get("modifiers")),
                        language: opt_str_field(span, "language"),
                        style: PresentationStyle::from_value(
                            span.get("style").unwrap_or(&Value::Null),
                        ),
                    })
                    .collect()
            })
            .unwrap_or_default();
        Ok(Self {
            kind: str_field(value, "kind"),
            schema_version: str_field(value, "schema_version"),
            medium: str_field(value, "medium"),
            vocabulary_version: str_field(value, "vocabulary_version"),
            theme: ThemeRef {
                id: str_field(&theme, "id"),
                version: str_field(&theme, "version"),
                checksum: str_field(&theme, "checksum"),
            },
            profile,
            media: string_list(value.get("media")),
            spans: pyo3::types::PyList::new(py, spans)?.unbind(),
        })
    }
}

#[pyclass]
#[derive(Clone)]
pub struct ValidationDiagnostic {
    #[pyo3(get)]
    pub severity: String,
    #[pyo3(get)]
    pub code: String,
    #[pyo3(get)]
    pub message: String,
    #[pyo3(get)]
    pub file: Option<String>,
}

impl From<&engine_validate::ValidationDiagnostic> for ValidationDiagnostic {
    fn from(item: &engine_validate::ValidationDiagnostic) -> Self {
        Self {
            severity: item.severity.clone(),
            code: item.code.clone(),
            message: item.message.clone(),
            file: item.file.clone(),
        }
    }
}

#[pymethods]
impl ValidationDiagnostic {
    fn error(&self) -> bool {
        self.severity == "error"
    }

    fn warning(&self) -> bool {
        self.severity == "warning"
    }

    fn __str__(&self) -> String {
        match &self.file {
            Some(file) => format!("{}: {}: [{}] {}", file, self.severity, self.code, self.message),
            None => format!("{}: [{}] {}", self.severity, self.code, self.message),
        }
    }
}

#[pyclass]
#[derive(Clone)]
pub struct ValidationReport {
    #[pyo3(get)]
    pub ok: bool,
    #[pyo3(get)]
    pub diagnostics: Vec<ValidationDiagnostic>,
}

impl From<&engine_validate::ValidationReport> for ValidationReport {
    fn from(report: &engine_validate::ValidationReport) -> Self {
        Self {
            ok: report.ok,
            diagnostics: report.diagnostics.iter().map(ValidationDiagnostic::from).collect(),
        }
    }
}

#[pymethods]
impl ValidationReport {
    fn errors(&self) -> Vec<ValidationDiagnostic> {
        self.diagnostics
            .iter()
            .filter(|item| item.severity == "error")
            .cloned()
            .collect()
    }

    fn warnings(&self) -> Vec<ValidationDiagnostic> {
        self.diagnostics
            .iter()
            .filter(|item| item.severity == "warning")
            .cloned()
            .collect()
    }
}

#[pyfunction]
#[pyo3(signature = (language_dir, vocabulary_path, build_dir=None))]
pub fn validate_language(
    language_dir: &str,
    vocabulary_path: &str,
    build_dir: Option<&str>,
) -> PyResult<ValidationReport> {
    let report = engine_validate::validate_language_dir(
        std::path::Path::new(language_dir),
        std::path::Path::new(vocabulary_path),
        build_dir.map(std::path::Path::new),
    );
    Ok(ValidationReport::from(&report))
}

#[pyfunction]
#[pyo3(signature = (classification_path, grammar_path, vocabulary_path=None))]
pub fn validate_artifact(
    classification_path: &str,
    grammar_path: &str,
    vocabulary_path: Option<&str>,
) -> PyResult<ValidationReport> {
    let vocabulary = match vocabulary_path {
        Some(path) => Some(
            Vocabulary::load(std::path::Path::new(path))
                .map_err(|error| PyRuntimeError::new_err(error.to_string()))?,
        ),
        None => None,
    };
    let report = engine_validate::validate_compiled_pair(
        std::path::Path::new(classification_path),
        std::path::Path::new(grammar_path),
        vocabulary.as_ref(),
    );
    Ok(ValidationReport::from(&report))
}

// ---- Runtime-facing helpers -------------------------------------------------

pub fn semantic_stream_from(
    lexicon: &Lexicon,
    language: &str,
    input: &str,
    entry: Option<&str>,
) -> PyResult<SemanticStream> {
    let stream = lexicon.tokenize(language, entry, input).map_err(err)?;
    let loaded = lexicon
        .language(language)
        .ok_or_else(|| PyRuntimeError::new_err(format!("unknown language: {language}")))?;
    let value = semalume::semstream::semantic_stream_value(
        &stream,
        input,
        &loaded.classification,
        &loaded.grammar,
    );
    Ok(SemanticStream::from_value(&value))
}

pub fn cst_from(
    lexicon: &Lexicon,
    language: &str,
    input: &str,
    entry: Option<&str>,
) -> PyResult<Cst> {
    let stream = lexicon.tokenize(language, entry, input).map_err(err)?;
    let loaded = lexicon
        .language(language)
        .ok_or_else(|| PyRuntimeError::new_err(format!("unknown language: {language}")))?;
    let entry_name = stream.entry.clone();
    let (shape, complete) = match loaded.grammar.artifact.parse_shape(&entry_name, input) {
        Ok(shape) => (Some(shape), true),
        Err(_) => match loaded.grammar.artifact.parse_shape_recovering(&entry_name, input) {
            Ok(envelope) => {
                if envelope.get("ok").and_then(Value::as_bool) == Some(true) {
                    (envelope.get("shape").cloned(), true)
                } else {
                    (
                        envelope
                            .get("shape")
                            .cloned()
                            .or_else(|| envelope.get("partial").cloned()),
                        false,
                    )
                }
            }
            Err(_) => (None, false),
        },
    };
    let tree = cst::build(
        &stream,
        input,
        shape.as_ref(),
        complete,
        Some(&loaded.classification),
    );
    Ok(Cst::from_engine(&tree))
}

pub fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<StreamDiagnostic>()?;
    module.add_class::<SourceIdentity>()?;
    module.add_class::<Provenance>()?;
    module.add_class::<SemanticStream>()?;
    module.add_class::<TokenLegend>()?;
    module.add_class::<SemanticTokens>()?;
    module.add_class::<EditorTokens>()?;
    module.add_class::<FormatEdit>()?;
    module.add_class::<FormatResult>()?;
    module.add_class::<CstNode>()?;
    module.add_class::<Cst>()?;
    module.add_class::<ThemeRef>()?;
    module.add_class::<ProfileRef>()?;
    module.add_class::<PresentationStyle>()?;
    module.add_class::<PresentationSpan>()?;
    module.add_class::<Presentation>()?;
    module.add_class::<ValidationDiagnostic>()?;
    module.add_class::<ValidationReport>()?;
    module.add_function(wrap_pyfunction!(validate_language, module)?)?;
    module.add_function(wrap_pyfunction!(validate_artifact, module)?)?;
    Ok(())
}
