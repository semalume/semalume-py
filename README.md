# semalume-py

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

- `tokenize(input, entry=None)` → `TokenStream` (`tokens`, typed `diagnostics` →
  `StreamDiagnostic`, `reconstructs`, `errors`)
- `tokenize_batch(inputs, entry=None)` → ordered `list[TokenStream]`; `precompile()` →
  number of prepared PARG plans
- `semantic_stream(input, entry=None)` → `SemanticStream` (`source`, `provenance`, `tokens`,
  `diagnostics`, `id`, `reconstructs`)
- `present(input, theme_json, vocabulary_json, profile_json=None, entry=None)` → `Presentation`
  (`theme`, `profile`, `media`, `spans` → `PresentationSpan` with `style` → `PresentationStyle`)
- `semantic_tokens(input, encoding="utf-16", entry=None)` → `SemanticTokens`; `editor_tokens(...)`
  → `EditorTokens` (`encoding`, `result_id`, `legend` → `TokenLegend` with `type_name`/
  `modifier_names`, `data`)
- `format(input, model_json=None, mode="full", ...)` → `FormatResult` (`edits` → `FormatEdit`,
  `formatted`, `changed()`)
- `cst(input, entry=None)` → `Cst` (`root_node()`, `node(index)`, `node_by_id(id)`,
  `children_of(index)`, `text(input, index)`, nodes → `CstNode` with `leaf()`)
- `render_html(input, theme_json, entry=None)`
- `render_ansi(input, theme_json, vocabulary_json, mode="truecolor", entry=None, profile_json=None)`
- `render_css(theme_json, vocabulary_json, profile_json=None)` (static)
- `present_json(input, theme_json, vocabulary_json, profile_json=None, entry=None)` — medium-neutral presentation expression
- `render_latex(...)`, `render_pdf(...) -> bytes`, `render_docx(...) -> bytes`, `render_docx_xml(...) -> str`
- `semantic_tokens_json(input, encoding="utf-16", entry=None)`, `editor_tokens_json(...)`
- `format_json(input, model_json=None, mode="full", start=None, end=None, offset=None, typed=None, entry=None)`

Validation functions (matching `semalume-rs validate` / `semalume validate`):

- `semalume_py.validate_language(language_dir, vocabulary_path, build_dir=None)` → `ValidationReport`
  (`ok`, `diagnostics` → `ValidationDiagnostic`, `errors()`, `warnings()`)
- `semalume_py.validate_artifact(classification_path, grammar_path, vocabulary_path=None)` →
  `ValidationReport`

All style parameters are JSON strings for compiled theme/vocabulary packages. Document-style
flavors are derived themes (`semalume_theme "<id>" { extends "<base>" ... }` compiled to a complete
`semalume.theme` package), so no separate profile is needed. The runtime validates checksums and
pairs the grammar/semantics packages on load.

## Resolver helpers (shared cache, bundles, lockfiles)

The wheel also ships a pure-Python `semalume` package that resolves compiled artifacts
from the shared cache, from `semalume.bundle` manifests, and from `semalume.lock`
lockfiles. These helpers are read-only and network-free: they never download, never
write the cache, and do not require the native `semalume_py` extension to resolve paths.
They verify exact blob bytes (sha256), canonical artifact checksums (SML 9 Clause 10;
PARG artifacts exclude `checksum` and `byte_checksum`), compatibility rules (runtime
range, vocabulary version, schema major), and embedded-language closures.

