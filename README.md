# semalume-python

Python runtime for Semalume — compiled package loading, semantic tokenization, themes,
presentation backends, and formatting via PyO3 (abi3, Python ≥ 3.9).

## Build & test

```sh
python3 -m maturin build --release --out dist
pip install dist/semalume-*.whl
python3 tests/test_runtime.py
```

The native module is `semalume_py`.

## API

```python
import json, semalume_py

# Compiled packages are build outputs (`semalume build`).
grammar = open("build/artifacts/languages/json/json.parg.json").read()
semantics = open("build/artifacts/languages/json/json.smls.json").read()
theme = open("build/artifacts/themes/example-flavor.smlt.json").read()
vocabulary = open("grammars/vocabulary/semalume-vocabulary.json").read()

runtime = semalume_py.Runtime(grammar, semantics)
stream = runtime.tokenize('{"a": [1, true]}')
print(stream.language, len(stream.tokens), stream.canonical_json)
print(stream.tokens[1].role, stream.tokens[1].modifiers)
```

Methods on `Runtime` (classes: `Runtime`, `Token`, `TokenStream`):

- `tokenize(input, entry=None)` → `TokenStream`
- `render_html(input, theme_json, entry=None)`
- `render_ansi(input, theme_json, vocabulary_json, mode="truecolor", entry=None, profile_json=None)`
- `render_css(theme_json, vocabulary_json, profile_json=None)` (static)
- `present_json(input, theme_json, vocabulary_json, profile_json=None, entry=None)` — medium-neutral presentation expression
- `render_latex(...)`, `render_pdf(...) -> bytes`, `render_docx(...) -> bytes`, `render_docx_xml(...) -> str`
- `semantic_tokens_json(input, encoding="utf-16", entry=None)`, `editor_tokens_json(...)`
- `format_json(input, model_json=None, mode="full", start=None, end=None, offset=None, typed=None, entry=None)`

All style parameters are JSON strings for compiled theme/vocabulary packages. Document-style
flavors are derived themes (`semalume_theme "<id>" { extends "<base>" ... }` compiled to a complete
`semalume.theme` package), so no separate profile is needed. The runtime validates checksums and
pairs the grammar/semantics packages on load.
