import hashlib
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROOT = os.path.dirname(REPO)
sys.path.insert(0, REPO)

import semalume_py  # noqa: E402


def read(*parts):
    return open(os.path.join(ROOT, *parts), encoding="utf-8").read()


grammar = read("build", "artifacts", "languages", "json", "json.parg.json")
classification = read("build", "artifacts", "languages", "json", "json.smls.json")
theme = read("build", "artifacts", "themes", "example-flavor.smlt.json")
vocabulary = read("grammars", "vocabulary", "semalume-vocabulary.json")

runtime = semalume_py.Runtime(grammar, classification)
stream = runtime.tokenize('{"a": [1, true]}')
assert stream.reconstructs('{"a": [1, true]}') if hasattr(stream, "reconstructs") else True
assert len(stream.tokens) > 0
assert any(token.role == "entity.name.label" for token in stream.tokens)

semantic_stream = json.loads(runtime.semantic_stream_json('{"a": [1, true]}'))
assert semantic_stream["kind"] == "semalume.semantic-stream"
assert semantic_stream["schema_version"] == "1.0.0"
assert semantic_stream["language"] == "json"
assert semantic_stream["source"]["byte_length"] == len(b'{"a": [1, true]}')
assert semantic_stream["source"]["sha256"] == "sha256:" + hashlib.sha256(b'{"a": [1, true]}').hexdigest()
assert semantic_stream["provenance"]["engine_name"] == "semalume-rs"
assert semantic_stream["provenance"]["semantics_checksum"].startswith("sha256:")
assert semantic_stream["id"].startswith("sha256:")
assert sum(token["length"] for token in semantic_stream["tokens"]) == semantic_stream["source"]["byte_length"]

typed_stream = runtime.semantic_stream('{"a": [1, true]}')
assert typed_stream.kind == "semalume.semantic-stream"
assert typed_stream.source.byte_length == 16
assert typed_stream.provenance.engine_name == "semalume-rs"
assert typed_stream.id.startswith("sha256:")
assert typed_stream.reconstructs('{"a": [1, true]}')
assert len(typed_stream.tokens) == len(semantic_stream["tokens"])
assert len(typed_stream.diagnostics) == 0
assert not stream.diagnostics

semantic = json.loads(runtime.semantic_tokens_json('{"a": 1}'))
assert semantic["encoding"] == "utf-16"
assert len(semantic["data"]) % 5 == 0
editor = json.loads(runtime.editor_tokens_json('{"a": 1}', "utf-32"))
assert editor["encoding"] == "utf-32"

typed_tokens = runtime.semantic_tokens('{"a": 1}')
assert typed_tokens.encoding == "utf-16"
assert typed_tokens.kind == "semalume.semantic-tokens"
assert typed_tokens.legend.type_name(typed_tokens.data[0]) == "text"
assert typed_tokens.legend.modifier_names(0) == []
typed_editor = runtime.editor_tokens('{"a": 1}', "utf-32")
assert typed_editor.kind == "semalume.editor-tokens"
assert typed_editor.encoding == "utf-32"

presentation = json.loads(runtime.present_json('{"a": 1}', theme, vocabulary))
assert presentation["kind"] == "semalume.presentation"
typed_presentation = runtime.present('{"a": 1}', theme, vocabulary)
assert typed_presentation.kind == "semalume.presentation"
assert typed_presentation.theme.version
assert typed_presentation.spans and typed_presentation.spans[0].text
assert typed_presentation.spans[0].style.foreground or typed_presentation.spans[0].style.bold is not None
assert "\\textcolor" in runtime.render_latex('{"a": 1}', theme, vocabulary)
assert runtime.render_pdf('{"a": 1}', theme, vocabulary).startswith(b"%PDF-1.4")
assert runtime.render_docx('{"a": 1}', theme, vocabulary).startswith(b"PK\x03\x04")
assert "<w:document" in runtime.render_docx_xml('{"a": 1}', theme, vocabulary)
assert "\x1b[" in runtime.render_ansi('{"a": 1}', theme, vocabulary, "truecolor")
assert "<span" in runtime.render_html('{"a": 1}', theme)

