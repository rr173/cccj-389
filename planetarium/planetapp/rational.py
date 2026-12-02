"""Exact rational number handling and canonical JSON serialization.

All geometry in this project is computed with :class:`fractions.Fraction`.
Floating point values are rejected at the parse boundary so that every
reported result is reproducible bit-for-bit.
"""
from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from typing import Any


class RationalError(ValueError):
    """Raised when an input cannot be interpreted as an exact rational number."""


def frac(value: Any) -> Fraction:
    """Coerce an input value to a Fraction.

    Accepted inputs: :class:`Fraction`, :class:`int`, or a string holding
    either an integer or a fraction such as ``"1/4"`` / ``"-3/7"``.
    Booleans and floats are rejected explicitly.
    """
    if isinstance(value, bool):
        raise RationalError("boolean is not a rational coordinate")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        raise RationalError(
            f"float value {value!r} is forbidden; use an integer or 'p/q' string"
        )
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise RationalError("empty rational string")
        try:
            return Fraction(text)
        except (ZeroDivisionError, ValueError) as exc:
            raise RationalError(f"invalid rational literal {value!r}: {exc}") from exc
    raise RationalError(f"unsupported rational value type: {type(value).__name__}")


def frac_field(obj: dict, key: str) -> Fraction:
    if key not in obj:
        raise RationalError(f"missing required rational field {key!r}")
    return frac(obj[key])


def point(value: Any) -> tuple[Fraction, Fraction]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise RationalError(f"point must be a 2-element array, got {value!r}")
    return frac(value[0]), frac(value[1])


def _reject_float(num: Any) -> Any:
    raise RationalError(
        f"floating-point JSON number {num!r} is forbidden; use strings like '1/3'"
    )


def parse_json(text: str) -> Any:
    """Parse JSON while rejecting every floating-point literal."""
    return json.loads(text, parse_float=_reject_float)


def to_jsonable(obj: Any) -> Any:
    """Recursively convert Fractions (and other types) to JSON-friendly data."""
    if isinstance(obj, Fraction):
        return str_fraction(obj)
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    # No floats should ever reach here.
    raise RationalError(f"cannot serialize object of type {type(obj).__name__}")


def str_fraction(value: Fraction) -> str:
    """Stable string form: integers stay integers, otherwise 'p/q'."""
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def canonical_json(obj: Any) -> str:
    """Canonical JSON text with sorted keys and exact fraction strings."""
    return json.dumps(
        to_jsonable(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def fingerprint(obj: Any) -> str:
    """Deterministic SHA-256 fingerprint of a canonicalized object."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()
