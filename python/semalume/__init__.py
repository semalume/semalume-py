"""Pure-Python Semalume resolver helpers.

Resolve compiled Semalume artifacts from the shared ``~/.cache/semalume`` cache,
from self-contained bundle manifests, and from collection lockfiles, without
network access or side effects.
"""

from __future__ import annotations

from .canonical import (
    canonical_bytes,
    canonical_json,
    compute_checksum,
    digests_equal,
    file_sha256_digest,
    is_sha256,
    manifest_checksum,
    normalize_digest,
    parg_artifact_checksum,
    require_sha256,
    sha256_digest,
    sha256_hex,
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
from .resolver import (
    SUPPORTED_SCHEMA_MAJOR,
    Bundle,
    build_runtime,
    cache_root,
    default_cache_root,
    default_runtime_version,
    load_bundle,
    load_cache_index,
    load_collection,
    load_lockfile,
    load_runtime,
    lockfile_mismatches,
    resolve_cache_root,
    resolve_collection,
    resolve_from_bundle,
    resolve_from_cache,
    resolve_from_lockfile,
    runtime_version,
    verify_lockfile,
)
from .semver import (
    Constraint,
    best_matching_version,
    combine_constraints,
    format_version,
    is_version,
    max_version,
    parse_constraint,
    parse_version,
    satisfies,
)

__version__ = "0.1.15"

# Friendly aliases
resolve_language_from_cache = resolve_from_cache
resolve_language_from_bundle = resolve_from_bundle
resolve_language_from_lockfile = resolve_from_lockfile
read_collection = load_collection
read_lockfile = load_lockfile

__all__ = [
    "ArtifactNotFoundError",
    "Bundle",
    "ChecksumMismatchError",
    "CompatibilityError",
    "Constraint",
    "ConstraintError",
    "EmbeddedClosureError",
    "LockMismatchError",
    "ManifestError",
    "SUPPORTED_SCHEMA_MAJOR",
    "SemalumeError",
    "__version__",
    "best_matching_version",
    "build_runtime",
    "cache_root",
    "canonical_bytes",
    "canonical_json",
    "checksum_mismatch_message",
    "combine_constraints",
    "compute_checksum",
    "default_cache_root",
    "default_runtime_version",
    "digests_equal",
    "file_sha256_digest",
    "format_version",
    "is_sha256",
    "is_version",
    "load_bundle",
    "load_cache_index",
    "load_collection",
    "load_lockfile",
    "load_runtime",
    "lockfile_mismatches",
    "manifest_checksum",
    "max_version",
    "missing_artifact_message",
    "normalize_digest",
    "parg_artifact_checksum",
    "parse_constraint",
    "parse_version",
    "read_collection",
    "read_lockfile",
    "require_sha256",
    "resolve_cache_root",
    "resolve_collection",
    "resolve_from_bundle",
    "resolve_from_cache",
    "resolve_from_lockfile",
    "resolve_language_from_bundle",
    "resolve_language_from_cache",
    "resolve_language_from_lockfile",
    "runtime_version",
    "satisfies",
    "sha256_digest",
    "sha256_hex",
    "unsatisfied_constraint_message",
    "verify_canonical_checksum",
    "verify_lockfile",
]
