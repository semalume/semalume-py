"""Exception hierarchy for the pure-Python Semalume resolver helpers."""

from __future__ import annotations

DATA_FETCH_HINT = "semalume data fetch <collection.json>"


class SemalumeError(Exception):
    """Base class for all resolver/validation errors."""


class ManifestError(SemalumeError):
    """A distribution document or artifact is malformed or inconsistent."""


class ConstraintError(ManifestError):
    """A version constraint string is malformed."""


class ChecksumMismatchError(SemalumeError):
    """A byte digest or canonical artifact checksum did not verify."""

    def __init__(self, message, *, expected=None, actual=None, subject=None, path=None):
        super().__init__(message)
        self.expected = expected
        self.actual = actual
        self.subject = subject
        self.path = path


class CompatibilityError(SemalumeError):
    """A runtime, vocabulary, or schema compatibility rule was violated."""

    def __init__(self, message, *, kind=None, recorded=None, loaded=None):
        super().__init__(message)
        self.kind = kind
        self.recorded = recorded
        self.loaded = loaded


class ArtifactNotFoundError(SemalumeError):
    """An artifact is missing or no available version satisfies a constraint."""

    def __init__(self, message, *, kind=None, artifact_id=None, version=None, command=None):
        super().__init__(message)
        self.kind = kind
        self.artifact_id = artifact_id
        self.version = version
        self.command = command


class EmbeddedClosureError(SemalumeError):
    """A language's embedded-language closure is incomplete."""

    def __init__(self, message, *, language=None, missing=None):
        super().__init__(message)
        self.language = language
        self.missing = missing


class LockMismatchError(SemalumeError):
    """Re-resolving a collection did not reproduce the locked entries."""

    def __init__(self, message, *, mismatches=None):
        super().__init__(message)
        self.mismatches = list(mismatches or [])


def missing_artifact_message(artifact_id, version=None):
    """The actionable missing-artifact diagnostic required by SML 9 Clause 14."""
    reference = f"{artifact_id}@{version}" if version else str(artifact_id)
    return (
        f"missing artifact {reference}: run `semalume data install {artifact_id}` "
        f"or `{DATA_FETCH_HINT}`"
    )


def unsatisfied_constraint_message(kind, artifact_id, constraint, available):
    """Actionable diagnostic for an unsatisfiable collection requirement."""
    available_text = ", ".join(available) if available else "none"
    return (
        f"no version of {kind} {artifact_id} satisfies {constraint} "
        f"(available: {available_text}); run `semalume data install {artifact_id}` "
        f"or `{DATA_FETCH_HINT}`"
    )


def checksum_mismatch_message(subject, expected, actual, path=None):
    message = f"checksum mismatch for {subject}: expected {expected}, computed {actual}"
    if path:
        message += f" ({path})"
    return message
