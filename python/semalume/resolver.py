"""Pure-Python resolvers for the shared Semalume data cache, bundles, and lockfiles.

The helpers in this module are read-only and network-free: they never write to
disk, never fetch anything, and never require the native ``semalume_py``
extension. They verify the exact bytes of artifact blobs, the canonical
artifact checksums (SML 9 Clause 10), compatibility rules (Clause 15), and
embedded-language closures (Clause 11/13/15).

Public entry points:

- :func:`default_cache_root` — resolve the shared cache root.
- :func:`load_cache_index`, :func:`resolve_from_cache`
- :func:`load_bundle`, :func:`resolve_from_bundle`
- :func:`load_collection`, :func:`resolve_collection`
- :func:`load_lockfile`, :func:`verify_lockfile`, :func:`lockfile_mismatches`,
  :func:`resolve_from_lockfile`
- :func:`load_runtime` — optional convenience building ``semalume_py.Runtime``
  from a resolved language.
"""

from __future__ import annotations

import copy
import json
import os
import re

from .canonical import (
    compute_checksum,
    digests_equal,
    is_sha256,
    manifest_checksum,
    normalize_digest,
    require_sha256,
    sha256_digest,
    verify_canonical_checksum,
)
from .errors import (
    ArtifactNotFoundError,
    ChecksumMismatchError,
    CompatibilityError,
    ConstraintError,
    EmbeddedClosureError,
    LockMismatchError,
    ManifestError,
    SemalumeError,
    checksum_mismatch_message,
    missing_artifact_message,
    unsatisfied_constraint_message,
)
from .semver import (
    Constraint,
    best_matching_version,
    combine_constraints,
    is_version,
    max_version,
    parse_constraint,
    parse_version,
)

SUPPORTED_SCHEMA_MAJOR = 1
_RUNTIME_VERSION_FALLBACK = "0.1.3"
_OBJECT_PATH_RE = re.compile(r"(?:^|/)objects/sha256/([0-9a-f]{64})/")
_LANGUAGE_ROLES = ("package", "grammar", "semantics")
_LANGUAGE_OPTIONAL_ROLES = ("compiled",)
_LANGUAGE_FILENAMES = {
    "package": "{id}.package.json",
    "grammar": "{id}.parg.json",
    "semantics": "{id}.smls.json",
    "compiled": "{id}.compiled.json",
}
_KINDS = ("language", "theme", "formatting")


def default_runtime_version():
    """Return the Semalume Python runtime version (package version if known)."""
    try:
        from importlib.metadata import version as _dist_version

        version_text = _dist_version("semalume")
        if version_text:
            return version_text
    except Exception:
        pass
    return _RUNTIME_VERSION_FALLBACK


# Kept as a readable alias for callers that expect a runtime_version() helper.
runtime_version = default_runtime_version


def _majors(value):
    if isinstance(value, int):
        return (value,)
    if isinstance(value, (list, tuple, set)):
        parsed = tuple(int(item) for item in value)
        if not parsed:
            raise ManifestError("supported schema major versions must be non-empty")
        return parsed
    raise ManifestError(f"invalid supported schema major versions: {value!r}")


def _supported_text(supported):
    return ", ".join(str(item) for item in supported)


def default_cache_root(env=None, *, override=None):
    """Resolve the shared cache root.

    Order: explicit ``override``, ``$SEMALUME_CACHE``,
    ``$XDG_CACHE_HOME/semalume``, then ``~/.cache/semalume``.
    """
    if override is not None and str(override):
        return os.path.abspath(os.path.expanduser(str(override)))
    environment = os.environ if env is None else env
    semalume_cache = environment.get("SEMALUME_CACHE")
    if semalume_cache:
        return os.path.abspath(os.path.expanduser(str(semalume_cache)))
    xdg_cache = environment.get("XDG_CACHE_HOME")
    if xdg_cache:
        return os.path.abspath(
            os.path.join(os.path.expanduser(str(xdg_cache)), "semalume")
        )
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".cache", "semalume"))


cache_root = default_cache_root
resolve_cache_root = default_cache_root


def _safe_join(root, relative):
    if not isinstance(relative, str) or not relative:
        raise ManifestError(f"expected a relative path, got {relative!r}")
    if os.path.isabs(relative):
        raise ManifestError(f"path must be relative to the root: {relative}")
    root_norm = os.path.normpath(os.path.abspath(root))
    full = os.path.normpath(os.path.join(root_norm, relative))
    if not (full == root_norm or full.startswith(root_norm + os.sep)):
        raise ManifestError(f"path escapes its root: {relative}")
    return full


def _load_json_file(path, *, subject):
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise ManifestError(f"{subject} not found: {path}")
    except OSError as exc:
        raise ManifestError(f"cannot read {subject} {path}: {exc}")
    doc = _parse_json_object(raw, subject=subject, path=path)
    return doc, raw


def _parse_json_object(raw, *, subject, path=None):
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        where = f" at {path}" if path else ""
        raise ManifestError(f"{subject}{where} is not valid JSON: {exc}")
    if not isinstance(doc, dict):
        raise ManifestError(f"{subject} must be a JSON object")
    return doc


def _read_blob(path, *, kind, artifact_id, version, display):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        if kind == "language":
            raise ArtifactNotFoundError(
                missing_artifact_message(artifact_id, version)
                + f" (missing file {display})",
                kind=kind,
                artifact_id=artifact_id,
                version=version,
            )
        raise ManifestError(f"missing artifact file {display}: {path}")
    except OSError as exc:
        raise ManifestError(f"cannot read artifact file {path}: {exc}")


def _check_schema_version(
    doc,
    *,
    label,
    supported,
    required=True,
    field="schema_version",
):
    if field not in doc or doc[field] is None:
        if required:
            raise ManifestError(f"{label}: missing {field}")
        return None
    schema = doc[field]
    if not isinstance(schema, str):
        raise ManifestError(f"{label}: {field} must be a string (got {schema!r})")
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", schema.strip())
    if not match:
        raise ManifestError(
            f"{label}: malformed {field} {schema!r}: expected MAJOR.MINOR.PATCH"
        )
    major = int(match.group(1))
    if major not in supported:
        raise CompatibilityError(
            f"{label} declares schema_version {schema}; "
            f"supported major versions: {_supported_text(supported)}",
            kind="schema",
            recorded=schema,
            loaded=_supported_text(supported),
        )
    return schema


def _verify_object_path_digest(relative_path, actual_digest, *, subject):
    if not relative_path:
        return
    match = _OBJECT_PATH_RE.search(str(relative_path).replace("\\", "/"))
    if not match:
        return
    expected = "sha256:" + match.group(1)
    if actual_digest != expected:
        raise ChecksumMismatchError(
            f"checksum mismatch for {subject} object path: expected {expected}, "
            f"computed {actual_digest} ({relative_path})",
            expected=expected,
            actual=actual_digest,
            subject=subject,
        )


def _verify_bytes_digest(actual_digest, expected, *, subject, path=None):
    if expected is None:
        return
    require_sha256(expected, field="sha256", subject=subject)
    if actual_digest != expected:
        raise ChecksumMismatchError(
            checksum_mismatch_message(subject, expected, actual_digest, path),
            expected=expected,
            actual=actual_digest,
            subject=subject,
            path=path,
        )


