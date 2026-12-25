"""V3.7 P0-6 — the solve anchor: prove the numbers a solve used are the numbers
the server actually read.

The hole being closed
---------------------
``/simple-packing/parse`` returned packages and forgot them.  ``/solve`` then
used whatever the browser posted back.  A client could change a carton count, a
dimension or a weight between those two calls and the server had no way to tell
the difference between "the operator confirmed the parse" and "the browser made
something up".

What an anchor is
-----------------
Two digests and an identity:

  * ``file_sha256`` — which bytes were read,
  * ``package_digest`` — the identity-critical content of the packages,
  * ``session_id`` + ``parser_version`` — which code and which parse produced it.

The digest deliberately covers only *identity-critical* fields (id, name, count,
count basis, the three dimensions, weight and its semantics).  Presentational
fields such as ``issues``, ``source_refs``, ``footprint_mm2`` or the derived
``volume_m3`` are excluded on purpose: they are recomputed on every round trip
and including them would make every honest client look like a tamperer.

Numbers are normalised before hashing (``1400``, ``1400.0`` and ``"1400"`` all
become ``1400``) for the same reason.

Failure is explicit, never silent
---------------------------------
A mismatch raises a structured error naming how many packages differ and which
fields moved, and the caller can only proceed by saying ``edited_after_parse``.
That keeps legitimate manual editing possible while turning it into a recorded,
attributable fact instead of an invisible one.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Iterable

#: Fields whose change alters the physical meaning of a package.  A digest over
#: anything less would miss "changed the carton count"; a digest over more would
#: fire on every harmless round trip.
IDENTITY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("package_id", ("package_id", "id", "physical_package_id")),
    ("cargo_name", ("cargo_name", "name")),
    ("quantity", ("quantity", "item_quantity", "total_quantity")),
    ("pieces", ("pieces", "package_count", "cartons")),
    ("length_mm", ("length_mm", "length")),
    ("width_mm", ("width_mm", "width")),
    ("height_mm", ("height_mm", "height")),
    ("weight_kg", ("weight_kg", "gross_weight_kg", "weight")),
    ("weight_semantics", ("weight_semantics", "weight_basis")),
    # --- V3.7 R2: fields that constrain geometry and loading -----------------
    # These were missing from the first version of the whitelist.  Each one can
    # change "can it be stacked, how high, in which pose, under how much load",
    # so flipping one behind the digest's back was a real hole: the numbers
    # stayed the same while the plan silently became impermissible.
    # They are stable across round trips (the client echoes what it received),
    # so including them does not fire on honest traffic.
    ("can_rotate_90", ("can_rotate_90", "rotate")),
    ("stackable_declared", ("stackable_declared", "stackable")),
    ("fragile", ("fragile",)),
    ("max_stack_layers", ("max_stack_layers", "max_layers")),
    ("min_stack_layers", ("min_stack_layers", "min_layers")),
    ("exact_stack_layers", ("exact_stack_layers", "exact_layers")),
    ("declared_top_load_kg", ("declared_top_load_kg", "max_top_load_kg", "top_load_kg")),
    # ``package_count_basis`` records where the count came from
    # (EXPLICIT / ROW_BASED / INFERRED / AMBIGUOUS / UNKNOWN) rather than the
    # count itself, and the original version therefore excluded it.  That was
    # wrong once the five-state model landed: the basis decides whether the
    # numbers may be used as trustworthy spatial planning input.  Relabelling
    # INFERRED as EXPLICIT would upgrade a guess into a fact without touching a
    # single number — exactly the kind of silent rewrite a digest exists to
    # catch.  The count itself is still covered by ``quantity``/``pieces``.
    ("package_count_basis", ("package_count_basis", "count_basis")),
)

#: Fields compared as trimmed text.  Everything else goes through ``_num`` or
#: ``_bool`` so ``"1400"``/``1400``/``1400.0`` and ``"true"``/``True`` are one
#: value rather than three.
_TEXT_FIELDS = frozenset({"package_id", "cargo_name", "weight_semantics",
                          "package_count_basis"})
_BOOL_FIELDS = frozenset({"can_rotate_90", "stackable_declared", "fragile"})

#: Fields an operator may correct through the amendment endpoint.  Anything
#: outside this set is refused, so a "correction" cannot quietly rewrite an
#: unrelated field (the digest would catch it anyway, but refusing at the door
#: produces a much better error than a 409 after the fact).
AMENDABLE_FIELDS: tuple[str, ...] = (
    "quantity", "pieces", "length_mm", "width_mm", "height_mm", "weight_kg",
    "weight_semantics", "package_count_basis", "can_rotate_90",
    "stackable_declared", "fragile", "max_stack_layers", "min_stack_layers",
    "exact_stack_layers", "declared_top_load_kg", "cargo_name",
)


def _first(row: dict, keys: Iterable[str]) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _num(value: Any) -> Any:
    """Normalise a number so ``1400``, ``1400.0`` and ``"1400"`` hash alike."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except (TypeError, ValueError):
            return value.strip()
    else:
        return str(value)
    if math.isnan(number) or math.isinf(number):
        return None
    if number == int(number):
        return int(number)
    return round(number, 3)


