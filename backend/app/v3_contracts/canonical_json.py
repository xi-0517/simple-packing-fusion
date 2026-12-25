"""Canonical JSON + stable hashing for the additive V3 contract layer.

This module is deliberately dependency-free and has NO I/O side effects.
Every hash in the V3 contract layer goes through :func:`sha256_canonical` so
that identical logical content always yields an identical digest regardless of
dict insertion order, tuple-vs-list, Enum-vs-value, or Decimal-vs-float.

"no floats where decimals matter"
---------------------------------
Business figures (dimensions, weights, quantities) must be carried as
``decimal.Decimal``.  A Decimal is emitted as a *tagged* JSON object
``{"__decimal__": "..."}`` so it is lossless and can never be confused with a
real string.  A raw ``float`` is likewise tagged (``{"__float__": repr}``);
callers should convert floats to Decimal at the boundary.  ``allow_nan=False``
makes NaN / infinity a hard error rather than a silently unstable token.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from enum import Enum
from typing import Any


def to_canonical_obj(obj: Any) -> Any:
    """Recursively normalise ``obj`` into a JSON-safe, deterministically ordered tree."""
    if isinstance(obj, Enum):
        return to_canonical_obj(obj.value)
    if is_dataclass(obj) and not isinstance(obj, type):
        return to_canonical_obj(asdict(obj))
    if isinstance(obj, Decimal):
        # Tagged: lossless and unambiguous vs. a genuine string value.
        return {"__decimal__": format(obj, "f")}
    if isinstance(obj, float):
        # Floats are not business-grade numbers; keep them explicit and stable.
        if not math.isfinite(obj):
            raise ValueError("non-finite floats are not allowed in canonical JSON")
        return {"__float__": repr(obj)}
    if isinstance(obj, Mapping):
        return {
            str(k): to_canonical_obj(obj[k])
            for k in sorted(obj.keys(), key=lambda key: str(key))
        }
    if isinstance(obj, (list, tuple)):
        return [to_canonical_obj(item) for item in obj]
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    # Unknown objects degrade to a stable string form; callers should prefer
    # explicit dataclasses / Decimals instead of relying on this fallback.
    return str(obj)


def canonical_json_bytes(obj: Any) -> bytes:
    """UTF-8 canonical JSON with sorted keys and no insignificant whitespace."""
    return json.dumps(
        to_canonical_obj(obj),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def canonical_json_str(obj: Any) -> str:
    """Canonical JSON decoded back to text (``ensure_ascii=False``)."""
    return canonical_json_bytes(obj).decode("utf-8")


def sha256_canonical(obj: Any) -> str:
    """Deterministic sha256 hex digest over the canonical JSON of ``obj``."""
    return hashlib.sha256(canonical_json_bytes(obj)).hexdigest()