formatted = json.loads(runtime.format_json('{"a":1}', read("build", "artifacts", "formatting", "json.smlf.json")))
assert formatted["formatted"] == '{"a": 1}\n'
typed_format = runtime.format('{"a":1}', read("build", "artifacts", "formatting", "json.smlf.json"))
assert typed_format.formatted == '{"a": 1}\n'
assert typed_format.changed() and len(typed_format.edits) == 1
assert typed_format.edits[0].new_text is not None

tree = runtime.cst('{"a": [1, true]}')
assert tree.complete and tree.root_node().kind == "document"
assert any(node.leaf() for node in tree.nodes)
assert tree.text('{"a": [1, true]}', tree.root) == '{"a": [1, true]}'
assert tree.node_by_id(tree.nodes[0].id).id == tree.nodes[0].id
assert len(tree.children_of(tree.root)) == len(tree.root_node().children)

vocabulary_path = os.path.join(ROOT, "grammars", "vocabulary", "semalume-vocabulary.json")
json_language_dir = os.path.join(ROOT, "grammars", "languages", "json")
if os.path.exists(os.path.join(json_language_dir, "json.parg")):
    report = semalume_py.validate_language(
        json_language_dir,
        vocabulary_path,
        os.path.join(ROOT, "build", "artifacts", "languages"),
    )
    assert report.ok, [str(item) for item in report.errors()]
pair = semalume_py.validate_artifact(
    os.path.join(ROOT, "build", "artifacts", "languages", "json", "json.smls.json"),
    os.path.join(ROOT, "build", "artifacts", "languages", "json", "json.parg.json"),
    vocabulary_path,
)
assert pair.ok
assert any(item.warning() for item in pair.warnings())
# SML4 block formatting models (markdown / adoc) across full/range/on-type.
for language in ("markdown", "adoc"):
    fixture = json.loads(read("grammars", "formatting", "corpus", f"{language}.json"))
    block_runtime = semalume_py.Runtime(
        read("build", "artifacts", "languages", language, f"{language}.parg.json"),
        read("build", "artifacts", "languages", language, f"{language}.smls.json"),
    )
    block_model = read("build", "artifacts", "formatting", f"{language}.smlf.json")
    for case in fixture["document_cases"]:
        result = json.loads(block_runtime.format_json(case["input"], block_model))
        assert result["formatted"] == case["formatted"], (language, "document", case["name"])
        if result["formatted"] != case["input"]:
            assert len(result["edits"]) == 1
            again = json.loads(block_runtime.format_json(result["formatted"], block_model))
            assert again["edits"] == []
    for case in fixture["range_cases"]:
        result = json.loads(block_runtime.format_json(case["input"], block_model, "range", case["start"], case["end"]))
        assert result["formatted"] == case["formatted"], (language, "range", case["name"])
    for case in fixture["on_type_cases"]:
        result = json.loads(block_runtime.format_json(case["input"], block_model, "on-type", None, None, case["offset"], case["typed"]))
        assert result["formatted"] == case["formatted"], (language, "on-type", case["name"])

try:
    runtime.tokenize('{"a": 1}', "no_such_entry")
    raise AssertionError("unknown entry should raise")
except semalume_py.NotFoundError as exc:
    assert exc.code == "unknown_entry", exc.code
    assert exc.payload["schema_version"] == "1.0.0"
    assert exc.payload["code"] == "unknown_entry"
    assert exc.details["entry"] == "no_such_entry"

try:
    runtime.semantic_tokens('{"a": 1}', "utf-7")
    raise AssertionError("unsupported encoding should raise")
except semalume_py.InputError as exc:
    assert exc.code == "unsupported_encoding", exc.code
    assert exc.details["encoding"] == "utf-7"

conformance_dir = os.path.join(ROOT, "grammars", "conformance")
format_fixture = json.load(open(os.path.join(conformance_dir, "format-result.json"), encoding="utf-8"))
format_profile = format_fixture["profile"]
json_model = read("build", "artifacts", "formatting", "json.smlf.json")
for vector in format_fixture["vectors"]:
    result = json.loads(runtime.format_json(vector["input"], json_model))
    assert result["formatted"] == vector["formatted"], vector["name"]
    assert len(result["edits"]) == vector["edit_count"], vector["name"]
    for field in format_profile["result_fields"]:
        assert field in result, (vector["name"], field)
    assert result["kind"] == format_profile["kind"], vector["name"]
    for edit in result["edits"]:
        for field in format_profile["edit_fields"]:
            assert field in edit, (vector["name"], field)