def _bool(value: Any) -> Any:
    """Normalise a tri-state flag so ``True``/``"true"``/``1`` hash alike.

    ``None`` stays ``None`` on purpose: "did not declare" is not "declared no",
    and collapsing the two would let an unknown stackability turn into a
    confident "cannot be stacked" (or the reverse) without the digest noticing.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "y", "on", "是", "可"):
        return True
    if text in ("false", "0", "no", "n", "off", "否", "不可"):
        return False
    return text or None


def canonical_row(row: dict) -> dict:
    """The identity-bearing projection of one package, stable across round trips."""
    out: dict[str, Any] = {}
    for label, keys in IDENTITY_FIELDS:
        value = _first(row, keys)
        if label == "package_count_basis":
            # Normalise here so a row carrying the old ``"declared"`` label and
            # one carrying ``"EXPLICIT"`` hash alike — a vocabulary change must
            # not make every historical session look tampered with.
            out[label] = normalise_count_basis(value)
        elif label in _TEXT_FIELDS:
            out[label] = None if value is None else str(value).strip()
        elif label in _BOOL_FIELDS:
            out[label] = _bool(value)
        else:
            out[label] = _num(value)
    return out


def _sorted_canonical(packages: Iterable[dict]) -> list[dict]:
    rows = [canonical_row(row) for row in packages if isinstance(row, dict)]
    # Sort by id, then by the whole row, so two packages sharing an id (which
    # should not happen) still hash deterministically.
    rows.sort(key=lambda r: (str(r.get("package_id") or ""),
                             json.dumps(r, sort_keys=True, ensure_ascii=False)))
    return rows


def packages_digest(packages: Iterable[dict]) -> str:
    """sha256 over the identity-critical content of the packages."""
    payload = json.dumps(_sorted_canonical(packages), sort_keys=True,
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def file_digest(buffer: bytes) -> str:
    return hashlib.sha256(buffer).hexdigest()


def diff_packages(expected: Iterable[dict], received: Iterable[dict],
                  *, limit: int = 5) -> list[dict]:
    """Human-checkable account of what moved between two package lists.

    Only the first ``limit`` differences are returned: the point is to let an
    operator see *what* kind of change triggered the alarm, not to ship a full
    diff to the browser.
    """
    left = {str(r.get("package_id") or ""): canonical_row(r)
            for r in expected if isinstance(r, dict)}
    right = {str(r.get("package_id") or ""): canonical_row(r)
             for r in received if isinstance(r, dict)}
    changes: list[dict] = []
    for pid in sorted(set(left) | set(right)):
        if pid not in left:
            changes.append({"package_id": pid, "change": "added"})
        elif pid not in right:
            changes.append({"package_id": pid, "change": "removed"})
        else:
            fields = [k for k in left[pid]
                      if left[pid].get(k) != right[pid].get(k)]
            if fields:
                changes.append({
                    "package_id": pid,
                    "change": "modified",
                    "fields": fields[:6],
                    "before": {k: left[pid].get(k) for k in fields[:6]},
                    "after": {k: right[pid].get(k) for k in fields[:6]},
                })
        if len(changes) >= limit:
            break
    return changes


def anchor_from_session(session: Any, *, verified: bool,
                        amendment_count: int = 0,
                        differences: list[dict] | None = None,
                        client_digest: str | None = None) -> dict:
    """The block stored inside a plan snapshot so the plan explains its inputs.

    ``edited_after_parse`` is derived from the server-side amendment ledger, not
    from anything the client sent.  That is the whole point of the ledger: a
    claim of "I edited this on purpose" is only meaningful when it is backed by
    a recorded write naming what changed.
    """
    recognition = None
    try:
        mapping = json.loads(getattr(session, "mapping_json", None) or "{}")
        if isinstance(mapping, dict):
            recognition = mapping.get("recognition_mode")
    except (ValueError, TypeError):
        recognition = None
    return {
        "anchored": True,
        "session_id": getattr(session, "id", None),
        "file_sha256": getattr(session, "file_sha256", None),
        "file_name": getattr(session, "file_name", None),
        "sheet": getattr(session, "sheet_name", None),
        "parser_version": getattr(session, "parser_version", None),
        "recognition_mode": recognition,
        "package_digest": getattr(session, "package_digest", None),
        "verified_digest": getattr(session, "current_digest", None)
                            or getattr(session, "package_digest", None),
        "package_count": getattr(session, "physical_package_count", None),
        "cargo_item_line_count": getattr(session, "cargo_item_line_count", None),
        "package_group_count": getattr(session, "package_group_count", None),
        "verified": bool(verified),
        "edited_after_parse": bool(amendment_count),
        "amendment_count": int(amendment_count),
        "client_digest": client_digest,
        "differences": differences or [],
    }


def unanchored_block(packages: Iterable[dict], *,
                     reason: str = "NO_PARSE_SESSION_SUPPLIED") -> dict:
    """Anchor block for a request that names no parse session.

    Not an error by itself — a legacy client keeps working — but the plan must
    say so rather than look as trustworthy as an anchored one.
    """
    rows = [r for r in packages if isinstance(r, dict)]
    return {
        "anchored": False,
        "session_id": None,
        "file_sha256": None,
        "package_digest": packages_digest(rows),
        "package_count": len(rows),
        "verified": False,
        "edited_after_parse": False,
        "amendment_count": 0,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# Physical package count basis — five states (V3.7 R2 §三)
# ---------------------------------------------------------------------------
#: Why a package count is what it is.  The first version of the parser could
#: only say "declared" or "implied_single_package", and the latter was silently
#: treated as one package.  That is the failure mode this enum exists to stop:
#: "we could not tell" must not be rendered as "there is exactly one".
COUNT_BASES: tuple[str, ...] = (
    "EXPLICIT",    # the sheet states the physical package count
    "ROW_BASED",   # one row provably == one physical package
    "INFERRED",    # derived by a documented rule
    "AMBIGUOUS",   # a column exists but its meaning is unclear
    "UNKNOWN",     # no information at all
)
#: Bases whose counts may be used as trustworthy spatial planning input.
TRUSTED_COUNT_BASES = frozenset({"EXPLICIT", "ROW_BASED"})
#: Old labels from before the five-state model.
_LEGACY_BASIS = {
    "declared": "EXPLICIT",
    "implied_single_package": "INFERRED",
}


def normalise_count_basis(raw: Any) -> str | None:
    """Map any historical spelling onto the five-state vocabulary."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text in COUNT_BASES:
        return text
    return _LEGACY_BASIS.get(text.lower(), "UNKNOWN")


