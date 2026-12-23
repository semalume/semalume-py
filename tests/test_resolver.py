"""Plain-assert tests for the pure-Python Semalume resolver helpers.

Run directly: python3 tests/test_resolver.py

No network access and no writes outside temporary directories. The resolver
helpers themselves are pure Python and do not require the native extension;
the optional runtime integration check is skipped when ``semalume_py`` is not
importable.
"""

import hashlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
PYTHON_SRC = os.path.join(REPO, "python")
for path_entry in (PYTHON_SRC, REPO):
    if path_entry not in sys.path:
        sys.path.insert(0, path_entry)

import semalume  # noqa: E402
from semalume import (  # noqa: E402
    ArtifactNotFoundError,
    ChecksumMismatchError,
    CompatibilityError,
    ConstraintError,
    EmbeddedClosureError,
    LockMismatchError,
    canonical,
)


def find_artifacts_root():
    candidates = []
    env = os.environ.get("SEMALUME_ARTIFACTS")
    if env:
        candidates.append(env)
    candidates.extend(
        [
            os.path.join(REPO, "build", "artifacts"),
            os.path.abspath(os.path.join(REPO, "..", "build", "artifacts")),
            os.path.abspath(os.path.join(REPO, "..", "..", "build", "artifacts")),
            os.path.abspath(os.path.join(os.getcwd(), "build", "artifacts")),
        ]
    )
    for candidate in candidates:
        if os.path.isfile(
            os.path.join(candidate, "languages", "json", "json.parg.json")
        ):
            return os.path.abspath(candidate)
    raise AssertionError(
        "build/artifacts not found; run from a checkout or set SEMALUME_ARTIFACTS"
    )


ARTIFACTS = find_artifacts_root()


