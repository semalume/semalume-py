"""Canonical JSON and checksum helpers (SML 9 Clause 10).

Canonical JSON is defined as: objects serialized with keys sorted in ascending
code-point order at every nesting level, arrays retaining their order, UTF-8
strings escaped minimally (valid Unicode scalar values only; lone surrogates
rejected), integers only within the IEEE-754 safe range (+/- (2**53 - 1);
floating-point numbers and out-of-range integers rejected), and no
insignificant whitespace. Shared golden vectors live in
``grammars/conformance/canonical-json.json``.

Checksums are ``sha256:<64 lowercase hex>`` over the canonical serialization of
an envelope after removing the excluded top-level fields. The default excluded
field is ``checksum``; a PARG artifact additionally excludes ``byte_checksum``.
"""

from __future__ import annotations

import hashlib
import re

from .errors import ChecksumMismatchError, ManifestError, checksum_mismatch_message

MAX_SAFE_INTEGER = (1 << 53) - 1
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def is_sha256(value):
    """Return True when value is a well-formed ``sha256:<hex>`` digest."""
    return isinstance(value, str) and _SHA256_RE.match(value) is not None


def require_sha256(value, *, field, subject):
    if not is_sha256(value):
        raise ManifestError(
            f"{subject}: {field} must be a sha256:<64 lowercase hex> digest "
            f"(got {value!r})"
        )
    return value


def normalize_digest(value):
    """Normalize a bare 64-hex digest to the ``sha256:`` prefixed form."""
    if not isinstance(value, str):
        return value
    if value.startswith("sha256:"):
        return value
    if _HEX64_RE.match(value):
        return "sha256:" + value.lower()
    return value


def digests_equal(left, right):
    if left is None or right is None:
        return left == right
    return normalize_digest(left) == normalize_digest(right)


def _write_string(text, out):
    out.append('"')
    for character in text:
        if character == '"':
            out.append('\\"')
        elif character == "\\":
            out.append("\\\\")
        elif character == "\b":
            out.append("\\b")
        elif character == "\f":
            out.append("\\f")
        elif character == "\n":
            out.append("\\n")
        elif character == "\r":
            out.append("\\r")
        elif character == "\t":
            out.append("\\t")
        elif ord(character) < 0x20:
            out.append("\\u%04x" % ord(character))
        elif 0xD800 <= ord(character) <= 0xDFFF:
            raise ManifestError(
                "canonical JSON strings must be valid Unicode scalar values "
                f"(lone surrogate U+{ord(character):04X})"
            )
        else:
            out.append(character)
    out.append('"')


def _write_value(value, out, path):
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        if value > MAX_SAFE_INTEGER or value < -MAX_SAFE_INTEGER:
            raise ManifestError(
                "canonical JSON integers must be within the safe range "
                f"(+/-{MAX_SAFE_INTEGER}) (at {path}: {value!r})"
            )
        out.append(str(value))
    elif isinstance(value, float):
        raise ManifestError(
            f"canonical JSON forbids non-integer numbers (at {path}: {value!r})"
        )
    elif isinstance(value, str):
        _write_string(value, out)
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _write_value(item, out, f"{path}[{index}]")
        out.append("]")
    elif isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise ManifestError(
                    f"canonical JSON objects require string keys (at {path}: {key!r})"
                )
        out.append("{")
        for index, key in enumerate(sorted(value)):
            if index:
                out.append(",")
            _write_string(key, out)
            out.append(":")
            _write_value(value[key], out, f"{path}.{key}")
        out.append("}")
    else:
        raise ManifestError(
            f"value at {path} is not JSON-serializable: {type(value).__name__}"
        )


def canonical_json(value, *, path="$"):
    """Serialize value to canonical JSON (SML 9 Clause 10)."""
    out = []
    _write_value(value, out, path)
    return "".join(out)


def canonical_bytes(value, *, path="$"):
    return canonical_json(value, path=path).encode("utf-8")


def sha256_hex(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def sha256_digest(data):
    """Return ``sha256:<hex>`` for exact bytes."""
    return "sha256:" + sha256_hex(data)


def file_sha256_digest(path):
    with open(path, "rb") as handle:
        return sha256_digest(handle.read())


def compute_checksum(document, excluded=("checksum",)):
    """Compute the canonical checksum of a JSON object with excluded top-level fields."""
    if not isinstance(document, dict):
        raise ManifestError("checksum document must be a JSON object")
    excluded_set = set(excluded)
    payload = {key: value for key, value in document.items() if key not in excluded_set}
    return sha256_digest(canonical_bytes(payload))


def manifest_checksum(document, excluded=("checksum",)):
    """Alias for compute_checksum (manifest checksum rule)."""
    return compute_checksum(document, excluded=excluded)


def parg_artifact_checksum(document):
    """PARG artifact canonical checksum (excludes checksum and byte_checksum)."""
    return compute_checksum(document, excluded=("checksum", "byte_checksum"))


def verify_canonical_checksum(
    document,
    *,
    expected=None,
    stored_field="checksum",
    excluded=("checksum",),
    subject="document",
    path=None,
    require_stored=True,
):
    """Verify the stored canonical checksum (and an optional expected digest).

    Returns the computed checksum string.
    """
    if not isinstance(document, dict):
        raise ManifestError(f"{subject}: expected a JSON object")
    stored = document.get(stored_field)
    if stored is None:
        if require_stored:
            raise ManifestError(f"{subject}: missing {stored_field} field")
    else:
        require_sha256(stored, field=stored_field, subject=subject)
    computed = compute_checksum(document, excluded=excluded)
    if stored is not None and stored != computed:
        raise ChecksumMismatchError(
            checksum_mismatch_message(subject, stored, computed, path),
            expected=stored,
            actual=computed,
            subject=subject,
            path=path,
        )
    if expected is not None:
        require_sha256(expected, field="checksum", subject=subject)
        if expected != computed:
            raise ChecksumMismatchError(
                checksum_mismatch_message(subject, expected, computed, path),
                expected=expected,
                actual=computed,
                subject=subject,
                path=path,
            )
    return computed