```python
import semalume

# Shared cache: $SEMALUME_CACHE -> $XDG_CACHE_HOME/semalume -> ~/.cache/semalume
resolved = semalume.resolve_from_cache("json")
# or: resolve_from_cache("json", ">=1.0.0, <2.0.0", cache_root="/path/to/cache")

print(resolved["version"], resolved["checksum"], resolved["grammar_checksum"])
print(resolved["paths"])          # {"package": ..., "grammar": ..., "semantics": ...}
print(resolved["file_sha256"])    # verified sha256 of the exact file bytes
print(resolved["embedded"])       # transitive embedded closure ids
print(resolved["embedded_artifacts"])  # id -> resolved dict (when include_embedded=True)

# Bundle: directory containing semalume.bundle.json, or the manifest path itself
resolved = semalume.resolve_from_bundle("/path/to/bundle", "html")

# Lockfile: pinned entry resolved against the shared cache (default) or a bundle
resolved = semalume.resolve_from_lockfile("/path/to/semalume.lock.json", "json")
resolved = semalume.resolve_from_lockfile(
    "/path/to/semalume.lock.json", "html", bundle_path="/path/to/bundle"
)

# Optional native runtime convenience (imports semalume_py lazily)
runtime = semalume.load_runtime(resolved)
```

Resolution result keys: `kind`, `id`, `version`, `schema_version`, `checksum`
(semantics package checksum), `grammar_checksum` (PARG artifact checksum),
`source_hash`, `embedded`, `paths` (absolute paths per artifact role), `file_sha256`,
`source`, `source_path`, and `embedded_artifacts` (mapping embedded language id to its
resolved dict when `include_embedded=True`, the default). Theme and formatting results
use `paths["theme"]` / `paths["formatting"]`.

Compatibility checks and diagnostics:

- Missing artifacts raise `semalume.ArtifactNotFoundError` with an actionable message
  naming the id/version and suggesting `semalume data install <id>` (e.g.
  ``missing artifact json@1.0.0: run `semalume data install json` or
  `semalume data fetch <collection.json>` ``).
- Runtime range, vocabulary version, and schema major mismatches raise
  `semalume.CompatibilityError`, naming both versions (e.g.
  `bundle 1.0.0 requires runtime >= 0.1.0, < 1.0.0; this runtime is 1.0.3`).
- Byte digest and canonical checksum failures raise `semalume.ChecksumMismatchError`.
- Missing embedded languages raise `semalume.EmbeddedClosureError`.
- Lockfile verification failures raise `semalume.LockMismatchError`.

Collections and lockfiles:

```python
import semalume

collection = semalume.load_collection("path/to/metanorma-default.collection.json")
available = semalume.load_bundle("path/to/bundle").entries  # or cache index / refs
pinned = semalume.resolve_collection(collection, available)
# semver constraints: *, exact, >= <= > < = != (comma conjunction), ^, ~

lock = semalume.load_lockfile("path/to/semalume.lock.json")
semalume.verify_lockfile(lock, collection, available)  # raises LockMismatchError
mismatches = semalume.lockfile_mismatches(lock, collection, available)  # deterministic list
```

Other exported helpers: `default_cache_root` / `cache_root`, `load_cache_index`,
`load_bundle` (`Bundle.resolve(...)`), `canonical_json` / `compute_checksum` /
`parg_artifact_checksum`, and the version constraint helpers (`parse_constraint`,
`satisfies`, `best_matching_version`).

## Release verification and provenance

Every GitHub release publishes the precompiled wheels, `SHA256SUMS`, and an
SPDX SBOM when the dependency graph is available. The release and PyPI
publish workflows also attest the wheels with GitHub artifact attestations
(Sigstore bundle, SLSA build provenance predicate
`https://slsa.dev/provenance/v1`); PyPI uploads additionally carry PEP 740
attestations from trusted publishing. Verify a download before installing:

```sh
sha256sum -c SHA256SUMS --ignore-missing
for whl in semalume-<version>-*.whl; do
  gh attestation verify "$whl" --repo semalume/semalume-py
done
gh attestation verify SHA256SUMS --repo semalume/semalume-py
```

Wheels are built by maturin in platform containers with `SOURCE_DATE_EPOCH=0`
and a pinned engine tag (`semalume-rs`), but are not yet verified
bit-reproducible; their integrity and origin rest on checksums and
attestations. See `semalume/.github/PROVENANCE.md` for the organization
policy, the release provenance gate, and the documented limitations.