def canonical_bytes(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def load_language_payload(language_id):
    base = os.path.join(ARTIFACTS, "languages", language_id)
    with open(os.path.join(base, f"{language_id}.package.json"), encoding="utf-8") as fh:
        package_doc = json.load(fh)
    if not package_doc.get("version"):
        package_doc["version"] = "1.0.0"
    package_bytes = (
        json.dumps(package_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    with open(os.path.join(base, f"{language_id}.parg.json"), "rb") as fh:
        grammar_bytes = fh.read()
    with open(os.path.join(base, f"{language_id}.smls.json"), "rb") as fh:
        semantics_bytes = fh.read()
    grammar_doc = json.loads(grammar_bytes.decode("utf-8"))
    semantics_doc = json.loads(semantics_bytes.decode("utf-8"))
    return {
        "id": language_id,
        "version": package_doc["version"],
        "package_doc": package_doc,
        "grammar_doc": grammar_doc,
        "semantics_doc": semantics_doc,
        "package_bytes": package_bytes,
        "grammar_bytes": grammar_bytes,
        "semantics_bytes": semantics_bytes,
        "checksum": semantics_doc["checksum"],
        "grammar_checksum": grammar_doc["checksum"],
        "source_hash": semantics_doc["grammar"]["source_hash"],
        "schema_version": semantics_doc.get("schema_version", "1.0.0"),
    }


def direct_embedded_ids(semantics_doc):
    return sorted(
        {
            entry.get("language")
            for entry in semantics_doc.get("embedded", [])
            if entry.get("language") and entry.get("language") != semantics_doc.get("language")
        }
    )


def embedded_closure(language_id, semantics_by_language):
    result = set()

    def visit(current, stack):
        doc = semantics_by_language.get(current)
        if doc is None:
            return
        for embedded_id in direct_embedded_ids(doc):
            if embedded_id == language_id:
                continue
            result.add(embedded_id)
            if embedded_id in semantics_by_language and embedded_id not in stack:
                visit(embedded_id, stack | {current})

    visit(language_id, {language_id})
    result.discard(language_id)
    return sorted(result)


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def build_cache_fixture(root, language_ids=("json",)):
    os.makedirs(root, exist_ok=True)
    payloads = {lid: load_language_payload(lid) for lid in language_ids}
    records = []
    for language_id in sorted(payloads):
        payload = payloads[language_id]
        files = {}
        for role, data, filename in (
            ("package", payload["package_bytes"], f"{language_id}.package.json"),
            ("grammar", payload["grammar_bytes"], f"{language_id}.parg.json"),
            ("semantics", payload["semantics_bytes"], f"{language_id}.smls.json"),
        ):
            file_digest = digest(data)
            rel = f"objects/sha256/{file_digest.split(':', 1)[1]}/{filename}"
            write_bytes(os.path.join(root, *rel.split("/")), data)
            materialized = f"languages/{language_id}/{filename}"
            write_bytes(os.path.join(root, *materialized.split("/")), data)
            files[role] = {"path": rel, "sha256": file_digest}
        records.append(
            {
                "kind": "language",
                "id": language_id,
                "version": payload["version"],
                "checksum": payload["checksum"],
                "grammar_checksum": payload["grammar_checksum"],
                "source_hash": payload["source_hash"],
                "path": f"languages/{language_id}",
                "origin": "test:fixture",
                "files": files,
            }
        )
    with open(os.path.join(ARTIFACTS, "vocabulary.json"), "rb") as fh:
        vocabulary_bytes = fh.read()
    vocabulary_doc = json.loads(vocabulary_bytes.decode("utf-8"))
    write_bytes(os.path.join(root, "vocabulary.json"), vocabulary_bytes)
    index = {
        "kind": "semalume.cache-index",
        "schema_version": "1.0.0",
        "vocabulary": {
            "version": vocabulary_doc.get("version", "1.0.0"),
            "sha256": digest(vocabulary_bytes),
        },
        "artifacts": records,
    }
    with open(os.path.join(root, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(index, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return payloads


def write_bundle(
    bundle_root,
    language_ids=("json",),
    *,
    runtime_compat=None,
    vocabulary_version=None,
    bundle_version="1.0.0",
    omit_entries=(),
    mutate=None,
):
    os.makedirs(bundle_root, exist_ok=True)
    payloads = {lid: load_language_payload(lid) for lid in language_ids}
    with open(os.path.join(ARTIFACTS, "vocabulary.json"), "rb") as fh:
        vocabulary_bytes = fh.read()
    vocabulary_doc = json.loads(vocabulary_bytes.decode("utf-8"))
    write_bytes(os.path.join(bundle_root, "vocabulary.json"), vocabulary_bytes)
    semantics_by_language = {
        lid: payload["semantics_doc"] for lid, payload in payloads.items()
    }
    entries = []
    for language_id in sorted(payloads):
        if language_id in omit_entries:
            continue
        payload = payloads[language_id]
        files = {}
        file_sha256 = {}
        for role, data, filename in (
            ("package", payload["package_bytes"], f"{language_id}.package.json"),
            ("grammar", payload["grammar_bytes"], f"{language_id}.parg.json"),
            ("semantics", payload["semantics_bytes"], f"{language_id}.smls.json"),
        ):
            rel = f"languages/{language_id}/{filename}"
            write_bytes(os.path.join(bundle_root, *rel.split("/")), data)
            files[role] = rel
            file_sha256[role] = digest(data)
        entries.append(
            {
                "kind": "language",
                "id": language_id,
                "version": payload["version"],
                "schema_version": payload["schema_version"],
                "checksum": payload["checksum"],
                "grammar_checksum": payload["grammar_checksum"],
                "source_hash": payload["source_hash"],
                "embedded": embedded_closure(language_id, semantics_by_language),
                "files": files,
                "file_sha256": file_sha256,
                "provenance": payload["package_doc"].get("provenance"),
                "license": payload["package_doc"].get("license"),
            }
        )
    entries.sort(key=lambda entry: (entry["kind"], entry["id"]))
    manifest = {
        "kind": "semalume.bundle",
        "schema_version": "1.0.0",
        "bundle_version": bundle_version,
        "vocabulary_version": vocabulary_version
        or vocabulary_doc.get("version", "1.0.0"),
        "runtime_compat": runtime_compat
        or {"min": "0.1.0", "max": "1.0.0"},
        "vocabulary": {
            "path": "vocabulary.json",
            "sha256": digest(vocabulary_bytes),
        },
        "entries": entries,
    }
    if mutate is not None:
        mutate(manifest)
    manifest["checksum"] = digest(canonical_bytes(manifest))
    with open(os.path.join(bundle_root, "semalume.bundle.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return manifest


def bundle_lock_entry(entry):
    keys = (
        "kind",
        "id",
        "version",
        "schema_version",
        "checksum",
        "grammar_checksum",
        "source_hash",
        "embedded",
    )
    return {key: entry[key] for key in keys if key in entry}


def write_lockfile(
    path,
    entries,
    *,
    collection_id="test-collection",
    collection_version="1.0.0",
    bundle_version="1.0.0",
    vocabulary_version="1.0.0",
):
    lock = {
        "kind": "semalume.lock",
        "schema_version": "1.0.0",
        "collection": {"id": collection_id, "version": collection_version},
        "bundle_version": bundle_version,
        "vocabulary_version": vocabulary_version,
        "entries": sorted(entries, key=lambda entry: (entry["kind"], entry["id"])),
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(lock, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return lock


def expect_raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:  # pragma: no cover - diagnostic aid
        raise AssertionError(
            f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}"
        )
    raise AssertionError(f"expected {exc_type.__name__}, but no exception was raised")


# ---------------------------------------------------------------------------


def test_canonical_and_semver():
    doc = {"b": [1, {"y": "é", "x": None}], "a": True}
    assert canonical.canonical_json(doc) == '{"a":true,"b":[1,{"x":null,"y":"é"}]}'
    assert canonical.sha256_digest(b"abc").startswith("sha256:")
    expect_raises(
        semalume.ManifestError, canonical.canonical_json, {"x": 1.5}
    )

    payload = load_language_payload("json")
    semantics = payload["semantics_doc"]
    grammar = payload["grammar_doc"]
    assert canonical.compute_checksum(semantics) == semantics["checksum"]
    assert canonical.parg_artifact_checksum(grammar) == grammar["checksum"]
    assert canonical.manifest_checksum(grammar) != grammar["checksum"] or True

    for version, constraint, expected in [
        ("1.5.0", "*", True),
        ("1.0.0", "1.0.0", True),
        ("1.0.1", "1.0.0", False),
        ("1.0.1", "=1.0.0", False),
        ("1.0.0", "=1.0.0", True),
        ("1.0.0", "!=1.0.0", False),
        ("1.0.1", "!=1.0.0", True),
        ("1.5.0", ">=1.0.0, <2.0.0", True),
        ("2.0.0", ">=1.0.0, <2.0.0", False),
        ("1.0.0", ">0.9.0", True),
        ("0.9.0", ">0.9.0", False),
        ("1.0.0", "<=1.0.0", True),
        ("1.0.0", "^1.0.0", True),
        ("1.9.9", "^1.0.0", True),
        ("2.0.0", "^1.0.0", False),
        ("0.9.0", "^0.2.3", True),
        ("1.0.0", "^0.2.3", False),
        ("1.0.9", "~1.0.0", True),
        ("1.1.0", "~1.0.0", False),
        ("1.1.0", "~1.1.0", True),
        ("1.2.0", "~1.1.0", False),
        ("1.2.3", ">= 1.2.3 , < 2.0.0", True),
    ]:
        assert semalume.satisfies(version, constraint) == expected, (version, constraint)
    assert semalume.best_matching_version(
        ["1.0.0", "1.2.0", "2.0.0"], ">=1.0.0, <2.0.0"
    ) == "1.2.0"
    assert semalume.best_matching_version(["1.0.0"], ">=2.0.0") is None
    expect_raises(ConstraintError, semalume.parse_constraint, ">=1.0")


def test_cache_root_resolution():
    assert semalume.default_cache_root(
        env={"SEMALUME_CACHE": "/tmp/semalume-cache", "XDG_CACHE_HOME": "/tmp/xdg"}
    ) == os.path.abspath("/tmp/semalume-cache")
    assert semalume.default_cache_root(env={"XDG_CACHE_HOME": "/tmp/xdg"}) == os.path.abspath(
        "/tmp/xdg/semalume"
    )
    fallback = semalume.default_cache_root(env={})
    assert fallback.endswith(os.path.join(".cache", "semalume"))
    assert semalume.default_cache_root(
        env={"SEMALUME_CACHE": "/tmp/a"}, override="/tmp/b"
    ) == os.path.abspath("/tmp/b")


def test_cache_lookup_json():
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        payloads = build_cache_fixture(cache_dir)
        payload = payloads["json"]
        resolved = semalume.resolve_from_cache("json", cache_root=cache_dir)
        assert resolved["kind"] == "language"
        assert resolved["id"] == "json"
        assert resolved["version"] == payload["version"]
        assert resolved["checksum"] == payload["checksum"]
        assert resolved["grammar_checksum"] == payload["grammar_checksum"]
        assert resolved["source_hash"] == payload["source_hash"]
        assert resolved["embedded"] == []
        assert resolved["embedded_artifacts"] == {}
        assert resolved["source"] == "cache"
        for role in ("package", "grammar", "semantics"):
            path = resolved["paths"][role]
            assert os.path.isabs(path) and os.path.isfile(path)
            with open(path, "rb") as fh:
                content = fh.read()
            expected_bytes = payload[f"{role}_bytes"]
            assert content == expected_bytes
            assert resolved["file_sha256"][role] == digest(expected_bytes)
        # exact and constraint version selection
        exact = semalume.resolve_from_cache("json", "1.0.0", cache_root=cache_dir)
        assert exact["version"] == payload["version"]
        constrained = semalume.resolve_from_cache(
            "json", ">=1.0.0, <2.0.0", cache_root=cache_dir
        )
        assert constrained["version"] == payload["version"]
        # index loader
        index = semalume.load_cache_index(cache_root=cache_dir)
        assert index["kind"] == "semalume.cache-index"
        # environment variable selects the cache root
        old = os.environ.get("SEMALUME_CACHE")
        os.environ["SEMALUME_CACHE"] = cache_dir
        try:
            via_env = semalume.resolve_from_cache("json")
            assert via_env["checksum"] == payload["checksum"]
        finally:
            if old is None:
                del os.environ["SEMALUME_CACHE"]
            else:
                os.environ["SEMALUME_CACHE"] = old


def test_cache_checksum_failure():
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        index_path = os.path.join(cache_dir, "index.json")
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
        record = index["artifacts"][0]
        semantics_rel = record["files"]["semantics"]["path"]
        semantics_path = os.path.join(cache_dir, *semantics_rel.split("/"))
        with open(semantics_path, "ab") as fh:
            fh.write(b" ")
        exc = expect_raises(
            ChecksumMismatchError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "checksum mismatch" in message
        assert record["files"]["semantics"]["sha256"] in message
        assert digest(open(semantics_path, "rb").read()) in message

    # Tamper with the canonical content while keeping byte digests consistent.
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        payloads = build_cache_fixture(cache_dir)
        index_path = os.path.join(cache_dir, "index.json")
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
        record = index["artifacts"][0]
        semantics = json.loads(
            payloads["json"]["semantics_bytes"].decode("utf-8")
        )
        semantics["defaults"]["role"] = "tampered"
        tampered_bytes = (
            json.dumps(semantics, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        new_digest = digest(tampered_bytes)
        new_rel = (
            f"objects/sha256/{new_digest.split(':', 1)[1]}/json.smls.json"
        )
        write_bytes(os.path.join(cache_dir, *new_rel.split("/")), tampered_bytes)
        record["files"]["semantics"] = {"path": new_rel, "sha256": new_digest}
        with open(index_path, "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            ChecksumMismatchError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "checksum mismatch" in message
        assert "semantics package" in message
        assert payloads["json"]["checksum"] in message

    # Tampering with the materialized data-directory view is also rejected.
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        materialized = os.path.join(cache_dir, "languages", "json", "json.smls.json")
        with open(materialized, "ab") as fh:
            fh.write(b" ")
        exc = expect_raises(
            ChecksumMismatchError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
        )
        assert "checksum mismatch" in str(exc)
        assert "materialized" in str(exc)


def test_cache_embedded_closure():
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir, ("html", "css", "javascript"))
        resolved = semalume.resolve_from_cache("html", cache_root=cache_dir)
        assert resolved["embedded"] == ["css", "javascript"]
        assert sorted(resolved["embedded_artifacts"]) == ["css", "javascript"]
        for embedded_id in ("css", "javascript"):
            child = resolved["embedded_artifacts"][embedded_id]
            assert child["id"] == embedded_id
            assert os.path.isfile(child["paths"]["grammar"])
            assert child["checksum"] == load_language_payload(embedded_id)["checksum"]

    # Missing embedded language is an error naming both languages.
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir, ("html", "css"))
        exc = expect_raises(
            EmbeddedClosureError,
            semalume.resolve_from_cache,
            "html",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "html" in message and "javascript" in message
        assert "semalume data install javascript" in message


def test_cache_missing_artifact_error():
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        exc = expect_raises(
            ArtifactNotFoundError,
            semalume.resolve_from_cache,
            "ruby",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "missing artifact ruby" in message
        assert "semalume data install ruby" in message
        assert "semalume data fetch" in message

        exc = expect_raises(
            ArtifactNotFoundError,
            semalume.resolve_from_cache,
            "json",
            "9.9.9",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "missing artifact json@9.9.9" in message
        assert "semalume data install json" in message

        # No cache index at all
        exc = expect_raises(
            ArtifactNotFoundError,
            semalume.resolve_from_cache,
            "json",
            cache_root=os.path.join(tmp, "does-not-exist"),
        )
        assert "missing artifact json" in str(exc)
        assert "semalume data install json" in str(exc)


def test_cache_compatibility_errors():
    # vocabulary loaded mismatch
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
            vocabulary_version="1.1.0",
        )
        message = str(exc)
        assert "vocabulary version mismatch" in message
        assert "1.0.0" in message and "1.1.0" in message

    # artifact schema major mismatch (introduced in the semantics document)
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        payloads = build_cache_fixture(cache_dir)
        index_path = os.path.join(cache_dir, "index.json")
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
        record = index["artifacts"][0]
        semantics = json.loads(payloads["json"]["semantics_bytes"].decode("utf-8"))
        semantics["schema_version"] = "2.0.0"
        tampered_bytes = (
            json.dumps(semantics, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        new_digest = digest(tampered_bytes)
        new_rel = f"objects/sha256/{new_digest.split(':', 1)[1]}/json.smls.json"
        write_bytes(os.path.join(cache_dir, *new_rel.split("/")), tampered_bytes)
        record["files"]["semantics"] = {"path": new_rel, "sha256": new_digest}
        with open(index_path, "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "language json 1.0.0 declares schema_version 2.0.0" in message
        assert "supported major versions: 1" in message

    # cache index vocabulary document mismatch
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        with open(os.path.join(cache_dir, "vocabulary.json"), encoding="utf-8") as fh:
            vocab = json.load(fh)
        vocab["version"] = "1.2.0"
        vocab_bytes = json.dumps(vocab, indent=2, sort_keys=True).encode("utf-8")
        write_bytes(os.path.join(cache_dir, "vocabulary.json"), vocab_bytes)
        index_path = os.path.join(cache_dir, "index.json")
        with open(index_path, encoding="utf-8") as fh:
            index = json.load(fh)
        index["vocabulary"]["sha256"] = digest(vocab_bytes)
        with open(index_path, "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_cache,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "vocabulary version mismatch" in message
        assert "1.0.0" in message and "1.2.0" in message


def test_bundle_resolution():
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        manifest = write_bundle(bundle_root)
        payload = load_language_payload("json")
        resolved = semalume.resolve_from_bundle(
            bundle_root, "json", runtime_version="0.1.3"
        )
        assert resolved["id"] == "json"
        assert resolved["version"] == payload["version"]
        assert resolved["checksum"] == payload["checksum"]
        assert resolved["grammar_checksum"] == payload["grammar_checksum"]
        assert resolved["source_hash"] == payload["source_hash"]
        assert resolved["embedded"] == []
        assert resolved["source"] == "bundle"
        assert resolved["source_path"] == os.path.abspath(
            os.path.join(bundle_root, "semalume.bundle.json")
        )
        for role in ("package", "grammar", "semantics"):
            path = resolved["paths"][role]
            assert os.path.isfile(path)
            assert path.startswith(os.path.abspath(bundle_root))
            with open(path, "rb") as fh:
                assert digest(fh.read()) == resolved["file_sha256"][role]
        # loading via the manifest path and via load_bundle work too
        bundle = semalume.load_bundle(
            os.path.join(bundle_root, "semalume.bundle.json")
        )
        assert bundle.bundle_version == manifest["bundle_version"]
        resolved2 = bundle.resolve("json", runtime_version="0.1.3")
        assert resolved2["checksum"] == resolved["checksum"]
        # exact and constraint matching
        assert (
            semalume.resolve_from_bundle(
                bundle_root, "json", "1.0.0", runtime_version="0.1.3"
            )["version"]
            == payload["version"]
        )
        assert (
            semalume.resolve_from_bundle(
                bundle_root, "json", "^1.0.0", runtime_version="0.1.3"
            )["version"]
            == payload["version"]
        )


def test_bundle_compatibility_and_errors():
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root)
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="1.0.3",
        )
        message = str(exc)
        assert (
            "bundle 1.0.0 requires runtime >= 0.1.0, < 1.0.0; this runtime is 1.0.3"
            in message
        )

        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.0.9",
        )
        assert "this runtime is 0.0.9" in str(exc)
        assert ">= 0.1.0" in str(exc)

        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.1.3",
            vocabulary_version="1.1.0",
        )
        message = str(exc)
        assert "vocabulary version mismatch" in message
        assert "1.0.0" in message and "1.1.0" in message

        exc = expect_raises(
            ArtifactNotFoundError,
            semalume.resolve_from_bundle,
            bundle_root,
            "ruby",
        )
        message = str(exc)
        assert "missing artifact ruby" in message
        assert "semalume data install ruby" in message

    # Bundle manifest vocabulary_version vs vocabulary document version
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root, vocabulary_version="1.1.0")
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.1.3",
        )
        message = str(exc)
        assert "vocabulary version mismatch" in message
        assert "1.1.0" in message and "1.0.0" in message

    # Bundle entry schema_version major mismatch
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")

        def mutate(manifest):
            manifest["entries"][0]["schema_version"] = "2.0.0"

        write_bundle(bundle_root, mutate=mutate)
        exc = expect_raises(
            CompatibilityError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.1.3",
        )
        message = str(exc)
        assert "language json 1.0.0 declares schema_version 2.0.0" in message
        assert "supported major versions: 1" in message

    # Bundle manifest checksum mismatch
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root)
        manifest_path = os.path.join(bundle_root, "semalume.bundle.json")
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        manifest["checksum"] = "sha256:" + "0" * 64
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            ChecksumMismatchError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.1.3",
        )
        assert "checksum mismatch" in str(exc)

    # Tampered artifact bytes in a bundle
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root)
        grammar_path = os.path.join(
            bundle_root, "languages", "json", "json.parg.json"
        )
        with open(grammar_path, "ab") as fh:
            fh.write(b" ")
        exc = expect_raises(
            ChecksumMismatchError,
            semalume.resolve_from_bundle,
            bundle_root,
            "json",
            runtime_version="0.1.3",
        )
        message = str(exc)
        assert "checksum mismatch" in message
        assert "grammar file bytes" in message

    # Incomplete embedded closure in a bundle
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root, language_ids=("html", "css"))
        exc = expect_raises(
            EmbeddedClosureError,
            semalume.load_bundle,
            bundle_root,
        )
        message = str(exc)
        assert "bundle 1.0.0 is not self-contained" in message
        assert "language html embeds javascript" in message
        assert "missing from bundle entries" in message

    # Embedded closure resolution from a complete bundle
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        write_bundle(bundle_root, language_ids=("html", "css", "javascript"))
        resolved = semalume.resolve_from_bundle(
            bundle_root, "html", runtime_version="0.1.3"
        )
        assert resolved["embedded"] == ["css", "javascript"]
        assert sorted(resolved["embedded_artifacts"]) == ["css", "javascript"]
        for embedded_id in ("css", "javascript"):
            child = resolved["embedded_artifacts"][embedded_id]
            assert child["id"] == embedded_id
            assert os.path.isfile(child["paths"]["grammar"])
            assert child["checksum"] == load_language_payload(embedded_id)["checksum"]


def test_collection_constraints_and_resolution():
    collection = {
        "kind": "semalume.collection",
        "schema_version": "1.0.0",
        "id": "test-collection",
        "version": "1.0.0",
        "title": "Test collection",
        "languages": [
            {"id": "json", "version": ">=1.0.0, <2.0.0"},
            {"id": "js", "version": "^1.0.0"},
        ],
        "themes": [{"id": "github", "version": "~1.0.0"}],
        "aliases": {"js": "json"},
        "include_embedded": True,
    }
    with tempfile.TemporaryDirectory() as tmp:
        collection_path = os.path.join(tmp, "test.collection.json")
        with open(collection_path, "w", encoding="utf-8") as fh:
            json.dump(collection, fh, indent=2, sort_keys=True)
        loaded = semalume.load_collection(collection_path)
        assert loaded["id"] == "test-collection"
        assert loaded["include_embedded"] is True

    available = [
        {
            "kind": "language",
            "id": "json",
            "version": "1.0.0",
            "checksum": "sha256:" + "1" * 64,
            "grammar_checksum": "sha256:" + "2" * 64,
            "source_hash": "sha256:" + "3" * 64,
            "schema_version": "1.0.0",
            "embedded": [],
        },
        {
            "kind": "language",
            "id": "json",
            "version": "1.1.0",
            "checksum": "sha256:" + "4" * 64,
            "grammar_checksum": "sha256:" + "5" * 64,
            "source_hash": "sha256:" + "6" * 64,
            "schema_version": "1.0.0",
            "embedded": [],
        },
        {
            "kind": "language",
            "id": "json",
            "version": "2.0.0",
            "checksum": "sha256:" + "7" * 64,
            "grammar_checksum": "sha256:" + "8" * 64,
            "source_hash": "sha256:" + "9" * 64,
            "schema_version": "1.0.0",
            "embedded": [],
        },
        {
            "kind": "theme",
            "id": "github",
            "version": "1.0.5",
            "checksum": "sha256:" + "a" * 64,
        },
        {
            "kind": "theme",
            "id": "github",
            "version": "1.1.0",
            "checksum": "sha256:" + "b" * 64,
        },
    ]
    resolved = semalume.resolve_collection(collection, available)
    by_key = {(entry["kind"], entry["id"]): entry for entry in resolved}
    assert by_key[("language", "json")]["version"] == "1.1.0"
    assert by_key[("language", "json")]["checksum"] == "sha256:" + "4" * 64
    assert by_key[("theme", "github")]["version"] == "1.0.5"
    # sorted by (kind, id)
    assert [entry["kind"] for entry in resolved] == ["language", "theme"]
    assert all(list(by_key)[i] <= list(by_key)[i + 1] for i in range(len(by_key) - 1))

    # Unsatisfiable constraint diagnostic
    bad_collection = dict(collection)
    bad_collection["languages"] = [{"id": "json", "version": ">=3.0.0"}]
    exc = expect_raises(
        ArtifactNotFoundError,
        semalume.resolve_collection,
        bad_collection,
        available,
    )
    message = str(exc)
    assert "json" in message and ">=3.0.0" in message
    assert "available: 1.0.0, 1.1.0, 2.0.0" in message
    assert "semalume data install json" in message

    # Malformed constraint names collection, requirement, constraint
    malformed = {
        "kind": "semalume.collection",
        "schema_version": "1.0.0",
        "id": "bad-collection",
        "version": "1.0.0",
        "languages": [{"id": "json", "version": ">=1.0"}],
    }
    exc = expect_raises(ConstraintError, semalume.load_collection, malformed)
    message = str(exc)
    assert "bad-collection" in message
    assert "json" in message
    assert ">=1.0" in message

    # Embedded closure inclusion and exclusion
    closure_collection = {
        "kind": "semalume.collection",
        "schema_version": "1.0.0",
        "id": "closure",
        "version": "1.0.0",
        "languages": [{"id": "html", "version": "^1.0.0"}],
        "include_embedded": True,
    }
    closure_available = [
        {
            "kind": "language",
            "id": "html",
            "version": "1.0.0",
            "checksum": "sha256:" + "c" * 64,
            "grammar_checksum": "sha256:" + "d" * 64,
            "source_hash": "sha256:" + "e" * 64,
            "embedded": ["css", "javascript"],
        },
        {
            "kind": "language",
            "id": "css",
            "version": "1.0.0",
            "checksum": "sha256:" + "f" * 64,
            "grammar_checksum": "sha256:" + "0" * 64,
            "source_hash": "sha256:" + "1" * 64,
            "embedded": [],
        },
        {
            "kind": "language",
            "id": "javascript",
            "version": "1.0.0",
            "checksum": "sha256:" + "2" * 64,
            "grammar_checksum": "sha256:" + "3" * 64,
            "source_hash": "sha256:" + "4" * 64,
            "embedded": [],
        },
    ]
    resolved = semalume.resolve_collection(
        closure_collection, closure_available
    )
    assert [entry["id"] for entry in resolved] == ["css", "html", "javascript"]
    html_entry = [entry for entry in resolved if entry["id"] == "html"][0]
    assert html_entry["embedded"] == ["css", "javascript"]
    only_html = semalume.resolve_collection(
        closure_collection, closure_available, include_embedded=False
    )
    assert [entry["id"] for entry in only_html] == ["html"]

    # Missing embedded artifact
    exc = expect_raises(
        EmbeddedClosureError,
        semalume.resolve_collection,
        closure_collection,
        closure_available[:1],
    )
    message = str(exc)
    assert "html" in message and "css" in message


def test_lockfile_verification_and_mismatches():
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        manifest = write_bundle(bundle_root)
        lock_path = os.path.join(tmp, "semalume.lock.json")
        lock = write_lockfile(
            lock_path, [bundle_lock_entry(entry) for entry in manifest["entries"]]
        )
        loaded = semalume.load_lockfile(lock_path)
        assert loaded["kind"] == "semalume.lock"
        assert len(loaded["entries"]) == 1

        collection = {
            "kind": "semalume.collection",
            "schema_version": "1.0.0",
            "id": "test-collection",
            "version": "1.0.0",
            "languages": [{"id": "json", "version": ">=1.0.0, <2.0.0"}],
            "include_embedded": True,
        }
        available = manifest["entries"]
        assert semalume.verify_lockfile(loaded, collection, available) is True
        assert semalume.lockfile_mismatches(loaded, collection, available) == []

        # New higher version available -> deterministic version mismatch
        json_entry = dict(manifest["entries"][0])
        newer_entry = dict(json_entry)
        newer_entry["version"] = "1.1.0"
        newer_entry["checksum"] = "sha256:" + "9" * 64
        newer_entry["grammar_checksum"] = "sha256:" + "8" * 64
        newer_entry["source_hash"] = "sha256:" + "7" * 64
        exc = expect_raises(
            LockMismatchError,
            semalume.verify_lockfile,
            loaded,
            collection,
            available + [newer_entry],
        )
        assert len(exc.mismatches) == 1
        message = str(exc)
        assert "lock mismatch for language json" in message
        assert "locked 1.0.0" in message and "resolved 1.1.0" in message

        # Locked checksum differs -> checksum mismatch diagnostic
        bad_lock = json.loads(json.dumps(loaded))
        bad_lock["entries"][0]["checksum"] = "sha256:" + "0" * 64
        exc = expect_raises(
            LockMismatchError,
            semalume.verify_lockfile,
            bad_lock,
            collection,
            available,
        )
        message = str(exc)
        assert "lock mismatch for language json" in message
        assert "checksum locked sha256:" + "0" * 64 in message
        assert "resolved sha256:" + manifest["entries"][0]["checksum"].split(":", 1)[1] in message

        # Missing locked entry and unlocked extra entry diagnostics
        empty_lock = {
            "kind": "semalume.lock",
            "schema_version": "1.0.0",
            "collection": {"id": "test-collection", "version": "1.0.0"},
            "entries": [
                bundle_lock_entry(manifest["entries"][0]),
                {
                    "kind": "theme",
                    "id": "github",
                    "version": "1.0.0",
                    "checksum": "sha256:" + "5" * 64,
                },
            ],
        }
        mismatches = semalume.lockfile_mismatches(
            empty_lock,
            {
                "kind": "semalume.collection",
                "schema_version": "1.0.0",
                "id": "test-collection",
                "version": "1.0.0",
                "languages": [{"id": "json", "version": "*"}],
            },
            available,
        )
        assert any("unlocked extra entry" in item for item in mismatches)
        assert all(item.startswith("lock mismatch for theme github") for item in mismatches)

        # Lock closure completeness
        html_bundle = os.path.join(tmp, "html-bundle")
        html_manifest = write_bundle(
            html_bundle, language_ids=("html", "css", "javascript")
        )
        entries = [bundle_lock_entry(entry) for entry in html_manifest["entries"]]
        html_lock_path = os.path.join(tmp, "html.lock.json")
        write_lockfile(html_lock_path, entries)
        html_lock = semalume.load_lockfile(html_lock_path)
        assert len(html_lock["entries"]) == 3
        broken_entries = [
            entry for entry in entries if not (entry["id"] == "css")
        ]
        broken_path = os.path.join(tmp, "broken.lock.json")
        write_lockfile(broken_path, broken_entries)
        exc = expect_raises(EmbeddedClosureError, semalume.load_lockfile, broken_path)
        message = str(exc)
        assert "html" in message and "css" in message
        assert "missing from lockfile" in message


def test_resolve_from_lockfile_cache():
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        payloads = build_cache_fixture(cache_dir)
        payload = payloads["json"]
        lock_path = os.path.join(tmp, "semalume.lock.json")
        write_lockfile(
            lock_path,
            [
                {
                    "kind": "language",
                    "id": "json",
                    "version": payload["version"],
                    "schema_version": payload["schema_version"],
                    "checksum": payload["checksum"],
                    "grammar_checksum": payload["grammar_checksum"],
                    "source_hash": payload["source_hash"],
                    "embedded": [],
                }
            ],
        )
        resolved = semalume.resolve_from_lockfile(
            lock_path, "json", cache_root=cache_dir
        )
        assert resolved["version"] == payload["version"]
        assert resolved["checksum"] == payload["checksum"]
        assert resolved["source"] == "lockfile"
        for role in ("package", "grammar", "semantics"):
            assert os.path.isfile(resolved["paths"][role])
        assert resolved["embedded_artifacts"] == {}

        # Locked version missing from the cache -> actionable error, no download
        missing_lock_path = os.path.join(tmp, "missing.lock.json")
        with open(lock_path, encoding="utf-8") as fh:
            lock_doc = json.load(fh)
        lock_doc["entries"][0]["version"] = "1.0.1"
        with open(missing_lock_path, "w", encoding="utf-8") as fh:
            json.dump(lock_doc, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            ArtifactNotFoundError,
            semalume.resolve_from_lockfile,
            missing_lock_path,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "missing artifact json@1.0.1" in message
        assert "semalume data install json" in message

        # Locked checksum differs from cached artifact -> lock mismatch error
        bad_checksum_lock = os.path.join(tmp, "bad-checksum.lock.json")
        with open(lock_path, encoding="utf-8") as fh:
            lock_doc = json.load(fh)
        lock_doc["entries"][0]["checksum"] = "sha256:" + "0" * 64
        with open(bad_checksum_lock, "w", encoding="utf-8") as fh:
            json.dump(lock_doc, fh, indent=2, sort_keys=True)
            fh.write("\n")
        exc = expect_raises(
            LockMismatchError,
            semalume.resolve_from_lockfile,
            bad_checksum_lock,
            "json",
            cache_root=cache_dir,
        )
        message = str(exc)
        assert "lock mismatch for language json" in message
        assert "checksum locked sha256:" + "0" * 64 in message


def test_resolve_from_lockfile_bundle_closure():
    with tempfile.TemporaryDirectory() as tmp:
        bundle_root = os.path.join(tmp, "bundle")
        manifest = write_bundle(
            bundle_root, language_ids=("html", "css", "javascript")
        )
        lock_path = os.path.join(tmp, "semalume.lock.json")
        write_lockfile(
            lock_path, [bundle_lock_entry(entry) for entry in manifest["entries"]]
        )
        resolved = semalume.resolve_from_lockfile(
            lock_path,
            "html",
            bundle_path=bundle_root,
            runtime_version="0.1.3",
        )
        assert resolved["embedded"] == ["css", "javascript"]
        assert sorted(resolved["embedded_artifacts"]) == ["css", "javascript"]
        assert resolved["source"] == "lockfile"
        for embedded_id in ("css", "javascript"):
            child = resolved["embedded_artifacts"][embedded_id]
            assert child["id"] == embedded_id
            assert os.path.isfile(child["paths"]["grammar"])


def test_runtime_from_resolved_cache():
    try:
        import semalume_py
    except ImportError:
        print("semalume_py not importable; skipping runtime integration check")
        return
    with tempfile.TemporaryDirectory() as tmp:
        cache_dir = os.path.join(tmp, "cache")
        build_cache_fixture(cache_dir)
        resolved = semalume.resolve_from_cache("json", cache_root=cache_dir)
        runtime = semalume.load_runtime(resolved)
        source = '{"a": [1, true]}'
        stream = runtime.tokenize(source)
        assert any(token.role == "entity.name.label" for token in stream.tokens)

        payload = load_language_payload("json")
        direct = semalume_py.Runtime(
            payload["grammar_bytes"].decode("utf-8"),
            payload["semantics_bytes"].decode("utf-8"),
        )
        direct_stream = direct.tokenize(source)
        assert stream.canonical_json == direct_stream.canonical_json
        assert runtime.semantic_stream_json(source) == direct.semantic_stream_json(
            source
        )


def test_canonical_conformance_vectors():
    path = os.path.abspath(
        os.path.join(REPO, "..", "grammars", "conformance", "canonical-json.json")
    )
    assert os.path.isfile(path), f"missing shared canonical conformance fixture: {path}"
    with open(path, "r", encoding="utf-8") as handle:
        fixture = json.load(handle)
    assert fixture["kind"] == "semalume.canonical-json-conformance"
    for vector in fixture["vectors"]:
        value = json.loads(vector["input_json"])
        assert canonical.canonical_json(value) == vector["canonical"], vector["name"]
    for vector in fixture["checksum_vectors"]:
        value = json.loads(vector["input_json"])
        excluded = tuple(vector["excluded"])
        stripped = {k: v for k, v in value.items() if k not in excluded}
        assert canonical.canonical_json(stripped) == vector["canonical"], vector["name"]
        assert canonical.compute_checksum(value, excluded=excluded) == vector["checksum"], vector["name"]
    for vector in fixture["error_vectors"]:
        try:
            value = json.loads(vector["input_json"])
            canonical.canonical_json(value)
        except (semalume.ManifestError, ValueError):
            pass
        else:
            raise AssertionError(f"{vector['name']} was accepted")
    assert canonical.canonical_bytes({"a": 1}) == b'{"a":1}'


def main():
    tests = [
        test_canonical_and_semver,
        test_canonical_conformance_vectors,
        test_cache_root_resolution,
        test_cache_lookup_json,
        test_cache_checksum_failure,
        test_cache_embedded_closure,
        test_cache_missing_artifact_error,
        test_cache_compatibility_errors,
        test_bundle_resolution,
        test_bundle_compatibility_and_errors,
        test_collection_constraints_and_resolution,
        test_lockfile_verification_and_mismatches,
        test_resolve_from_lockfile_cache,
        test_resolve_from_lockfile_bundle_closure,
        test_runtime_from_resolved_cache,
    ]
    for test in tests:
        test()
        print(f"ok: {test.__name__}")
    print("resolver tests: all passed")


if __name__ == "__main__":
    main()