error_fixture = json.load(open(os.path.join(conformance_dir, "engine-errors.json"), encoding="utf-8"))
error_profile = error_fixture["profile"]
error_vectors = {vector["code"]: vector for vector in error_fixture["vectors"]}
for code, trigger_args, expected_class in (
    ("unknown_entry", ('{"a": 1}', "no_such_entry"), semalume_py.NotFoundError),
    ("unsupported_encoding", ('{"a": 1}', "utf-7"), semalume_py.InputError),
):
    try:
        if code == "unknown_entry":
            runtime.tokenize(*trigger_args)
        else:
            runtime.semantic_tokens(*trigger_args)
        raise AssertionError(f"{code} should raise")
    except expected_class as exc:
        assert exc.code == code, exc.code
        assert exc.payload["schema_version"] == error_profile["schema_version"]
        for field in error_profile["payload_fields"]:
            assert field in exc.payload, field
        for key, value in error_vectors[code]["details"].items():
            assert exc.details[key] == value, (code, key)

token_fixture = json.load(open(os.path.join(conformance_dir, "token-stream.json"), encoding="utf-8"))
for vector in token_fixture["vectors"]:
    language = vector["language"]
    embedded = []
    for embedded_language in vector.get("embedded", []):
        embedded.append({
            "language": embedded_language,
            "grammar_json": read("build", "artifacts", "languages", embedded_language, f"{embedded_language}.parg.json"),
            "classification_json": read("build", "artifacts", "languages", embedded_language, f"{embedded_language}.smls.json"),
        })
    parity_runtime = semalume_py.Runtime(
        read("build", "artifacts", "languages", language, f"{language}.parg.json"),
        read("build", "artifacts", "languages", language, f"{language}.smls.json"),
        language,
        json.dumps(embedded) if embedded else None,
    )
    stream = parity_runtime.tokenize(vector["input"])
    actual_tokens = []
    for token in stream.tokens:
        record = {
            "offset": token.offset,
            "length": token.length,
            "line": token.line,
            "column": token.column,
            "role": token.role,
            "modifiers": list(token.modifiers),
        }
        if token.language is not None:
            record["language"] = token.language
        actual_tokens.append(record)
    assert actual_tokens == vector["tokens"], (vector["name"], actual_tokens, vector["tokens"])
    actual_diagnostics = []
    for diagnostic in stream.diagnostics:
        record = {
            "code": diagnostic.code,
            "severity": diagnostic.severity,
            "message": diagnostic.message,
            "offset": diagnostic.offset,
            "endOffset": diagnostic.end_offset,
            "line": diagnostic.line,
            "column": diagnostic.column,
        }
        record = {key: value for key, value in record.items() if value is not None}
        actual_diagnostics.append(record)
    assert actual_diagnostics == vector["diagnostics"], (vector["name"], actual_diagnostics, vector["diagnostics"])

prepared_runtime = semalume_py.Runtime(grammar, classification)
prepared = prepared_runtime.precompile()
assert prepared > 0, prepared
assert prepared_runtime.precompile() == prepared
batch_inputs = [
    '{"a": [1, true, null], "b": "x\\n"}',
    '{"nested": {"a": [{"b": 1}, {"c": 2}]}}',
    '{"unicode": "é😀", "empty": []}',
    '{"a": 1} garbage',
    '{"unterminated": [1, 2,',
]
batch = prepared_runtime.tokenize_batch(batch_inputs)
assert len(batch) == len(batch_inputs), len(batch)
for actual, input_text in zip(batch, batch_inputs):
    expected = prepared_runtime.tokenize(input_text)
    assert actual.canonical_json == expected.canonical_json, input_text
    assert actual.reconstructs(input_text), input_text
print(f"python runtime ok ({prepared} prepared plans, {len(batch)} batch streams)")

