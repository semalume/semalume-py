"""3-part semantic versions and collection version constraints (SML 9 Clause 13).

A version constraint string is ``*`` (any version) or a comma-separated
conjunction of comparators over ``MAJOR.MINOR.PATCH`` versions:
``>=``, ``<=``, ``>``, ``<``, ``=``, ``!=``, a bare version (equivalent to
``=``), and the shorthands ``^x.y.z`` (``>=x.y.z, <(x+1).0.0``) and
``~x.y.z`` (``>=x.y.z, <x.(y+1).0``). Whitespace around commas and operators
is insignificant.
"""

from __future__ import annotations

import re

from .errors import ConstraintError, ManifestError

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_COMPARATOR_RE = re.compile(r"^(>=|<=|!=|>|<|=|\^|~)?\s*(\d+)\.(\d+)\.(\d+)$")


def _parse_version_tuple(text):
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.match(text.strip())
    if not match:
        return None
    return tuple(int(group) for group in match.groups())


def parse_version(text, *, context="version"):
    """Parse a 3-part version into a comparable (major, minor, patch) tuple."""
    parsed = _parse_version_tuple(text)
    if parsed is None:
        raise ManifestError(
            f"malformed {context} {text!r}: expected MAJOR.MINOR.PATCH"
        )
    return parsed


def format_version(version):
    if isinstance(version, str):
        return version.strip()
    return ".".join(str(part) for part in version)


def is_version(text):
    return _parse_version_tuple(text) is not None


class Constraint:
    """A parsed version constraint; comparators must all hold."""

    def __init__(self, text, comparators):
        self.text = text.strip()
        self.comparators = tuple(comparators)

    def matches(self, version):
        version_tuple = (
            version if isinstance(version, tuple) else _parse_version_tuple(version)
        )
        if version_tuple is None:
            raise ManifestError(f"invalid version: {version!r}")
        for operator, target in self.comparators:
            if operator == "=" and not (version_tuple == target):
                return False
            if operator == "!=" and not (version_tuple != target):
                return False
            if operator == ">" and not (version_tuple > target):
                return False
            if operator == ">=" and not (version_tuple >= target):
                return False
            if operator == "<" and not (version_tuple < target):
                return False
            if operator == "<=" and not (version_tuple <= target):
                return False
        return True

    def __repr__(self):
        return f"Constraint({self.text!r})"


def parse_constraint(text, *, context=None):
    """Parse a constraint string, raising ConstraintError with context on error."""
    prefix = f"{context}: " if context else ""

    def fail(reason):
        raise ConstraintError(f"{prefix}malformed version constraint {text!r}: {reason}")

    if not isinstance(text, str):
        fail("constraint must be a string")
    stripped = text.strip()
    if not stripped:
        fail("empty constraint")
    if stripped == "*":
        return Constraint(stripped, [])

    comparators = []
    for raw_part in stripped.split(","):
        piece = raw_part.strip()
        if not piece:
            fail("empty comparator")
        match = _COMPARATOR_RE.match(piece)
        if not match:
            fail(f"invalid comparator {piece!r}")
        operator = match.group(1)
        version_tuple = tuple(int(match.group(index)) for index in (2, 3, 4))
        if operator in (None, "="):
            comparators.append(("=", version_tuple))
        elif operator == "!=":
            comparators.append(("!=", version_tuple))
        elif operator in (">", ">=", "<", "<="):
            comparators.append((operator, version_tuple))
        elif operator == "^":
            comparators.append((">=", version_tuple))
            comparators.append(("<", (version_tuple[0] + 1, 0, 0)))
        elif operator == "~":
            comparators.append((">=", version_tuple))
            comparators.append(("<", (version_tuple[0], version_tuple[1] + 1, 0)))
        else:  # pragma: no cover - regex guards this
            fail(f"unknown operator {operator!r}")
    return Constraint(stripped, comparators)


def combine_constraints(constraints):
    """Conjoin multiple Constraint objects (or strings) into one."""
    parsed = [
        item if isinstance(item, Constraint) else parse_constraint(item)
        for item in constraints
    ]
    comparators = []
    for item in parsed:
        comparators.extend(item.comparators)
    text = ", ".join(item.text for item in parsed) if parsed else "*"
    return Constraint(text, comparators)


def satisfies(version, constraint):
    """True when version (string or tuple) satisfies constraint (string or Constraint)."""
    parsed_constraint = (
        constraint if isinstance(constraint, Constraint) else parse_constraint(constraint)
    )
    if isinstance(version, str):
        version = parse_version(version)
    return parsed_constraint.matches(version)


def best_matching_version(versions, constraint, *, context=None):
    """Return the highest version string satisfying constraint, or None."""
    parsed_constraint = (
        constraint
        if isinstance(constraint, Constraint)
        else parse_constraint(constraint, context=context)
    )
    best_text = None
    best_tuple = None
    for version in versions:
        version_tuple = parse_version(version)
        if not parsed_constraint.matches(version_tuple):
            continue
        if best_tuple is None or version_tuple > best_tuple:
            best_text, best_tuple = version, version_tuple
    return best_text


def max_version(versions):
    """Return the highest version string in versions, or None when empty."""
    best_text = None
    best_tuple = None
    for version in versions:
        version_tuple = parse_version(version)
        if best_tuple is None or version_tuple > best_tuple:
            best_text, best_tuple = version, version_tuple
    return best_text