# ---------------------------------------------------------------------------
# Server-side amendment ledger (V3.7 R2 §2.2)
# ---------------------------------------------------------------------------

class AmendmentRejected(ValueError):
    """A correction the server refuses to record, with a structured reason."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


#: Amendments on these must stay strictly positive.  Zero-length cargo is not a
#: correction, it is a deletion dressed up as one.
_POSITIVE_FIELDS = frozenset({
    "quantity", "pieces", "length_mm", "width_mm", "height_mm", "weight_kg",
    "max_stack_layers", "min_stack_layers", "exact_stack_layers",
    "declared_top_load_kg",
})


def coerce_amendment_value(field: str, value: Any) -> Any:
    """Validate one corrected value, raising ``AmendmentRejected`` on anything
    the server will not put its name to."""
    if field not in AMENDABLE_FIELDS:
        raise AmendmentRejected(
            "FIELD_NOT_AMENDABLE",
            f"「{field}」不是可以通过修改登记变更的字段；"
            f"允许的字段：{', '.join(AMENDABLE_FIELDS)}",
            field=field)
    if field in _BOOL_FIELDS:
        parsed = _bool(value)
        if parsed is None:
            raise AmendmentRejected("INVALID_AMENDMENT_VALUE",
                                    f"「{field}」需要布尔值", field=field)
        return parsed
    if field == "weight_semantics":
        from app.services.loading import weight_semantics as wsem

        text = str(value or "").strip()
        if text not in wsem.ALL_CLASSES:
            raise AmendmentRejected(
                "INVALID_WEIGHT_SEMANTICS",
                f"未知的重量口径「{text}」", field=field,
                allowed=list(wsem.ALL_CLASSES))
        return text
    if field == "package_count_basis":
        text = normalise_count_basis(value)
        if text is None:
            raise AmendmentRejected("INVALID_AMENDMENT_VALUE",
                                    "件数依据不能为空", field=field,
                                    allowed=list(COUNT_BASES))
        return text
    if field == "cargo_name":
        text = str(value or "").strip()
        if not text:
            raise AmendmentRejected("INVALID_AMENDMENT_VALUE",
                                    "品名不能改成空值", field=field)
        return text

    number = _num(value)
    if not isinstance(number, (int, float)):
        raise AmendmentRejected("INVALID_AMENDMENT_VALUE",
                                f"「{field}」需要数值，收到 {value!r}", field=field)
    if field in _POSITIVE_FIELDS and number <= 0:
        raise AmendmentRejected("INVALID_AMENDMENT_VALUE",
                                f"「{field}」必须大于 0，收到 {number}", field=field)
    return number


#: 手动新增货物必须给出的身份字段。其余字段沿用模型默认值，仍可被服务端校验。
MANUAL_REQUIRED_FIELDS: tuple[str, ...] = (
    "cargo_name", "length_mm", "width_mm", "height_mm", "weight_kg",
)
MANUAL_OPS = ("update", "add", "remove")


def build_manual_package(package_id: str, changes: dict[str, Any]) -> tuple[dict, list[dict]]:
    """Build one authoritative package row from an operator's manual entry.

    The row is shaped exactly like a parser output row, so solve/plan/validator
    see no "manual" shortcut: only the parse-session amendment ledger records
    where the numbers came from.
    """
    target = str(package_id or "").strip()
    if not target:
        raise AmendmentRejected("PACKAGE_ID_MISSING", "手动货物必须有稳定 ID")
    if not isinstance(changes, dict) or not changes:
        raise AmendmentRejected("EMPTY_AMENDMENT", "手动货物至少要包含品名、尺寸与重量")
    # 新增请求的 changes 里会带着前端分配的独立 ID；它是身份键，不是可改字段，
    # 但必须与路径/参数里的目标一致，不能借此悄悄换掉 package_id。
    supplied_id = changes.get("package_id")
    if supplied_id not in (None, "", target):
        raise AmendmentRejected("PACKAGE_ID_MISMATCH",
                                "手动货物的 package_id 与登记目标不一致",
                                package_id=target)
    unknown = [k for k in changes
               if k not in AMENDABLE_FIELDS and k != "package_id"]
    if unknown:
        raise AmendmentRejected("FIELD_NOT_AMENDABLE",
                                f"手动货物含未知字段：{', '.join(sorted(unknown))}",
                                fields=sorted(unknown))
    missing = [k for k in MANUAL_REQUIRED_FIELDS if changes.get(k) in (None, "")]
    if missing:
        raise AmendmentRejected("MANUAL_CARGO_INCOMPLETE",
                                f"手动货物缺少必填字段：{', '.join(missing)}",
                                fields=missing)

    defaults: dict[str, Any] = {
        "quantity": 1,
        "pieces": 1,
        "weight_semantics": "gross",
        "package_count_basis": "EXPLICIT",
        "can_rotate_90": True,
        "stackable_declared": None,
        "fragile": False,
        "max_stack_layers": None,
        "min_stack_layers": None,
        "exact_stack_layers": None,
        "declared_top_load_kg": None,
    }
    row: dict[str, Any] = {"package_id": target}
    ledger: list[dict] = []
    for field in AMENDABLE_FIELDS:
        supplied = changes.get(field, defaults.get(field))
        if supplied is None and field not in MANUAL_REQUIRED_FIELDS:
            row[field] = None
            continue
        value = coerce_amendment_value(field, supplied)
        row[field] = value
        ledger.append({"field": field, "before": None, "after": value})

    length = float(row["length_mm"])
    width = float(row["width_mm"])
    height = float(row["height_mm"])
    weight = float(row["weight_kg"])
    row.update({
        "weight_unit": "kg",
        "weight_source": "MANUAL_ENTRY",
        "volume_m3": round(length * width * height / 1e9, 6),
        "footprint_mm2": round(length * width, 3),
        "has_geometry": True,
        "weight_known": weight > 0,
        "issues": [],
        "source_refs": [],
    })
    return row, ledger


def apply_amendment(packages: Iterable[dict], *, package_id: str,
                    changes: dict[str, Any],
                    op: str = "update") -> tuple[list[dict], list[dict]]:
    """Apply one recorded operation to a copy of the package list.

    ``update`` changes an existing row; ``add`` creates a parser-shaped row;
    ``remove`` deletes an unsubmitted row.  All three go through the same
    field validation and the same append-only amendment ledger.
    """
    if op not in MANUAL_OPS:
        raise AmendmentRejected("INVALID_AMENDMENT_OP",
                                f"不支持的货物修改类型：{op}", op=op)
    target = str(package_id or "").strip()
    if not target:
        raise AmendmentRejected("PACKAGE_ID_MISSING", "修改登记必须指明货物")
    if op == "add":
        added, ledger = build_manual_package(target, changes)
        rows = [dict(raw) for raw in packages if isinstance(raw, dict)]
        if any(str(r.get("package_id") or "") == target for r in rows):
            raise AmendmentRejected("DUPLICATE_PACKAGE_ID",
                                    f"货物 ID {target} 已存在", package_id=target)
        rows.append(added)
        return rows, ledger
    if not isinstance(changes, dict) or not changes:
        raise AmendmentRejected("EMPTY_AMENDMENT", "修改登记至少要包含一个字段")

    rows: list[dict] = []
    found = False
    ledger: list[dict] = []
    for raw in packages:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        if str(row.get("package_id") or "") == target:
            found = True
            if op == "remove":
                ledger.append({"field": "package", "before": row, "after": None})
                continue
            for field, supplied in changes.items():
                new_value = coerce_amendment_value(field, supplied)
                ledger.append({
                    "field": field,
                    "before": row.get(field),
                    "after": new_value,
                })
                row[field] = new_value
        rows.append(row)
    if not found:
        raise AmendmentRejected("PACKAGE_NOT_IN_PARSE",
                                f"货物 {target} 不在这次解析结果中")
    if not ledger:
        raise AmendmentRejected("EMPTY_AMENDMENT", "修改登记至少要包含一个字段")
    return rows, ledger


def amendment_block(*, session_id: str | None, sequence: int,
                    amendment_id: str | None,
                    ledger: list[dict], reason: str,
                    operator: str | None, resulting_digest: str) -> dict:
    """The audit record stored on the plan so it explains its own corrections."""
    return {
        "session_id": session_id,
        "sequence": int(sequence),
        "amendment_id": amendment_id,
        "changes": ledger,
        "reason": reason,
        "operator": operator,
        "resulting_digest": resulting_digest,
    }
