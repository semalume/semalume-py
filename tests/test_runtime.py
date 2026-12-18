import hashlib
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "semalume-python"))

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

semantic = json.loads(runtime.semantic_tokens_json('{"a": 1}'))
assert semantic["encoding"] == "utf-16"
assert len(semantic["data"]) % 5 == 0
editor = json.loads(runtime.editor_tokens_json('{"a": 1}', "utf-32"))
assert editor["encoding"] == "utf-32"

presentation = json.loads(runtime.present_json('{"a": 1}', theme, vocabulary))
assert presentation["kind"] == "semalume.presentation"
assert "\\textcolor" in runtime.render_latex('{"a": 1}', theme, vocabulary)
assert runtime.render_pdf('{"a": 1}', theme, vocabulary).startswith(b"%PDF-1.4")
assert runtime.render_docx('{"a": 1}', theme, vocabulary).startswith(b"PK\x03\x04")
assert "<w:document" in runtime.render_docx_xml('{"a": 1}', theme, vocabulary)
assert "\x1b[" in runtime.render_ansi('{"a": 1}', theme, vocabulary, "truecolor")
assert "<span" in runtime.render_html('{"a": 1}', theme)

formatted = json.loads(runtime.format_json('{"a":1}', read("build", "artifacts", "formatting", "json.smlf.json")))
assert formatted["formatted"] == '{"a": 1}\n'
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

print("python runtime ok")