def _direct_embedded_ids(semantics_doc, *, label):
    raw = semantics_doc.get("embedded", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ManifestError(f"{label} semantics embedded must be an array")
    ids = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ManifestError(
                f"{label} semantics has malformed embedded entry: {item!r}"
            )
        language = item.get("language")
        if not isinstance(language, str) or not language:
            raise ManifestError(
                f"{label} semantics has malformed embedded entry: {item!r}"
            )
        ids.add(language)
    return sorted(ids)


def _verify_language_payload(
    language_id,
    version,
    *,
    blobs,
    paths,
    rel_paths=None,
    ref=None,
    expected_file_sha=None,
    supported_majors=(SUPPORTED_SCHEMA_MAJOR,),
    expected_vocabulary_version=None,
    expected_vocabulary_source="bundle",
    loaded_vocabulary_version=None,
):
    ref = ref or {}
    expected_file_sha = expected_file_sha or {}
    rel_paths = rel_paths or {}
    label = f"language {language_id} {version}"

    for role in _LANGUAGE_ROLES:
        if role not in blobs:
            raise ManifestError(f"{label}: missing {role} bytes")

    actual_file_sha = {}
    for role in _LANGUAGE_ROLES:
        data = blobs[role]
        digest = sha256_digest(data)
        actual_file_sha[role] = digest
        expected = expected_file_sha.get(role)
        if expected is not None:
            require_sha256(expected, field=f"file_sha256.{role}", subject=label)
            if digest != expected:
                raise ChecksumMismatchError(
                    checksum_mismatch_message(
                        f"{label} {role} file bytes",
                        expected,
                        digest,
                        paths.get(role),
                    ),
                    expected=expected,
                    actual=digest,
                    subject=label,
                    path=paths.get(role),
                )
        _verify_object_path_digest(
            rel_paths.get(role),
            digest,
            subject=f"{label} {role}",
        )
    for role in _LANGUAGE_OPTIONAL_ROLES:
        if role not in blobs:
            continue
        digest = sha256_digest(blobs[role])
        actual_file_sha[role] = digest
        expected = expected_file_sha.get(role)
        if expected is not None:
            require_sha256(expected, field=f"file_sha256.{role}", subject=label)
            if digest != expected:
                raise ChecksumMismatchError(
                    checksum_mismatch_message(
                        f"{label} {role} file bytes",
                        expected,
                        digest,
                        paths.get(role),
                    ),
                    expected=expected,
                    actual=digest,
                    subject=label,
                    path=paths.get(role),
                )
        _verify_object_path_digest(
            rel_paths.get(role),
            digest,
            subject=f"{label} {role}",
        )

    package_doc = _parse_json_object(
        blobs["package"], subject=f"{label} package", path=paths.get("package")
    )
    grammar_doc = _parse_json_object(
        blobs["grammar"], subject=f"{label} grammar", path=paths.get("grammar")
    )
    semantics_doc = _parse_json_object(
        blobs["semantics"], subject=f"{label} semantics", path=paths.get("semantics")
    )

    if package_doc.get("kind") != "semalume.language-package":
        raise ManifestError(
            f"{label} package kind is {package_doc.get('kind')!r}, "
            "expected 'semalume.language-package'"
        )
    if package_doc.get("id") != language_id:
        raise ManifestError(
            f"{label} package id is {package_doc.get('id')!r}, "
            f"expected {language_id!r}"
        )
    package_version = package_doc.get("version") or "1.0.0"
    if package_version != version:
        raise ManifestError(
            f"{label} package declares version {package_version!r}, "
            f"expected {version!r}"
        )
    if semantics_doc.get("kind") != "semalume.semantics":
        raise ManifestError(
            f"{label} semantics kind is {semantics_doc.get('kind')!r}, "
            "expected 'semalume.semantics'"
        )
    if semantics_doc.get("language") != language_id:
        raise ManifestError(
            f"{label} semantics language is {semantics_doc.get('language')!r}, "
            f"expected {language_id!r}"
        )

    declared_schemas = {}
    if ref.get("schema_version") is not None:
        _check_schema_version(ref, label=label, supported=supported_majors, required=True)
        declared_schemas["reference"] = ref["schema_version"]
    for doc_name, doc in (
        ("package", package_doc),
        ("semantics", semantics_doc),
        ("grammar", grammar_doc),
    ):
        if doc.get("schema_version") is not None:
            _check_schema_version(doc, label=label, supported=supported_majors, required=False)
            declared_schemas[doc_name] = doc["schema_version"]
    if "reference" in declared_schemas:
        for doc_name in ("package", "semantics", "grammar"):
            if (
                doc_name in declared_schemas
                and declared_schemas[doc_name] != declared_schemas["reference"]
            ):
                raise ManifestError(
                    f"{label}: {doc_name} schema_version "
                    f"{declared_schemas[doc_name]} differs from reference "
                    f"schema_version {declared_schemas['reference']}"
                )
    schema_version = (
        ref.get("schema_version")
        or semantics_doc.get("schema_version")
        or package_doc.get("schema_version")
        or grammar_doc.get("schema_version")
    )

    expected_semantics_checksum = ref.get("checksum")
    if expected_semantics_checksum is not None:
        require_sha256(
            expected_semantics_checksum, field="checksum", subject=f"{label} reference"
        )
    semantics_checksum = verify_canonical_checksum(
        semantics_doc,
        expected=expected_semantics_checksum,
        stored_field="checksum",
        excluded=("checksum",),
        subject=f"semantics package for {label}",
        path=paths.get("semantics"),
        require_stored=True,
    )

    expected_grammar_checksum = ref.get("grammar_checksum")
    if expected_grammar_checksum is not None:
        require_sha256(
            expected_grammar_checksum,
            field="grammar_checksum",
            subject=f"{label} reference",
        )
    grammar_checksum = verify_canonical_checksum(
        grammar_doc,
        expected=expected_grammar_checksum,
        stored_field="checksum",
        excluded=("checksum", "byte_checksum"),
        subject=f"grammar artifact for {label}",
        path=paths.get("grammar"),
        require_stored=True,
    )

    sem_grammar = semantics_doc.get("grammar")
    if not isinstance(sem_grammar, dict):
        sem_grammar = {}
    if sem_grammar.get("checksum") is not None and not digests_equal(
        sem_grammar["checksum"], grammar_checksum
    ):
        raise ChecksumMismatchError(
            checksum_mismatch_message(
                f"{label} semantics grammar pairing",
                sem_grammar["checksum"],
                grammar_checksum,
                paths.get("semantics"),
            ),
            expected=sem_grammar["checksum"],
            actual=grammar_checksum,
            subject=label,
            path=paths.get("semantics"),
        )

    source_candidates = []
    if sem_grammar.get("source_hash") is not None:
        source_candidates.append(("semantics", sem_grammar["source_hash"]))
    if grammar_doc.get("source_hash") is not None:
        source_candidates.append(("grammar", grammar_doc["source_hash"]))
    package_artifacts = package_doc.get("artifacts")
    if not isinstance(package_artifacts, dict):
        package_artifacts = {}
    package_grammar = package_artifacts.get("grammar")
    if isinstance(package_grammar, dict) and package_grammar.get("source_hash") is not None:
        source_candidates.append(("package", package_grammar["source_hash"]))
    if ref.get("source_hash") is not None:
        source_candidates.append(("reference", ref["source_hash"]))
    if not source_candidates:
        raise ManifestError(f"{label}: missing source_hash")
    primary_source_hash = normalize_digest(str(source_candidates[0][1]))
    if not is_sha256(primary_source_hash):
        raise ManifestError(
            f"{label}: malformed source_hash {source_candidates[0][1]!r}"
        )
    for origin, candidate in source_candidates[1:]:
        normalized = normalize_digest(str(candidate))
        if not is_sha256(normalized):
            raise ManifestError(f"{label}: malformed source_hash {candidate!r} ({origin})")
        if normalized != primary_source_hash:
            raise ChecksumMismatchError(
                f"source_hash mismatch for {label}: {origin} has {candidate}, "
                f"expected {primary_source_hash}",
                expected=primary_source_hash,
                actual=normalized,
                subject=label,
            )

    if isinstance(package_artifacts, dict):
        package_semantics = package_artifacts.get("semantics")
        if isinstance(package_grammar, dict):
            package_grammar_checksum = package_grammar.get("checksum")
            if package_grammar_checksum is not None and not digests_equal(
                package_grammar_checksum, grammar_checksum
            ):
                raise ChecksumMismatchError(
                    checksum_mismatch_message(
                        f"{label} package grammar checksum",
                        package_grammar_checksum,
                        grammar_checksum,
                        paths.get("package"),
                    ),
                    expected=package_grammar_checksum,
                    actual=grammar_checksum,
                    subject=label,
                    path=paths.get("package"),
                )
        if isinstance(package_semantics, dict):
            package_semantics_checksum = package_semantics.get("checksum")
            if package_semantics_checksum is not None and not digests_equal(
                package_semantics_checksum, semantics_checksum
            ):
                raise ChecksumMismatchError(
                    checksum_mismatch_message(
                        f"{label} package semantics checksum",
                        package_semantics_checksum,
                        semantics_checksum,
                        paths.get("package"),
                    ),
                    expected=package_semantics_checksum,
                    actual=semantics_checksum,
                    subject=label,
                    path=paths.get("package"),
                )

    recorded_vocabulary = semantics_doc.get("vocabulary_version")
    if recorded_vocabulary is not None and not isinstance(recorded_vocabulary, str):
        raise ManifestError(
            f"{label} semantics vocabulary_version must be a string "
            f"(got {recorded_vocabulary!r})"
        )
    if (
        expected_vocabulary_version is not None
        and recorded_vocabulary is not None
        and recorded_vocabulary != expected_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: {expected_vocabulary_source} records "
            f"{expected_vocabulary_version} but language {language_id} {version} "
            f"records {recorded_vocabulary}",
            kind="vocabulary",
            recorded=expected_vocabulary_version,
            loaded=recorded_vocabulary,
        )
    if (
        loaded_vocabulary_version is not None
        and recorded_vocabulary is not None
        and recorded_vocabulary != loaded_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: language {language_id} {version} "
            f"records {recorded_vocabulary} but the loaded vocabulary is "
            f"{loaded_vocabulary_version}",
            kind="vocabulary",
            recorded=recorded_vocabulary,
            loaded=loaded_vocabulary_version,
        )

    direct_embedded = _direct_embedded_ids(semantics_doc, label=label)

    if "compiled" in blobs:
        compiled_doc = _parse_json_object(
            blobs["compiled"],
            subject=f"{label} compiled plan",
            path=paths.get("compiled"),
        )
        if compiled_doc.get("kind") != "semalume.compiled-plan":
            raise ManifestError(
                f"{label} compiled plan kind is {compiled_doc.get('kind')!r}, "
                "expected 'semalume.compiled-plan'"
            )
        _check_schema_version(
            compiled_doc,
            label=f"{label} compiled plan",
            supported=supported_majors,
            required=True,
        )
        if compiled_doc.get("plan_format_version") != 1:
            raise CompatibilityError(
                f"{label} compiled plan format version "
                f"{compiled_doc.get('plan_format_version')!r} is not supported",
                kind="schema",
            )
        verify_canonical_checksum(
            compiled_doc,
            stored_field="checksum",
            excluded=("checksum",),
            subject=f"{label} compiled plan",
            path=paths.get("compiled"),
            require_stored=True,
        )
        if compiled_doc.get("main_language") != language_id:
            raise ManifestError(
                f"{label} compiled plan main_language is "
                f"{compiled_doc.get('main_language')!r}, expected {language_id!r}"
            )
        compiled_ids = [
            item.get("id")
            for item in (compiled_doc.get("languages") or [])
            if isinstance(item, dict)
        ]
        if language_id not in compiled_ids:
            raise ManifestError(
                f"{label} compiled plan does not contain language {language_id!r}"
            )
        compiled_sources = [
            item
            for item in (compiled_doc.get("sources") or [])
            if isinstance(item, dict) and item.get("language") == language_id
        ]
        if not compiled_sources:
            raise ManifestError(
                f"{label} compiled plan sources do not include {language_id!r}"
            )
        source = compiled_sources[0]
        for field, expected_value in (
            ("grammar_checksum", grammar_checksum),
            ("semantics_checksum", semantics_checksum),
            ("source_hash", primary_source_hash),
        ):
            if source.get(field) != expected_value:
                raise ChecksumMismatchError(
                    checksum_mismatch_message(
                        f"{label} compiled plan {field}",
                        expected_value,
                        str(source.get(field)),
                        paths.get("compiled"),
                    ),
                    expected=expected_value,
                    actual=source.get(field),
                    subject=label,
                    path=paths.get("compiled"),
                )

    roles_present = [role for role in _LANGUAGE_ROLES if role in blobs]
    roles_present += [
        role for role in _LANGUAGE_OPTIONAL_ROLES if role in blobs
    ]

    result = {
        "kind": "language",
        "id": language_id,
        "version": version,
        "checksum": semantics_checksum,
        "grammar_checksum": grammar_checksum,
        "source_hash": primary_source_hash,
        "paths": {
            role: os.path.abspath(paths[role]) for role in roles_present
        },
        "file_sha256": actual_file_sha,
        "_direct_embedded": direct_embedded,
    }
    if schema_version is not None:
        result["schema_version"] = schema_version
    if recorded_vocabulary is not None:
        result["vocabulary_version"] = recorded_vocabulary
    return result


def _public_result(info, *, source, source_path, include_embedded):
    out = {
        key: value
        for key, value in info.items()
        if key not in ("_direct_embedded", "_embedded_map", "embedded_artifacts")
    }
    out["source"] = source
    out["source_path"] = source_path
    paths = out.get("paths")
    if isinstance(paths, dict):
        for role, path in paths.items():
            out[f"{role}_path"] = path
    if out.get("kind") == "language" and "checksum" in out:
        out["semantics_checksum"] = out["checksum"]
    if include_embedded:
        embedded_map = info.get("_embedded_map") or {}
        out["embedded_artifacts"] = {
            artifact_id: _public_result(
                child,
                source=source,
                source_path=source_path,
                include_embedded=False,
            )
            for artifact_id, child in sorted(embedded_map.items())
        }
    return out


def _verify_materialized_copy(root, record, kind, artifact_id, role, expected_digest, *, subject):
    """Verify the materialized data-directory view copy when it exists."""
    record_path = record.get("path")
    if not isinstance(record_path, str) or not record_path:
        return
    if kind == "language":
        filename = _LANGUAGE_FILENAMES[role].format(id=artifact_id)
        relative = f"{record_path.rstrip('/')}/{filename}"
    elif kind == "theme":
        relative = f"themes/{artifact_id}.smlt.json"
    else:
        relative = f"formatting/{artifact_id}.smlf.json"
    try:
        materialized = _safe_join(root, relative)
    except ManifestError:
        return
    if not os.path.isfile(materialized):
        return
    try:
        with open(materialized, "rb") as handle:
            raw = handle.read()
    except OSError:
        return
    actual = sha256_digest(raw)
    if actual != expected_digest:
        raise ChecksumMismatchError(
            checksum_mismatch_message(subject, expected_digest, actual, materialized),
            expected=expected_digest,
            actual=actual,
            subject=subject,
            path=materialized,
        )


# ---------------------------------------------------------------------------
# Cache resolution


def _validate_cache_index(index, path, supported_majors):
    if index.get("kind") != "semalume.cache-index":
        raise ManifestError(
            f"cache index {path}: kind is {index.get('kind')!r}, "
            "expected 'semalume.cache-index'"
        )
    _check_schema_version(
        index,
        label=f"cache index ({path})",
        supported=supported_majors,
        required=True,
    )
    artifacts = index.get("artifacts")
    if not isinstance(artifacts, list):
        raise ManifestError(f"cache index {path}: artifacts must be an array")


def _validate_cache_record(record):
    if not isinstance(record, dict):
        raise ManifestError("cache index artifact record must be an object")
    for field in ("kind", "id", "version", "checksum", "path", "origin"):
        if not record.get(field):
            raise ManifestError(
                f"cache index record missing required field {field!r}: {record!r}"
            )
    kind = record["kind"]
    if kind not in _KINDS:
        raise ManifestError(f"cache index record has unknown kind {kind!r}")
    if not isinstance(record["id"], str) or not record["id"]:
        raise ManifestError("cache index record id must be a non-empty string")
    parse_version(record["version"], context=f"cache index version for {record['id']}")
    require_sha256(
        record["checksum"],
        field="checksum",
        subject=f"cache index entry {kind} {record['id']} {record['version']}",
    )
    if kind == "language":
        for field in ("grammar_checksum", "source_hash"):
            if field not in record:
                raise ManifestError(
                    f"cache index language {record['id']} {record['version']} "
                    f"missing required field {field!r}"
                )
            require_sha256(
                record[field],
                field=field,
                subject=f"cache index entry {kind} {record['id']} {record['version']}",
            )


def load_cache_index(cache_root=None, *, env=None, supported_schema_major=SUPPORTED_SCHEMA_MAJOR):
    """Load and validate ``<cache>/index.json`` (kind ``semalume.cache-index``)."""
    root = default_cache_root(env=env, override=cache_root)
    index_path = os.path.join(root, "index.json")
    index, _raw = _load_json_file(index_path, subject="Semalume cache index")
    _validate_cache_index(index, index_path, _majors(supported_schema_major))
    return index


def _record_versions(candidates):
    return sorted({record["version"] for record in candidates}, key=parse_version)


def _pick_highest(candidates):
    best = None
    best_tuple = None
    for record in candidates:
        version_tuple = parse_version(
            record.get("version"),
            context=f"{record.get('kind')} {record.get('id')} version",
        )
        if best_tuple is None or version_tuple > best_tuple:
            best, best_tuple = record, version_tuple
    return best


def _select_record(records, kind, artifact_id, version, *, source_label):
    if not isinstance(records, list):
        raise ManifestError(f"{source_label}: artifacts must be an array")
    candidates = [
        record
        for record in records
        if isinstance(record, dict)
        and record.get("kind") == kind
        and record.get("id") == artifact_id
    ]
    for record in candidates:
        parse_version(
            record.get("version"),
            context=f"{source_label} record for {kind} {artifact_id}",
        )
    message_version = version if is_version(version) else None
    if not candidates:
        raise ArtifactNotFoundError(
            missing_artifact_message(artifact_id, message_version),
            kind=kind,
            artifact_id=artifact_id,
            version=version,
        )
    if version is None:
        return _pick_highest(candidates)
    if is_version(version):
        target = parse_version(version)
        matches = [
            record
            for record in candidates
            if parse_version(record["version"]) == target
        ]
        if not matches:
            raise ArtifactNotFoundError(
                missing_artifact_message(artifact_id, version),
                kind=kind,
                artifact_id=artifact_id,
                version=version,
            )
        return matches[0]
    constraint = parse_constraint(
        str(version) if not isinstance(version, str) else version,
        context=f"{source_label} lookup for {kind} {artifact_id}",
    )
    matching = [
        record
        for record in candidates
        if constraint.matches(parse_version(record["version"]))
    ]
    if not matching:
        available = _record_versions(candidates)
        raise ArtifactNotFoundError(
            unsatisfied_constraint_message(kind, artifact_id, version, available),
            kind=kind,
            artifact_id=artifact_id,
            version=version,
        )
    return _pick_highest(matching)


def _cache_file_map(root, record, kind, artifact_id):
    subject = f"cache index entry {kind} {artifact_id} {record.get('version')}"
    files = record.get("files")
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise ManifestError(f"{subject}: files must be an object")
    if kind == "language":
        roles = list(_LANGUAGE_ROLES)
        for optional_role in _LANGUAGE_OPTIONAL_ROLES:
            if files.get(optional_role) is not None:
                roles.append(optional_role)
    elif kind == "theme":
        roles = ("theme",)
    else:
        roles = ("formatting",)
    rel_paths = {}
    abs_paths = {}
    expected = {}
    for role in roles:
        entry = files.get(role)
        relative = None
        sha = None
        if isinstance(entry, str):
            relative = entry
        elif isinstance(entry, dict):
            relative = entry.get("path")
            sha = entry.get("sha256")
            if sha is not None:
                require_sha256(sha, field=f"files.{role}.sha256", subject=subject)
        elif entry is not None:
            raise ManifestError(f"{subject}: files.{role} must be an object or path")
        if relative is None:
            if role in _LANGUAGE_OPTIONAL_ROLES:
                continue
            record_path = record.get("path")
            if kind == "language":
                if not record_path:
                    raise ManifestError(f"{subject}: missing files.{role} and path")
                filename = _LANGUAGE_FILENAMES[role].format(id=artifact_id)
                relative = f"{record_path.rstrip('/')}/{filename}"
            elif kind == "theme":
                relative = f"themes/{artifact_id}.smlt.json"
            else:
                relative = f"formatting/{artifact_id}.smlf.json"
        if not isinstance(relative, str) or not relative:
            raise ManifestError(f"{subject}: files.{role} path is missing")
        rel_paths[role] = relative
        abs_paths[role] = _safe_join(root, relative)
        if sha is not None:
            expected[role] = sha
    return rel_paths, abs_paths, expected


def _cache_vocabulary_version(root, index, *, loaded_vocabulary_version, supported_majors):
    vocabulary = index.get("vocabulary")
    if vocabulary is None:
        return None
    if not isinstance(vocabulary, dict):
        raise ManifestError("cache index vocabulary must be an object")
    indexed_version = vocabulary.get("version")
    if indexed_version is not None:
        parse_version(indexed_version, context="cache index vocabulary version")
    indexed_sha = vocabulary.get("sha256")
    if indexed_sha is not None:
        require_sha256(indexed_sha, field="vocabulary.sha256", subject="cache index")
    vocabulary_path = os.path.join(root, "vocabulary.json")
    cache_version = indexed_version
    if os.path.isfile(vocabulary_path):
        try:
            with open(vocabulary_path, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            raise ManifestError(f"cannot read cache vocabulary {vocabulary_path}: {exc}")
        actual = sha256_digest(raw)
        if indexed_sha is not None:
            _verify_bytes_digest(
                actual,
                indexed_sha,
                subject="cache vocabulary file bytes",
                path=vocabulary_path,
            )
        doc = _parse_json_object(
            raw, subject="cache vocabulary", path=vocabulary_path
        )
        _check_schema_version(
            doc,
            label=f"vocabulary ({vocabulary_path})",
            supported=supported_majors,
            required=False,
        )
        doc_version = doc.get("version")
        if doc_version is not None:
            parse_version(doc_version, context="cache vocabulary version")
            if indexed_version is not None and doc_version != indexed_version:
                raise CompatibilityError(
                    f"vocabulary version mismatch: cache index records "
                    f"{indexed_version} but the vocabulary is {doc_version}",
                    kind="vocabulary",
                    recorded=indexed_version,
                    loaded=doc_version,
                )
            if cache_version is None:
                cache_version = doc_version
    if (
        loaded_vocabulary_version is not None
        and cache_version is not None
        and cache_version != loaded_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: cache vocabulary is {cache_version} "
            f"but the loaded vocabulary is {loaded_vocabulary_version}",
            kind="vocabulary",
            recorded=cache_version,
            loaded=loaded_vocabulary_version,
        )
    return cache_version


def _resolve_cache_language(
    root,
    index,
    record,
    *,
    supported_majors,
    loaded_vocabulary_version,
    cache_vocabulary_version,
    include_embedded,
):
    records = index.get("artifacts", [])
    base_memo = {}
    resolved_by_id = {}
    completed_keys = set()

    def base_for(entry_record):
        key = (entry_record.get("id"), entry_record.get("version"))
        if key in base_memo:
            return base_memo[key]
        _validate_cache_record(entry_record)
        language_id = entry_record["id"]
        version = entry_record["version"]
        rel_paths, abs_paths, expected = _cache_file_map(
            root, entry_record, "language", language_id
        )
        blobs = {
            role: _read_blob(
                abs_paths[role],
                kind="language",
                artifact_id=language_id,
                version=version,
                display=rel_paths[role],
            )
            for role in abs_paths
        }
        base = _verify_language_payload(
            language_id,
            version,
            blobs=blobs,
            paths=abs_paths,
            rel_paths=rel_paths,
            ref=entry_record,
            expected_file_sha=expected,
            supported_majors=supported_majors,
            expected_vocabulary_version=cache_vocabulary_version,
            expected_vocabulary_source="cache vocabulary",
            loaded_vocabulary_version=loaded_vocabulary_version,
        )
        for role in abs_paths:
            _verify_materialized_copy(
                root,
                entry_record,
                "language",
                language_id,
                role,
                base["file_sha256"][role],
                subject=f"language {language_id} {version} materialized {role} file bytes",
            )
        base_memo[key] = base
        return base

    def resolve_node(entry_record, stack):
        language_id = entry_record["id"]
        version = entry_record["version"]
        key = (language_id, version)
        if key in stack:
            return None
        if key in completed_keys and language_id in resolved_by_id:
            return resolved_by_id[language_id]
        info = base_for(entry_record)
        stack.add(key)
        closure = set()
        for embedded_id in info["_direct_embedded"]:
            if embedded_id == language_id:
                continue
            closure.add(embedded_id)
            candidates = [
                candidate
                for candidate in records
                if isinstance(candidate, dict)
                and candidate.get("kind") == "language"
                and candidate.get("id") == embedded_id
            ]
            if not candidates:
                raise EmbeddedClosureError(
                    f"language {language_id} embeds {embedded_id} "
                    f"(missing from Semalume cache at {root}); "
                    f"run `semalume data install {embedded_id}`",
                    language=language_id,
                    missing=embedded_id,
                )
            child_record = _pick_highest(candidates)
            child_info = resolve_node(child_record, stack)
            if child_info is not None:
                closure |= set(child_info.get("embedded", []))
        stack.remove(key)
        closure.discard(language_id)
        info["embedded"] = sorted(closure)
        expected_embedded = entry_record.get("embedded")
        if expected_embedded is not None and list(expected_embedded) != info["embedded"]:
            raise ManifestError(
                f"language {language_id} {version}: embedded closure "
                f"{expected_embedded!r} does not match compiled semantics closure "
                f"{info['embedded']!r}"
            )
        resolved_by_id[language_id] = info
        completed_keys.add(key)
        return info

    outer = resolve_node(record, set())
    outer_copy = dict(outer)
    if include_embedded:
        embedded_map = {
            embedded_id: resolved_by_id[embedded_id]
            for embedded_id in outer["embedded"]
            if embedded_id in resolved_by_id
        }
        missing = sorted(set(outer["embedded"]) - set(embedded_map))
        if missing:
            raise EmbeddedClosureError(
                f"language {outer['id']} embeds {missing[0]} "
                f"(missing from Semalume cache at {root})",
                language=outer["id"],
                missing=missing[0],
            )
    else:
        embedded_map = {}
    outer_copy["_embedded_map"] = embedded_map
    return _public_result(
        outer_copy,
        source="cache",
        source_path=root,
        include_embedded=include_embedded,
    )


def _resolve_cache_other(
    root, record, kind, *, supported_majors, loaded_vocabulary_version
):
    _validate_cache_record(record)
    role = "theme" if kind == "theme" else "formatting"
    artifact_id = record["id"]
    version = record["version"]
    rel_paths, abs_paths, expected = _cache_file_map(root, record, kind, artifact_id)
    display = rel_paths[role]
    data = _read_blob(
        abs_paths[role],
        kind=kind,
        artifact_id=artifact_id,
        version=version,
        display=display,
    )
    digest = sha256_digest(data)
    if expected.get(role) is not None:
        _verify_bytes_digest(
            digest, expected[role], subject=f"{kind} {artifact_id} {version} {role} file bytes", path=abs_paths[role]
        )
    _verify_object_path_digest(display, digest, subject=f"{kind} {artifact_id} {version} {role}")
    label = f"{kind} {artifact_id} {version}"
    doc = _parse_json_object(data, subject=f"{label} package", path=abs_paths[role])
    expected_kind = "semalume.theme" if kind == "theme" else "semalume.formatting"
    if doc.get("kind") != expected_kind:
        raise ManifestError(
            f"{label}: kind is {doc.get('kind')!r}, expected {expected_kind!r}"
        )
    _check_schema_version(doc, label=label, supported=supported_majors, required=False)
    if kind == "theme":
        if doc.get("id") is not None and doc["id"] != artifact_id:
            raise ManifestError(
                f"{label}: theme id is {doc['id']!r}, expected {artifact_id!r}"
            )
        if doc.get("version") is not None and doc["version"] != version:
            raise ManifestError(
                f"{label}: theme version is {doc['version']!r}, expected {version!r}"
            )
    computed = verify_canonical_checksum(
        doc,
        expected=record.get("checksum"),
        stored_field="checksum",
        excluded=("checksum",),
        subject=f"{label} package",
        path=abs_paths[role],
        require_stored=False,
    )
    _verify_materialized_copy(
        root,
        record,
        kind,
        artifact_id,
        role,
        digest,
        subject=f"{kind} {artifact_id} {version} materialized {role} file bytes",
    )
    recorded_vocabulary = doc.get("vocabulary_version")
    if (
        loaded_vocabulary_version is not None
        and recorded_vocabulary is not None
        and recorded_vocabulary != loaded_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: {label} records {recorded_vocabulary} "
            f"but the loaded vocabulary is {loaded_vocabulary_version}",
            kind="vocabulary",
            recorded=recorded_vocabulary,
            loaded=loaded_vocabulary_version,
        )
    result = {
        "kind": kind,
        "id": artifact_id,
        "version": version,
        "checksum": computed,
        "paths": {role: abs_paths[role]},
        "file_sha256": {role: digest},
        "source": "cache",
        "source_path": root,
    }
    result[f"{role}_path"] = abs_paths[role]
    if doc.get("schema_version") is not None:
        result["schema_version"] = doc["schema_version"]
    if recorded_vocabulary is not None:
        result["vocabulary_version"] = recorded_vocabulary
    return result


def resolve_from_cache(
    artifact_id,
    version=None,
    *,
    kind="language",
    cache_root=None,
    runtime_version=None,
    vocabulary_version=None,
    supported_schema_major=SUPPORTED_SCHEMA_MAJOR,
    include_embedded=True,
):
    """Resolve an artifact from the shared Semalume cache (read-only).

    ``version`` may be ``None`` (highest installed), an exact 3-part version,
    or a version constraint string. Returns a dict with ``paths``,
    ``file_sha256``, verified ``checksum``/``grammar_checksum``/``source_hash``,
    ``embedded`` closure ids, and (when ``include_embedded``) source for each
    embedded language under ``embedded_artifacts``.
    """
    del runtime_version  # accepted for API symmetry; the cache carries no runtime range
    supported_majors = _majors(supported_schema_major)
    root = default_cache_root(override=cache_root)
    index_path = os.path.join(root, "index.json")
    if not os.path.isfile(index_path):
        raise ArtifactNotFoundError(
            missing_artifact_message(
                artifact_id, version if is_version(version) else None
            ),
            kind=kind,
            artifact_id=artifact_id,
            version=version,
        )
    index, _raw = _load_json_file(index_path, subject="Semalume cache index")
    _validate_cache_index(index, index_path, supported_majors)
    record = _select_record(
        index.get("artifacts", []),
        kind,
        artifact_id,
        version,
        source_label="cache",
    )
    if kind == "language":
        cache_vocabulary = _cache_vocabulary_version(
            root,
            index,
            loaded_vocabulary_version=vocabulary_version,
            supported_majors=supported_majors,
        )
        return _resolve_cache_language(
            root,
            index,
            record,
            supported_majors=supported_majors,
            loaded_vocabulary_version=vocabulary_version,
            cache_vocabulary_version=cache_vocabulary,
            include_embedded=include_embedded,
        )
    return _resolve_cache_other(
        root,
        record,
        kind,
        supported_majors=supported_majors,
        loaded_vocabulary_version=vocabulary_version,
    )


# ---------------------------------------------------------------------------
# Bundle resolution


def _runtime_compat_range(manifest, bundle_version):
    compat = manifest.get("runtime_compat")
    if not isinstance(compat, dict):
        raise ManifestError(
            f"bundle {bundle_version}: runtime_compat must be an object"
        )
    min_text = compat.get("min")
    if not isinstance(min_text, str):
        raise ManifestError(
            f"bundle {bundle_version}: runtime_compat.min must be a 3-part version"
        )
    min_version = parse_version(
        min_text, context=f"bundle {bundle_version} runtime_compat.min"
    )
    max_text = compat.get("max")
    max_version = None
    if max_text is not None:
        if not isinstance(max_text, str):
            raise ManifestError(
                f"bundle {bundle_version}: runtime_compat.max must be a 3-part version"
            )
        max_version = parse_version(
            max_text, context=f"bundle {bundle_version} runtime_compat.max"
        )
    range_text = f">= {min_text}"
    if max_text is not None:
        range_text += f", < {max_text}"
    return min_version, max_version, range_text


def _check_runtime_compat(manifest, bundle_version, runtime_version_value):
    min_version, max_version, range_text = _runtime_compat_range(
        manifest, bundle_version
    )
    runtime_tuple = parse_version(runtime_version_value, context="runtime version")
    if runtime_tuple < min_version or (
        max_version is not None and runtime_tuple >= max_version
    ):
        raise CompatibilityError(
            f"bundle {bundle_version} requires runtime {range_text}; "
            f"this runtime is {runtime_version_value}",
            kind="runtime",
            recorded=range_text,
            loaded=runtime_version_value,
        )


def _validate_bundle_entry(entry, bundle_version, manifest_path, supported_majors):
    if not isinstance(entry, dict):
        raise ManifestError(f"bundle {bundle_version}: entries must be objects")
    for field in ("kind", "id", "version", "checksum"):
        if not entry.get(field):
            raise ManifestError(
                f"bundle {bundle_version}: entry missing required field {field!r}: {entry!r}"
            )
    kind = entry["kind"]
    if kind not in _KINDS:
        raise ManifestError(f"bundle {bundle_version}: entry has unknown kind {kind!r}")
    artifact_id = entry["id"]
    if not isinstance(artifact_id, str):
        raise ManifestError(f"bundle {bundle_version}: entry id must be a string")
    version = entry["version"]
    parse_version(
        version, context=f"bundle {bundle_version} entry {kind} {artifact_id} version"
    )
    require_sha256(
        entry["checksum"],
        field="checksum",
        subject=f"bundle {bundle_version} entry {kind} {artifact_id} {version}",
    )
    if kind == "language":
        for field in ("schema_version", "grammar_checksum", "source_hash", "embedded"):
            if field not in entry:
                raise ManifestError(
                    f"bundle {bundle_version}: language {artifact_id} {version} "
                    f"missing required field {field!r}"
                )
        _check_schema_version(
            entry,
            label=f"language {artifact_id} {version}",
            supported=supported_majors,
            required=True,
        )
        require_sha256(
            entry["grammar_checksum"],
            field="grammar_checksum",
            subject=f"bundle {bundle_version} language {artifact_id} {version}",
        )
        require_sha256(
            entry["source_hash"],
            field="source_hash",
            subject=f"bundle {bundle_version} language {artifact_id} {version}",
        )
        embedded = entry["embedded"]
        if not isinstance(embedded, list) or not all(
            isinstance(item, str) and item for item in embedded
        ):
            raise ManifestError(
                f"bundle {bundle_version}: language {artifact_id} {version} "
                "embedded must be an array of language ids"
            )
        if embedded != sorted(set(embedded)):
            raise ManifestError(
                f"bundle {bundle_version}: language {artifact_id} {version} "
                "embedded must be sorted in code-point order and duplicate-free"
            )
        if artifact_id in embedded:
            raise ManifestError(
                f"bundle {bundle_version}: language {artifact_id} {version} "
                "embedded must exclude the language itself"
            )
    else:
        for field in ("grammar_checksum", "source_hash", "embedded"):
            if field in entry:
                raise ManifestError(
                    f"bundle {bundle_version}: {kind} {artifact_id} {version} "
                    f"must not carry {field!r}"
                )


def _validate_bundle_vocabulary(root, manifest, bundle_version, supported_majors):
    vocabulary = manifest.get("vocabulary")
    if not isinstance(vocabulary, dict):
        raise ManifestError(f"bundle {bundle_version}: vocabulary must be an object")
    relative = vocabulary.get("path")
    if not isinstance(relative, str) or not relative:
        raise ManifestError(
            f"bundle {bundle_version}: vocabulary.path must be a non-empty string"
        )
    expected_sha = vocabulary.get("sha256")
    require_sha256(
        expected_sha,
        field="vocabulary.sha256",
        subject=f"bundle {bundle_version}",
    )
    vocab_path = _safe_join(root, relative)
    if not os.path.isfile(vocab_path):
        raise ManifestError(
            f"bundle {bundle_version}: vocabulary file not found: {vocab_path}"
        )
    try:
        with open(vocab_path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ManifestError(f"cannot read vocabulary file {vocab_path}: {exc}")
    actual = sha256_digest(raw)
    if actual != expected_sha:
        raise ChecksumMismatchError(
            checksum_mismatch_message(
                f"bundle {bundle_version} vocabulary", expected_sha, actual, vocab_path
            ),
            expected=expected_sha,
            actual=actual,
            subject=f"bundle {bundle_version} vocabulary",
            path=vocab_path,
        )
    doc = _parse_json_object(
        raw, subject=f"bundle {bundle_version} vocabulary", path=vocab_path
    )
    _check_schema_version(
        doc,
        label=f"vocabulary ({vocab_path})",
        supported=supported_majors,
        required=False,
    )
    document_version = doc.get("version")
    if not isinstance(document_version, str):
        raise ManifestError(
            f"bundle {bundle_version}: vocabulary document missing version"
        )
    parse_version(document_version, context="bundle vocabulary version")
    if document_version != manifest.get("vocabulary_version"):
        raise CompatibilityError(
            f"vocabulary version mismatch: bundle records "
            f"{manifest.get('vocabulary_version')} but the loaded vocabulary is "
            f"{document_version}",
            kind="vocabulary",
            recorded=manifest.get("vocabulary_version"),
            loaded=document_version,
        )
    return doc


class Bundle:
    """A parsed and validated ``semalume.bundle`` manifest with its root."""

    def __init__(self, root, manifest_path, manifest, *, supported_majors):
        self.root = os.path.abspath(root)
        self.path = os.path.abspath(manifest_path)
        self.manifest = manifest
        self.supported_majors = tuple(supported_majors)
        self._entries = manifest.get("entries", [])
        self._entry_index = {
            (entry["kind"], entry["id"]): entry for entry in self._entries
        }

    @property
    def bundle_version(self):
        return self.manifest.get("bundle_version")

    @property
    def entries(self):
        return self._entries

    def _resolve_language_base(self, entry, loaded_vocabulary_version):
        bundle_version = self.bundle_version
        language_id = entry["id"]
        version = entry["version"]
        files = entry.get("files")
        if not isinstance(files, dict):
            raise ManifestError(
                f"bundle {bundle_version}: language {language_id} {version} "
                "entry missing files object"
            )
        rel_paths = {}
        abs_paths = {}
        for role in _LANGUAGE_ROLES:
            relative = files.get(role)
            if not isinstance(relative, str) or not relative:
                raise ManifestError(
                    f"bundle {bundle_version}: language {language_id} {version} "
                    f"entry missing files.{role}"
                )
            rel_paths[role] = relative
            abs_paths[role] = _safe_join(self.root, relative)
        for role in _LANGUAGE_OPTIONAL_ROLES:
            relative = files.get(role)
            if relative is None:
                continue
            if not isinstance(relative, str) or not relative:
                raise ManifestError(
                    f"bundle {bundle_version}: language {language_id} {version} "
                    f"entry has invalid files.{role}"
                )
            rel_paths[role] = relative
            abs_paths[role] = _safe_join(self.root, relative)
        expected_file_sha = entry.get("file_sha256")
        if expected_file_sha is None:
            expected_file_sha = {}
        elif not isinstance(expected_file_sha, dict):
            raise ManifestError(
                f"bundle {bundle_version}: language {language_id} {version} "
                "file_sha256 must be an object"
            )
        for role, digest in expected_file_sha.items():
            if digest is not None:
                require_sha256(
                    digest,
                    field=f"file_sha256.{role}",
                    subject=f"bundle {bundle_version} language {language_id} {version}",
                )
        blobs = {
            role: _read_blob(
                abs_paths[role],
                kind="language",
                artifact_id=language_id,
                version=version,
                display=rel_paths[role],
            )
            for role in abs_paths
        }
        return _verify_language_payload(
            language_id,
            version,
            blobs=blobs,
            paths=abs_paths,
            rel_paths=rel_paths,
            ref=entry,
            expected_file_sha=expected_file_sha,
            supported_majors=self.supported_majors,
            expected_vocabulary_version=self.manifest.get("vocabulary_version"),
            expected_vocabulary_source=f"bundle {bundle_version}",
            loaded_vocabulary_version=loaded_vocabulary_version,
        )

    def _resolve_language(self, entry, loaded_vocabulary_version, include_embedded):
        bundle_version = self.bundle_version
        by_id = {
            item["id"]: item for item in self._entries if item["kind"] == "language"
        }
        resolved_by_id = {}
        completed_keys = set()
        base_memo = {}

        def base_for(local_entry):
            key = (local_entry["id"], local_entry["version"])
            if key not in base_memo:
                base_memo[key] = self._resolve_language_base(
                    local_entry, loaded_vocabulary_version
                )
            return base_memo[key]

        def resolve_node(local_entry, stack):
            language_id = local_entry["id"]
            version = local_entry["version"]
            key = (language_id, version)
            if key in stack:
                return None
            if key in completed_keys and language_id in resolved_by_id:
                return resolved_by_id[language_id]
            info = base_for(local_entry)
            stack.add(key)
            closure = set()
            for embedded_id in info["_direct_embedded"]:
                if embedded_id == language_id:
                    continue
                closure.add(embedded_id)
                child_entry = by_id.get(embedded_id)
                if child_entry is None:
                    raise EmbeddedClosureError(
                        f"bundle {bundle_version} is not self-contained: "
                        f"language {language_id} embeds {embedded_id} "
                        "(missing from bundle entries)",
                        language=language_id,
                        missing=embedded_id,
                    )
                child_info = resolve_node(child_entry, stack)
                if child_info is not None:
                    closure |= set(child_info.get("embedded", []))
            stack.remove(key)
            closure.discard(language_id)
            info["embedded"] = sorted(closure)
            expected_embedded = local_entry.get("embedded")
            if expected_embedded is not None and list(expected_embedded) != info["embedded"]:
                raise ManifestError(
                    f"language {language_id} {version}: embedded closure "
                    f"{expected_embedded!r} does not match compiled semantics "
                    f"closure {info['embedded']!r}"
                )
            resolved_by_id[language_id] = info
            completed_keys.add(key)
            return info

        outer = resolve_node(entry, set())
        outer_copy = dict(outer)
        if include_embedded:
            embedded_map = {
                embedded_id: resolved_by_id[embedded_id]
                for embedded_id in outer["embedded"]
                if embedded_id in resolved_by_id
            }
            missing = sorted(set(outer["embedded"]) - set(embedded_map))
            if missing:
                raise EmbeddedClosureError(
                    f"bundle {bundle_version} is not self-contained: "
                    f"language {outer['id']} embeds {missing[0]} "
                    "(missing from bundle entries)",
                    language=outer["id"],
                    missing=missing[0],
                )
        else:
            embedded_map = {}
        outer_copy["_embedded_map"] = embedded_map
        return _public_result(
            outer_copy,
            source="bundle",
            source_path=self.path,
            include_embedded=include_embedded,
        )

    def _resolve_other(self, entry, kind, loaded_vocabulary_version):
        bundle_version = self.bundle_version
        role = "theme" if kind == "theme" else "formatting"
        files = entry.get("files")
        if not isinstance(files, dict):
            raise ManifestError(
                f"bundle {bundle_version}: {kind} {entry['id']} {entry['version']} "
                "entry missing files object"
            )
        relative = files.get(role)
        if not isinstance(relative, str) or not relative:
            raise ManifestError(
                f"bundle {bundle_version}: {kind} {entry['id']} {entry['version']} "
                f"entry missing files.{role}"
            )
        abs_path = _safe_join(self.root, relative)
        data = _read_blob(
            abs_path,
            kind=kind,
            artifact_id=entry["id"],
            version=entry["version"],
            display=relative,
        )
        digest = sha256_digest(data)
        file_sha = entry.get("file_sha256")
        if isinstance(file_sha, dict) and file_sha.get(role) is not None:
            _verify_bytes_digest(
                digest,
                file_sha[role],
                subject=f"bundle {bundle_version} {kind} {entry['id']} {entry['version']} {role} file bytes",
                path=abs_path,
            )
        elif file_sha is not None and not isinstance(file_sha, dict):
            raise ManifestError(
                f"bundle {bundle_version}: {kind} {entry['id']} {entry['version']} "
                "file_sha256 must be an object"
            )
        _verify_object_path_digest(
            relative, digest, subject=f"{kind} {entry['id']} {entry['version']} {role}"
        )
        label = f"{kind} {entry['id']} {entry['version']}"
        doc = _parse_json_object(data, subject=f"{label} package", path=abs_path)
        expected_kind = "semalume.theme" if kind == "theme" else "semalume.formatting"
        if doc.get("kind") != expected_kind:
            raise ManifestError(
                f"{label}: kind is {doc.get('kind')!r}, expected {expected_kind!r}"
            )
        _check_schema_version(
            doc, label=label, supported=self.supported_majors, required=False
        )
        if kind == "theme":
            if doc.get("id") is not None and doc["id"] != entry["id"]:
                raise ManifestError(
                    f"{label}: theme id is {doc['id']!r}, expected {entry['id']!r}"
                )
            if doc.get("version") is not None and doc["version"] != entry["version"]:
                raise ManifestError(
                    f"{label}: theme version is {doc['version']!r}, "
                    f"expected {entry['version']!r}"
                )
        computed = verify_canonical_checksum(
            doc,
            expected=entry.get("checksum"),
            stored_field="checksum",
            excluded=("checksum",),
            subject=f"{label} package",
            path=abs_path,
            require_stored=False,
        )
        recorded_vocabulary = doc.get("vocabulary_version")
        if (
            loaded_vocabulary_version is not None
            and recorded_vocabulary is not None
            and recorded_vocabulary != loaded_vocabulary_version
        ):
            raise CompatibilityError(
                f"vocabulary version mismatch: {label} records "
                f"{recorded_vocabulary} but the loaded vocabulary is "
                f"{loaded_vocabulary_version}",
                kind="vocabulary",
                recorded=recorded_vocabulary,
                loaded=loaded_vocabulary_version,
            )
        result = {
            "kind": kind,
            "id": entry["id"],
            "version": entry["version"],
            "checksum": computed,
            "paths": {role: abs_path},
            "file_sha256": {role: digest},
            "source": "bundle",
            "source_path": self.path,
        }
        result[f"{role}_path"] = abs_path
        if doc.get("schema_version") is not None:
            result["schema_version"] = doc["schema_version"]
        if recorded_vocabulary is not None:
            result["vocabulary_version"] = recorded_vocabulary
        return result

    def resolve(
        self,
        artifact_id,
        version=None,
        *,
        kind="language",
        runtime_version=None,
        vocabulary_version=None,
        include_embedded=True,
    ):
        bundle_version = self.bundle_version
        runtime_version_value = (
            default_runtime_version() if runtime_version is None else runtime_version
        )
        _check_runtime_compat(
            self.manifest, bundle_version, runtime_version_value
        )
        if vocabulary_version is not None:
            recorded = self.manifest.get("vocabulary_version")
            if vocabulary_version != recorded:
                raise CompatibilityError(
                    f"vocabulary version mismatch: bundle records {recorded} "
                    f"but the loaded vocabulary is {vocabulary_version}",
                    kind="vocabulary",
                    recorded=recorded,
                    loaded=vocabulary_version,
                )
        entry = self._entry_index.get((kind, artifact_id))
        message_version = version if is_version(version) else None
        if entry is None:
            raise ArtifactNotFoundError(
                missing_artifact_message(artifact_id, message_version),
                kind=kind,
                artifact_id=artifact_id,
                version=version,
            )
        if version is not None:
            if is_version(version):
                if parse_version(entry["version"]) != parse_version(version):
                    raise ArtifactNotFoundError(
                        missing_artifact_message(artifact_id, version),
                        kind=kind,
                        artifact_id=artifact_id,
                        version=version,
                    )
            else:
                constraint = parse_constraint(
                    version,
                    context=f"bundle {bundle_version} lookup for {kind} {artifact_id}",
                )
                if not constraint.matches(parse_version(entry["version"])):
                    raise ArtifactNotFoundError(
                        unsatisfied_constraint_message(
                            kind, artifact_id, version, [entry["version"]]
                        ),
                        kind=kind,
                        artifact_id=artifact_id,
                        version=version,
                    )
        if kind == "language":
            return self._resolve_language(entry, vocabulary_version, include_embedded)
        return self._resolve_other(entry, kind, vocabulary_version)


def load_bundle(
    path,
    *,
    runtime_version=None,
    vocabulary_version=None,
    supported_schema_major=SUPPORTED_SCHEMA_MAJOR,
):
    """Load and validate a ``semalume.bundle`` manifest from a file or bundle directory."""
    supported_majors = _majors(supported_schema_major)
    candidate = os.fspath(path)
    if os.path.isdir(candidate):
        manifest_path = os.path.join(candidate, "semalume.bundle.json")
        if not os.path.isfile(manifest_path):
            raise ManifestError(
                f"bundle manifest not found under {candidate}: "
                "expected semalume.bundle.json"
            )
        root = candidate
    elif os.path.isfile(candidate):
        manifest_path = candidate
        root = os.path.dirname(candidate)
    else:
        raise ManifestError(f"bundle path not found: {candidate}")
    manifest, _raw = _load_json_file(manifest_path, subject="Semalume bundle manifest")
    if manifest.get("kind") != "semalume.bundle":
        raise ManifestError(
            f"bundle {manifest_path}: kind is {manifest.get('kind')!r}, "
            "expected 'semalume.bundle'"
        )
    bundle_version = manifest.get("bundle_version")
    if not isinstance(bundle_version, str):
        raise ManifestError(
            f"bundle {manifest_path}: missing required field 'bundle_version'"
        )
    parse_version(bundle_version, context="bundle_version")
    for field in (
        "schema_version",
        "vocabulary_version",
        "runtime_compat",
        "vocabulary",
        "entries",
        "checksum",
    ):
        if manifest.get(field) is None:
            raise ManifestError(
                f"bundle {bundle_version}: missing required field {field!r}"
            )
    _check_schema_version(
        manifest,
        label=f"bundle {bundle_version}",
        supported=supported_majors,
        required=True,
    )
    parse_version(
        manifest["vocabulary_version"],
        context=f"bundle {bundle_version} vocabulary_version",
    )
    stored_checksum = manifest["checksum"]
    require_sha256(stored_checksum, field="checksum", subject=f"bundle {bundle_version}")
    computed_checksum = manifest_checksum(manifest)
    if stored_checksum != computed_checksum:
        raise ChecksumMismatchError(
            checksum_mismatch_message(
                f"bundle {bundle_version} manifest",
                stored_checksum,
                computed_checksum,
                manifest_path,
            ),
            expected=stored_checksum,
            actual=computed_checksum,
            subject=f"bundle {bundle_version}",
            path=manifest_path,
        )
    _runtime_compat_range(manifest, bundle_version)
    entries = manifest["entries"]
    if not isinstance(entries, list) or not entries:
        raise ManifestError(
            f"bundle {bundle_version}: entries must be a non-empty array"
        )
    previous_key = None
    for entry in entries:
        _validate_bundle_entry(
            entry, bundle_version, manifest_path, supported_majors
        )
        key = (entry["kind"], entry["id"])
        if previous_key is not None and key <= previous_key:
            raise ManifestError(
                f"bundle {bundle_version}: entries must be sorted by (kind, id) "
                f"and unique; found {key} after {previous_key}"
            )
        previous_key = key
    language_entries = {
        entry["id"]: entry for entry in entries if entry["kind"] == "language"
    }
    for language_id in sorted(language_entries):
        entry = language_entries[language_id]
        for embedded_id in entry["embedded"]:
            if embedded_id not in language_entries:
                raise EmbeddedClosureError(
                    f"bundle {bundle_version} is not self-contained: "
                    f"language {language_id} embeds {embedded_id} "
                    "(missing from bundle entries)",
                    language=language_id,
                    missing=embedded_id,
                )
    _validate_bundle_vocabulary(
        root, manifest, bundle_version, supported_majors
    )
    bundle = Bundle(
        root, manifest_path, manifest, supported_majors=supported_majors
    )
    if runtime_version is not None:
        _check_runtime_compat(manifest, bundle_version, runtime_version)
    if vocabulary_version is not None and vocabulary_version != manifest.get(
        "vocabulary_version"
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: bundle records "
            f"{manifest.get('vocabulary_version')} but the loaded vocabulary is "
            f"{vocabulary_version}",
            kind="vocabulary",
            recorded=manifest.get("vocabulary_version"),
            loaded=vocabulary_version,
        )
    return bundle


def resolve_from_bundle(
    bundle_path,
    artifact_id,
    version=None,
    *,
    kind="language",
    runtime_version=None,
    vocabulary_version=None,
    supported_schema_major=SUPPORTED_SCHEMA_MAJOR,
    include_embedded=True,
):
    """Resolve an artifact from a self-contained bundle (read-only)."""
    bundle = load_bundle(
        bundle_path,
        runtime_version=runtime_version,
        vocabulary_version=vocabulary_version,
        supported_schema_major=supported_schema_major,
    )
    return bundle.resolve(
        artifact_id,
        version,
        kind=kind,
        runtime_version=(
            default_runtime_version() if runtime_version is None else runtime_version
        ),
        vocabulary_version=vocabulary_version,
        include_embedded=include_embedded,
    )


# ---------------------------------------------------------------------------
# Collections and lockfiles


def _expand_alias(aliases, identifier):
    seen = set()
    current = identifier
    while current in aliases:
        if current in seen:
            raise ManifestError(f"collection alias cycle for {identifier!r}")
        seen.add(current)
        current = aliases[current]
    return current


def load_collection(source, *, supported_schema_major=SUPPORTED_SCHEMA_MAJOR):
    """Load and validate a ``semalume.collection`` document (dict or path)."""
    supported_majors = _majors(supported_schema_major)
    if isinstance(source, dict):
        doc = copy.deepcopy(source)
    else:
        doc, _raw = _load_json_file(
            os.fspath(source), subject="Semalume collection"
        )
    if doc.get("kind") != "semalume.collection":
        raise ManifestError(
            f"collection: kind is {doc.get('kind')!r}, expected 'semalume.collection'"
        )
    collection_id = doc.get("id")
    if not isinstance(collection_id, str) or not collection_id:
        raise ManifestError("collection: missing required field 'id'")
    collection_version = doc.get("version")
    parse_version(collection_version, context="collection version")
    _check_schema_version(
        doc,
        label=f"collection {collection_id} {collection_version}",
        supported=supported_majors,
        required=True,
    )
    aliases = doc.get("aliases")
    if aliases is None:
        aliases = {}
    if not isinstance(aliases, dict):
        raise ManifestError(
            f"collection {collection_id} {collection_version}: aliases must be an object"
        )
    for key, value in aliases.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ManifestError(
                f"collection {collection_id} {collection_version}: aliases must map ids to ids"
            )
    normalized = dict(doc)
    for field in ("languages", "themes", "formatting"):
        requirements = doc.get(field)
        if requirements is None:
            requirements = []
        if not isinstance(requirements, list):
            raise ManifestError(
                f"collection {collection_id} {collection_version}: {field} must be an array"
            )
        for requirement in requirements:
            if not isinstance(requirement, dict):
                raise ManifestError(
                    f"collection {collection_id} {collection_version}: "
                    f"{field} requirements must be objects"
                )
            requirement_id = requirement.get("id")
            constraint_text = requirement.get("version")
            if not isinstance(requirement_id, str) or not requirement_id:
                raise ManifestError(
                    f"collection {collection_id} {collection_version}: "
                    f"{field} requirement missing id"
                )
            if not isinstance(constraint_text, str):
                raise ConstraintError(
                    f"collection {collection_id} {collection_version}: "
                    f"requirement {field} {requirement_id} has malformed version "
                    f"constraint {constraint_text!r}: constraint must be a string"
                )
            parse_constraint(
                constraint_text,
                context=(
                    f"collection {collection_id} {collection_version}: "
                    f"requirement {field} {requirement_id}"
                ),
            )
        normalized[field] = requirements
    if not any(normalized[field] for field in ("languages", "themes", "formatting")):
        raise ManifestError(
            f"collection {collection_id} {collection_version}: at least one of "
            "languages, themes, formatting must be non-empty"
        )
    normalized["aliases"] = dict(aliases)
    include_embedded = doc.get("include_embedded", True)
    if not isinstance(include_embedded, bool):
        raise ManifestError(
            f"collection {collection_id} {collection_version}: include_embedded "
            "must be a boolean"
        )
    normalized["include_embedded"] = include_embedded
    return normalized


def _normalize_available(available):
    if isinstance(available, Bundle):
        return [dict(entry) for entry in available.entries]
    if isinstance(available, dict):
        if all(key in available for key in ("kind", "id", "version")):
            return [dict(available)]
        kind = available.get("kind")
        if kind in ("semalume.bundle", "semalume.lock") or (
            "entries" in available
            and isinstance(available.get("entries"), list)
            and not any(key in available for key in _KINDS)
        ):
            return [dict(entry) for entry in available["entries"]]
        if kind in ("semalume.cache-index", "semalume.registry"):
            artifacts = available.get("artifacts")
            if isinstance(artifacts, list):
                return [dict(entry) for entry in artifacts]
        if any(key in available for key in _KINDS):
            records = []
            for artifact_kind in _KINDS:
                if artifact_kind not in available:
                    continue
                by_id = available[artifact_kind]
                if not isinstance(by_id, dict):
                    raise ManifestError(
                        f"available {artifact_kind} entries must map id to versions"
                    )
                for artifact_id, versions in by_id.items():
                    if isinstance(versions, (str, dict)):
                        versions = [versions]
                    if not isinstance(versions, (list, tuple)):
                        raise ManifestError(
                            f"available versions for {artifact_kind} {artifact_id} "
                            "must be a list"
                        )
                    for item in versions:
                        if isinstance(item, str):
                            records.append(
                                {
                                    "kind": artifact_kind,
                                    "id": artifact_id,
                                    "version": item,
                                }
                            )
                        elif isinstance(item, dict):
                            record = dict(item)
                            record.setdefault("kind", artifact_kind)
                            record.setdefault("id", artifact_id)
                            records.append(record)
                        else:
                            raise ManifestError(
                                f"invalid available version entry for "
                                f"{artifact_kind} {artifact_id}: {item!r}"
                            )
            return records
        # Fall back to id -> versions mapping for languages.
        records = []
        for artifact_id, versions in available.items():
            if isinstance(versions, (str, dict)):
                versions = [versions]
            if not isinstance(versions, (list, tuple)):
                raise ManifestError(
                    "unsupported available artifacts structure: "
                    f"expected refs or kind->id->versions mapping, got {available!r}"
                )
            for item in versions:
                if isinstance(item, str):
                    records.append(
                        {"kind": "language", "id": artifact_id, "version": item}
                    )
                elif isinstance(item, dict):
                    record = dict(item)
                    record.setdefault("kind", "language")
                    record.setdefault("id", artifact_id)
                    records.append(record)
                else:
                    raise ManifestError(
                        f"invalid available version entry for {artifact_id}: {item!r}"
                    )
        return records
    if isinstance(available, (list, tuple)):
        records = []
        for item in available:
            if not isinstance(item, dict):
                raise ManifestError(
                    f"available artifact entries must be objects, got {item!r}"
                )
            record = dict(item)
            for field in ("kind", "id", "version"):
                if record.get(field) is None:
                    raise ManifestError(
                        f"available artifact entry missing {field!r}: {item!r}"
                    )
            records.append(record)
        return records
    raise ManifestError(f"unsupported available artifacts structure: {available!r}")


def _json_repr(value):
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


def resolve_collection(
    collection,
    available,
    *,
    include_embedded=None,
    supported_schema_major=SUPPORTED_SCHEMA_MAJOR,
):
    """Resolve a collection's requirements against available artifact versions.

    Returns pinned entry dicts sorted by (kind, id): exact version, checksum,
    and for languages schema_version, grammar_checksum, source_hash, embedded.
    """
    if not isinstance(collection, dict):
        collection = load_collection(
            collection, supported_schema_major=supported_schema_major
        )
    else:
        collection = load_collection(
            collection, supported_schema_major=supported_schema_major
        )
    collection_id = collection["id"]
    collection_version = collection["version"]
    records = _normalize_available(available)
    by_key = {}
    for record in records:
        kind = record.get("kind")
        artifact_id = record.get("id")
        version = record.get("version")
        if not isinstance(kind, str) or not isinstance(artifact_id, str):
            raise ManifestError(f"available artifact entry has invalid kind/id: {record!r}")
        parse_version(
            version, context=f"available version for {kind} {artifact_id}"
        )
        by_key.setdefault((kind, artifact_id), []).append(record)
    aliases = collection.get("aliases") or {}
    grouped = {}
    for kind, field in (
        ("language", "languages"),
        ("theme", "themes"),
        ("formatting", "formatting"),
    ):
        for requirement in collection.get(field) or []:
            requirement_id = _expand_alias(aliases, requirement["id"])
            constraint = parse_constraint(
                requirement["version"],
                context=(
                    f"collection {collection_id} {collection_version}: "
                    f"requirement {kind} {requirement_id}"
                ),
            )
            grouped.setdefault((kind, requirement_id), []).append(constraint)
    selected = {}
    for (kind, artifact_id), constraints in grouped.items():
        combined = combine_constraints(constraints)
        candidates = by_key.get((kind, artifact_id), [])
        if not candidates:
            raise ArtifactNotFoundError(
                unsatisfied_constraint_message(
                    kind, artifact_id, combined.text, []
                ),
                kind=kind,
                artifact_id=artifact_id,
                version=combined.text,
            )
        matching = [
            record
            for record in candidates
            if combined.matches(parse_version(record["version"]))
        ]
        if not matching:
            available_versions = sorted(
                {record["version"] for record in candidates}, key=parse_version
            )
            raise ArtifactNotFoundError(
                unsatisfied_constraint_message(
                    kind, artifact_id, combined.text, available_versions
                ),
                kind=kind,
                artifact_id=artifact_id,
                version=combined.text,
            )
        selected[(kind, artifact_id)] = _pick_highest(matching)
    resolved_include = collection.get("include_embedded", True)
    if include_embedded is not None:
        resolved_include = bool(include_embedded)
    if resolved_include:
        pending = [key for key in selected if key[0] == "language"]
        while pending:
            key = pending.pop(0)
            _, language_id = key
            if key not in selected:
                continue
            record = selected[key]
            embedded = record.get("embedded") or []
            if not isinstance(embedded, list):
                raise ManifestError(
                    f"available language {language_id} embedded must be an array"
                )
            for embedded_id in embedded:
                if not isinstance(embedded_id, str):
                    raise ManifestError(
                        f"available language {language_id} embedded entry must be a language id"
                    )
                if embedded_id == language_id:
                    continue
                embedded_key = ("language", embedded_id)
                if embedded_key in selected:
                    continue
                candidates = by_key.get(embedded_key, [])
                if not candidates:
                    raise EmbeddedClosureError(
                        f"language {language_id} embeds {embedded_id} "
                        "(missing from available artifacts); "
                        f"run `semalume data install {embedded_id}`",
                        language=language_id,
                        missing=embedded_id,
                    )
                selected[embedded_key] = _pick_highest(candidates)
                pending.append(embedded_key)

    def closure_for(language_id, stack):
        record = selected.get(("language", language_id))
        direct = [] if record is None else (record.get("embedded") or [])
        result = set()
        for embedded_id in direct:
            if not isinstance(embedded_id, str) or embedded_id == language_id:
                continue
            result.add(embedded_id)
            if embedded_id not in stack:
                result |= closure_for(embedded_id, stack | {language_id})
        result.discard(language_id)
        return result

    pinned_entries = []
    for kind, artifact_id in sorted(selected):
        record = selected[(kind, artifact_id)]
        pinned = {
            "kind": kind,
            "id": artifact_id,
            "version": record["version"],
        }
        if record.get("schema_version") is not None:
            pinned["schema_version"] = record["schema_version"]
        if kind == "language":
            for field in ("checksum", "grammar_checksum", "source_hash"):
                if record.get(field) is not None:
                    pinned[field] = record[field]
            pinned["embedded"] = sorted(closure_for(artifact_id, set()))
        else:
            if record.get("checksum") is not None:
                pinned["checksum"] = record["checksum"]
        pinned_entries.append(pinned)
    return pinned_entries


def load_lockfile(source, *, supported_schema_major=SUPPORTED_SCHEMA_MAJOR):
    """Load and validate a ``semalume.lock`` document (dict or path)."""
    supported_majors = _majors(supported_schema_major)
    if isinstance(source, dict):
        doc = copy.deepcopy(source)
        path = None
    else:
        path = os.path.abspath(os.fspath(source))
        doc, _raw = _load_json_file(path, subject="Semalume lockfile")
    if doc.get("kind") != "semalume.lock":
        raise ManifestError(
            f"lockfile {path or ''}: kind is {doc.get('kind')!r}, expected 'semalume.lock'"
        )
    _check_schema_version(
        doc,
        label=f"lockfile ({path or 'semalume.lock'})",
        supported=supported_majors,
        required=True,
    )
    collection = doc.get("collection")
    if not isinstance(collection, dict):
        raise ManifestError("lockfile: collection must be an object")
    if not isinstance(collection.get("id"), str) or not collection["id"]:
        raise ManifestError("lockfile: collection.id must be a non-empty string")
    parse_version(collection.get("version"), context="lockfile collection version")
    if doc.get("bundle_version") is not None:
        parse_version(doc["bundle_version"], context="lockfile bundle_version")
    if doc.get("vocabulary_version") is not None:
        parse_version(doc["vocabulary_version"], context="lockfile vocabulary_version")
    entries = doc.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ManifestError("lockfile: entries must be a non-empty array")
    previous_key = None
    for entry in entries:
        if not isinstance(entry, dict):
            raise ManifestError("lockfile: entries must be objects")
        for field in ("kind", "id", "version", "checksum"):
            if not entry.get(field):
                raise ManifestError(
                    f"lockfile: entry missing required field {field!r}: {entry!r}"
                )
        kind = entry["kind"]
        if kind not in _KINDS:
            raise ManifestError(f"lockfile: entry has unknown kind {kind!r}")
        artifact_id = entry["id"]
        version = entry["version"]
        parse_version(version, context=f"lockfile entry {kind} {artifact_id} version")
        require_sha256(
            entry["checksum"],
            field="checksum",
            subject=f"lockfile entry {kind} {artifact_id} {version}",
        )
        if kind == "language":
            for field in ("grammar_checksum", "source_hash", "embedded"):
                if field not in entry:
                    raise ManifestError(
                        f"lockfile: language {artifact_id} {version} missing "
                        f"required field {field!r}"
                    )
            require_sha256(
                entry["grammar_checksum"],
                field="grammar_checksum",
                subject=f"lockfile entry language {artifact_id} {version}",
            )
            require_sha256(
                entry["source_hash"],
                field="source_hash",
                subject=f"lockfile entry language {artifact_id} {version}",
            )
            embedded = entry["embedded"]
            if not isinstance(embedded, list) or not all(
                isinstance(item, str) and item for item in embedded
            ):
                raise ManifestError(
                    f"lockfile: language {artifact_id} {version} embedded must "
                    "be an array of language ids"
                )
            if embedded != sorted(set(embedded)):
                raise ManifestError(
                    f"lockfile: language {artifact_id} {version} embedded must be "
                    "sorted and duplicate-free"
                )
            if artifact_id in embedded:
                raise ManifestError(
                    f"lockfile: language {artifact_id} {version} embedded must "
                    "exclude the language itself"
                )
            if entry.get("schema_version") is not None:
                _check_schema_version(
                    entry,
                    label=f"language {artifact_id} {version}",
                    supported=supported_majors,
                    required=False,
                )
        else:
            for field in ("grammar_checksum", "source_hash", "embedded"):
                if field in entry:
                    raise ManifestError(
                        f"lockfile: {kind} {artifact_id} {version} must not carry {field!r}"
                    )
        key = (kind, artifact_id)
        if previous_key is not None and key <= previous_key:
            raise ManifestError(
                "lockfile: entries must be sorted by (kind, id) and unique; "
                f"found {key} after {previous_key}"
            )
        previous_key = key
    language_entries = {
        entry["id"]: entry for entry in entries if entry["kind"] == "language"
    }
    for language_id in sorted(language_entries):
        for embedded_id in language_entries[language_id]["embedded"]:
            if embedded_id not in language_entries:
                raise EmbeddedClosureError(
                    f"language {language_id} embeds {embedded_id} "
                    "(missing from lockfile)",
                    language=language_id,
                    missing=embedded_id,
                )
    return doc


def _find_lock_entry(lock, artifact_id, kind):
    for entry in lock.get("entries", []):
        if entry.get("kind") == kind and entry.get("id") == artifact_id:
            return entry
    return None


def _compare_lock_entries(lock_entries, resolved_entries):
    locked_map = {
        (entry["kind"], entry["id"]): entry for entry in lock_entries
    }
    resolved_map = {
        (entry["kind"], entry["id"]): entry for entry in resolved_entries
    }
    records = []
    for kind, artifact_id in sorted(set(locked_map) | set(resolved_map)):
        locked = locked_map.get((kind, artifact_id))
        resolved = resolved_map.get((kind, artifact_id))
        if locked is None:
            records.append(
                (
                    kind,
                    artifact_id,
                    "",
                    f"lock mismatch for {kind} {artifact_id}: missing locked entry "
                    f"(resolved {resolved.get('version')})",
                )
            )
            continue
        if resolved is None:
            records.append(
                (
                    kind,
                    artifact_id,
                    "",
                    f"lock mismatch for {kind} {artifact_id}: unlocked extra entry "
                    f"(locked {locked.get('version')})",
                )
            )
            continue
        if locked.get("version") != resolved.get("version"):
            records.append(
                (
                    kind,
                    artifact_id,
                    "version",
                    f"lock mismatch for {kind} {artifact_id}: locked "
                    f"{locked.get('version')} ({locked.get('checksum')}), resolved "
                    f"{resolved.get('version')} ({resolved.get('checksum')})",
                )
            )
            continue
        for field in (
            "checksum",
            "embedded",
            "grammar_checksum",
            "schema_version",
            "source_hash",
        ):
            if field == "schema_version" and field not in locked:
                continue
            if field == "embedded" and kind != "language" and field not in locked:
                continue
            locked_value = locked.get(field)
            resolved_value = resolved.get(field)
            if field == "embedded":
                locked_normalized = (
                    sorted(locked_value)
                    if isinstance(locked_value, list)
                    else locked_value
                )
                resolved_normalized = (
                    sorted(resolved_value)
                    if isinstance(resolved_value, list)
                    else resolved_value
                )
                if locked_normalized != resolved_normalized:
                    records.append(
                        (
                            kind,
                            artifact_id,
                            field,
                            f"lock mismatch for {kind} {artifact_id}: {field} "
                            f"locked {_json_repr(locked_value)}, resolved "
                            f"{_json_repr(resolved_value)}",
                        )
                    )
                continue
            if locked_value != resolved_value:
                records.append(
                    (
                        kind,
                        artifact_id,
                        field,
                        f"lock mismatch for {kind} {artifact_id}: {field} locked "
                        f"{_json_repr(locked_value)}, resolved "
                        f"{_json_repr(resolved_value)}",
                    )
                )
    records.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in records]


def lockfile_mismatches(
    lock, collection, available, *, supported_schema_major=SUPPORTED_SCHEMA_MAJOR
):
    """Return deterministic mismatch diagnostics comparing a lockfile to a resolution."""
    lock_doc = (
        lock
        if isinstance(lock, dict) and lock.get("kind") == "semalume.lock"
        else load_lockfile(lock, supported_schema_major=supported_schema_major)
    )
    resolved = resolve_collection(
        collection, available, supported_schema_major=supported_schema_major
    )
    return _compare_lock_entries(lock_doc["entries"], resolved)


def verify_lockfile(
    lock, collection, available, *, supported_schema_major=SUPPORTED_SCHEMA_MAJOR
):
    """Re-resolve collection and verify it reproduces the lockfile exactly."""
    lock_doc = (
        lock
        if isinstance(lock, dict) and lock.get("kind") == "semalume.lock"
        else load_lockfile(lock, supported_schema_major=supported_schema_major)
    )
    mismatches = lockfile_mismatches(
        lock_doc,
        collection,
        available,
        supported_schema_major=supported_schema_major,
    )
    if mismatches:
        raise LockMismatchError("\n".join(mismatches), mismatches=mismatches)
    return True


def _verify_resolved_against_lock_entry(kind, artifact_id, locked, resolved):
    resolved_for_compare = dict(resolved)
    # compare only the pinned fields; paths/file_sha are not in lockfiles
    mismatches = _compare_lock_entries([locked], [resolved_for_compare])
    if mismatches:
        raise LockMismatchError("\n".join(mismatches), mismatches=mismatches)


def resolve_from_lockfile(
    source,
    artifact_id,
    *,
    kind="language",
    cache_root=None,
    bundle_path=None,
    runtime_version=None,
    vocabulary_version=None,
    supported_schema_major=SUPPORTED_SCHEMA_MAJOR,
    include_embedded=True,
):
    """Resolve a pinned artifact from a lockfile against the cache or a bundle.

    The lockfile fixes the exact version and checksums; the bytes and paths are
    resolved from the shared cache (default) or from ``bundle_path``. A missing
    locked artifact fails with an actionable diagnostic and never downloads.
    """
    lock_path = None
    if isinstance(source, dict) and source.get("kind") == "semalume.lock":
        lock = load_lockfile(source, supported_schema_major=supported_schema_major)
    else:
        lock_path = os.path.abspath(os.fspath(source))
        lock = load_lockfile(lock_path, supported_schema_major=supported_schema_major)
    locked_entry = _find_lock_entry(lock, artifact_id, kind)
    if locked_entry is None:
        raise ArtifactNotFoundError(
            missing_artifact_message(artifact_id) + " (not present in lockfile)",
            kind=kind,
            artifact_id=artifact_id,
        )
    locked_version = locked_entry["version"]
    lock_vocabulary_version = lock.get("vocabulary_version")
    if (
        vocabulary_version is not None
        and lock_vocabulary_version is not None
        and vocabulary_version != lock_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: lockfile records "
            f"{lock_vocabulary_version} but the loaded vocabulary is "
            f"{vocabulary_version}",
            kind="vocabulary",
            recorded=lock_vocabulary_version,
            loaded=vocabulary_version,
        )
    use_bundle = bundle_path is not None
    if use_bundle:
        resolved = resolve_from_bundle(
            bundle_path,
            artifact_id,
            locked_version,
            kind=kind,
            runtime_version=runtime_version,
            vocabulary_version=vocabulary_version,
            supported_schema_major=supported_schema_major,
            include_embedded=False,
        )
    else:
        resolved = resolve_from_cache(
            artifact_id,
            locked_version,
            kind=kind,
            cache_root=cache_root,
            runtime_version=runtime_version,
            vocabulary_version=vocabulary_version,
            supported_schema_major=supported_schema_major,
            include_embedded=False,
        )
    if (
        lock_vocabulary_version is not None
        and resolved.get("vocabulary_version") is not None
        and resolved["vocabulary_version"] != lock_vocabulary_version
    ):
        raise CompatibilityError(
            f"vocabulary version mismatch: lockfile records "
            f"{lock_vocabulary_version} but {kind} {artifact_id} {locked_version} "
            f"records {resolved['vocabulary_version']}",
            kind="vocabulary",
            recorded=lock_vocabulary_version,
            loaded=resolved["vocabulary_version"],
        )
    _verify_resolved_against_lock_entry(kind, artifact_id, locked_entry, resolved)
    final = dict(resolved)
    final["source"] = "lockfile"
    final["source_path"] = lock_path
    if kind == "language" and include_embedded:
        embedded_map = {}
        for embedded_id in locked_entry["embedded"]:
            child_locked = _find_lock_entry(lock, embedded_id, "language")
            if child_locked is None:
                raise EmbeddedClosureError(
                    f"language {artifact_id} embeds {embedded_id} "
                    "(missing from lockfile)",
                    language=artifact_id,
                    missing=embedded_id,
                )
            if use_bundle:
                child = resolve_from_bundle(
                    bundle_path,
                    embedded_id,
                    child_locked["version"],
                    kind="language",
                    runtime_version=runtime_version,
                    vocabulary_version=vocabulary_version,
                    supported_schema_major=supported_schema_major,
                    include_embedded=False,
                )
            else:
                child = resolve_from_cache(
                    embedded_id,
                    child_locked["version"],
                    kind="language",
                    cache_root=cache_root,
                    runtime_version=runtime_version,
                    vocabulary_version=vocabulary_version,
                    supported_schema_major=supported_schema_major,
                    include_embedded=False,
                )
            _verify_resolved_against_lock_entry(
                "language", embedded_id, child_locked, child
            )
            embedded_map[embedded_id] = child
        final["embedded_artifacts"] = {
            key: embedded_map[key] for key in sorted(embedded_map)
        }
    elif kind == "language":
        final.pop("embedded_artifacts", None)
    return final


# ---------------------------------------------------------------------------
# Optional native runtime convenience


def load_runtime(resolved):
    """Build ``semalume_py.Runtime`` from a resolved language dict.

    Requires the native extension (``import semalume_py``); the resolver helpers
    themselves do not.
    """
    import semalume_py

    paths = resolved.get("paths") or {}
    if "grammar" not in paths or "semantics" not in paths:
        raise ManifestError(
            "resolved entry does not contain language grammar/semantics paths"
        )
    with open(paths["grammar"], "r", encoding="utf-8") as handle:
        grammar_json = handle.read()
    with open(paths["semantics"], "r", encoding="utf-8") as handle:
        semantics_json = handle.read()
    compiled_json = None
    if paths.get("compiled"):
        with open(paths["compiled"], "r", encoding="utf-8") as handle:
            compiled_json = handle.read()
    embedded_entries = []
    for embedded_id, child in sorted(
        (resolved.get("embedded_artifacts") or {}).items()
    ):
        child_paths = child.get("paths") or {}
        if "grammar" not in child_paths or "semantics" not in child_paths:
            continue
        with open(child_paths["grammar"], "r", encoding="utf-8") as handle:
            child_grammar = handle.read()
        with open(child_paths["semantics"], "r", encoding="utf-8") as handle:
            child_semantics = handle.read()
        entry = {
            "language": child.get("id", embedded_id),
            "grammar_json": child_grammar,
            "classification_json": child_semantics,
        }
        if child_paths.get("compiled"):
            with open(child_paths["compiled"], "r", encoding="utf-8") as handle:
                entry["compiled_plan_json"] = handle.read()
        embedded_entries.append(entry)
    embedded_json = json.dumps(embedded_entries) if embedded_entries else None
    return semalume_py.Runtime(
        grammar_json,
        semantics_json,
        resolved.get("id"),
        embedded_json,
        compiled_json,
    )


build_runtime = load_runtime

__all__ = [
    "Bundle",
    "SUPPORTED_SCHEMA_MAJOR",
    "build_runtime",
    "cache_root",
    "default_cache_root",
    "default_runtime_version",
    "load_bundle",
    "load_cache_index",
    "load_collection",
    "load_lockfile",
    "load_runtime",
    "lockfile_mismatches",
    "resolve_cache_root",
    "resolve_collection",
    "resolve_from_bundle",
    "resolve_from_cache",
    "resolve_from_lockfile",
    "runtime_version",
    "verify_lockfile",
]
