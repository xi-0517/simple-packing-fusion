"""V3.6 Gate 1 — server-authoritative plan snapshot operations.

Why this module exists
----------------------
Before Gate 1 the manual-placement path worked like this: the browser built a
whole new snapshot (it appended a coordinate, edited ``placed`` and removed the
id from ``unplaced``) and POSTed it to ``/v351/plans/{id}/draft``.  The server
stored whatever it received and never re-derived anything; ``/validate`` was
just as trusting — it accepted the caller's ``hard_error_codes`` /
``top_load_evidence_verified`` claims verbatim.  A caller could therefore mint a
"VALIDATED" plan with a forged verdict.

This module moves the arithmetic to the server:

* the cargo master and the coordinates come from the **stored snapshot** (the
  hash covers them), never from the request body;
* the only client inputs are "which cargo, which slot, which coordinate, which
  discrete orientation" — and the dimension used is always the master's;
* support_below / tier are recomputed from geometry, not taken from the client;
* the final verdict comes from ``loading.validator.validate`` through the
  production ``Candidate.verify`` path (same code the solvers are judged by).

It deliberately does NOT change the solver, the validator, container specs or
any historical plan row.
"""
from __future__ import annotations

import copy
from typing import Any

from fastapi import HTTPException

from ..loading.support_geometry import analyze_support

#: Coordinates are integer millimetres; a half-millimetre slack absorbs float
#: noise without letting a real overlap through (validator uses 1e-6 internally).
_EPS = 1.0


def _fail(status: int, code: str, message: str, **extra: Any) -> None:
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=status, detail=detail)


# ---------------------------------------------------------------------------
# snapshot -> production objects
# ---------------------------------------------------------------------------

def cargo_master(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """The plan's own cargo list (written once at AUTO creation, hash-covered).

    A dict keyed by cargo_id is built downstream (``by_id``).  If the master
    contained two rows with the same id, that dict used to silently keep the
    last one — one cargo vanished from the integrity check while its coord or
    unplaced entry still referenced it.  Refuse duplicate / empty ids here, at
    the single gate every revalidation passes through, so nothing can be
    silently deduplicated later.
    """
    rows = snapshot.get("cargo_packages")
    if not isinstance(rows, list) or not rows:
        _fail(422, "PLAN_CARGO_DATA_MISSING",
              "该 Plan 快照未保存货物清单，服务端无法重新校验；请重新求解生成新方案"
              "（历史快照不得凭空补数据）")
    seen: dict[str, int] = {}
    empty = 0
    duplicates: list[str] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            _fail(422, "PLAN_CARGO_ROW_INVALID",
                  f"货物清单第 {index + 1} 行不是有效对象")
        cid = str(row.get("cargo_id") or row.get("package_id") or "").strip()
        if not cid:
            empty += 1
            continue
        if cid in seen:
            duplicates.append(cid)
        else:
            seen[cid] = index
    if empty:
        _fail(422, "PLAN_CARGO_ID_MISSING",
              f"货物清单中有 {empty} 行缺少 cargo_id/package_id，无法保证货物守恒",
              empty_count=empty)
    if duplicates:
        _fail(422, "PLAN_CARGO_DUPLICATE_ID",
              f"货物清单中有 {len(duplicates)} 个重复的 cargo_id，拒绝静默去重",
              duplicate_ids=sorted(set(duplicates))[:20])
    return rows


def _container_for(bin_row: dict[str, Any], slots: list[dict[str, Any]] | None,
                   slot_index: int):
    """Authoritative container profile: builtin specs + that slot's overrides."""
    from dataclasses import replace

    from app.services.loading.container_specs import get_profile

    code = str(bin_row.get("code") or "20GP")
    try:
        base = get_profile(code)
    except KeyError:
        _fail(422, "UNKNOWN_CONTAINER_CODE", f"柜型 {code!r} 不在权威柜型表中")
    overrides: dict[str, Any] = {}
    if slots and slot_index < len(slots) and isinstance(slots[slot_index], dict):
        raw = slots[slot_index].get("overrides") or {}
        if isinstance(raw, dict):
            fields = set(base.__dataclass_fields__)
            overrides = {k: v for k, v in raw.items() if k in fields and v is not None}
    return replace(base, **overrides) if overrides else base


def _first(*values: Any) -> Any:
    """First value that is not None (0 is a legitimate value, so no truthiness)."""
    for value in values:
        if value is not None:
            return value
    return None


def _mass_of(row: dict[str, Any]) -> float | None:
    """Planning mass from whichever key the producer used.

    The solve path writes ``CargoPackage`` field names (``gross_weight_kg``),
    while the simple-packing export writes ``SimplePackage.to_dict()`` names
    (``weight_kg``).  Reading only the first made every plan created through the
    UI carry ``mass_kg=None``, and the Validator then rejected every placement
    with ``NO_KNOWN_MASS`` — a real 422 the browser could not explain.
    """
    value = _first(row.get("gross_weight_kg"), row.get("weight_kg"),
                   row.get("planning_mass_kg"), row.get("mass_kg"))
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _package(row: dict[str, Any]):
    from app.services.loading.manifest import CargoPackage

    cargo_id = str(row.get("cargo_id") or row.get("package_id") or "")
    if not cargo_id:
        _fail(422, "CARGO_ID_MISSING", "货物清单中存在缺少 cargo_id 的记录")
    return CargoPackage(
        cargo_id=cargo_id,
        description=row.get("cargo_name") or row.get("description"),
        package_type=row.get("package_type"),
        quantity=_first(row.get("item_quantity"), row.get("quantity")),
        package_count=float(_first(row.get("package_count"), row.get("pieces"), 1) or 1),
        length_mm=float(row.get("length_mm") or 0) or None,
        width_mm=float(row.get("width_mm") or 0) or None,
        height_mm=float(row.get("height_mm") or 0) or None,
        gross_weight_kg=_mass_of(row),
        net_weight_kg=(float(row["net_weight_kg"])
                       if row.get("net_weight_kg") is not None else None),
        can_rotate_90=bool(row.get("can_rotate_90", True)),
        physical_package_id=row.get("physical_package_id"),
        p_sales_exact_two_layers=bool(row.get("p_sales_exact_two_layers")),
        stackable=bool(_first(row.get("stackable"),
                              # ``stackable_declared`` is the UI's field: True =
                              # declared stackable, None = unknown, which must not
                              # be read as "allowed".
                              row.get("stackable_declared"))),
        fragile=bool(row.get("fragile")),
        source_line_id=row.get("source_line_id"),
        stackable_known=bool(_first(row.get("stackable_known"),
                                    row.get("stackable_declared") is not None)),
        max_top_load_kg=(float(row["max_top_load_kg"])
                         if row.get("max_top_load_kg") is not None else None),
        max_stack_layers=(row.get("max_stack_layers") if row.get("max_stack_layers") is not None
                          else None),
    )


def _placement(coord: dict[str, Any]):
    from app.services.loading.solver import Placement

    return Placement(
        cargo_id=str(coord.get("cargo_id")),
        x=float(coord.get("x") or 0), y=float(coord.get("y") or 0), z=float(coord.get("z") or 0),
        length_mm=float(coord.get("length_mm") or 0),
        width_mm=float(coord.get("width_mm") or 0),
        height_mm=float(coord.get("height_mm") or 0),
        rotated=bool(coord.get("rotated")),
        tier=int(coord.get("tier") or 0),
        mass_basis=str(coord.get("mass_basis") or "unlabelled"),
        gross_weight_kg=(float(coord["mass_kg"]) if coord.get("mass_kg") is not None else None),
        planning_mass_kg=(float(coord["mass_kg"]) if coord.get("mass_kg") is not None else None),
        support_below=[str(s) for s in (coord.get("support_below") or [])],
    )


def _constraints(snapshot: dict[str, Any]) -> dict[str, Any]:
    from app.services.loading.v32.adapter import constraints_from_profile

    rule_snapshot = snapshot.get("rule_snapshot") or {}
    profile = rule_snapshot.get("profile") if isinstance(rule_snapshot, dict) else None
    return constraints_from_profile(profile if isinstance(profile, dict) else None)


def validate_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Run the independent Validator over a stored snapshot.  Never trusts input.

    Returns a verdict dict with the same six dimensions the solver candidates are
    judged by.  ``delivery_eligible`` stays False unless the evidence dimension
    is genuinely satisfied (it never is today: no top-load evidence exists).
    """
    from app.services.loading.v32.core import Candidate

    master = cargo_master(snapshot)
    packages = [_package(row) for row in master]
    # Belt-and-braces: cargo_master already rejects duplicates; keep the count
    # assertion so a future caller that bypasses it cannot reintroduce the
    # dict-overwrite blind spot silently.
    by_id: dict[str, Any] = {}
    for pkg in packages:
        if pkg.cargo_id in by_id:
            _fail(422, "PLAN_CARGO_DUPLICATE_ID",
                  f"cargo_id {pkg.cargo_id} 重复，拒绝以字典覆盖方式静默去重")
        by_id[pkg.cargo_id] = pkg
    slots = snapshot.get("container_slots") if isinstance(snapshot.get("container_slots"), list) else None

    # Each container is judged on its own cargo subset (placed + unplaced), the
    # same way the solver's per-bin candidates are built.  Handing every bin the
    # full master would report every cargo of the other bins as MISSING.
    accounted: set[str] = set()
    containers: list[dict[str, Any]] = []
    # 人工多柜方案允许存在刚加进来、尚未分货的空柜位。把它交给 Validator
    # 会收到 NO_PACKAGES（那是"求解结果里一个柜都没分到货"的语义），从而
    # 把合法的空柜误判成物理硬错误。只跳过 MANUAL 快照里完全空的柜位；
    # 求解结果仍按原样全量送检，不放宽任何安全判定。
    manual_empty_bin_allowed = str(snapshot.get("mode") or "").upper() == "MANUAL"
    for index, bin_row in enumerate(snapshot.get("per_bin") or []):
        slot_index = int(bin_row.get("slot", index))
        coords = bin_row.get("coords") or []
        unplaced_ids = [str(i) for i in (bin_row.get("unplaced") or [])]
        if manual_empty_bin_allowed and not coords and not unplaced_ids:
            continue
        # A cargo may be placed OR unplaced, never both; and no id may be placed
        # twice in one bin.  The old set-based merge hid both cases.
        coord_ids = [str(c.get("cargo_id")) for c in coords]
        duplicated_placed = sorted({cid for cid in coord_ids if coord_ids.count(cid) > 1})
        if duplicated_placed:
            _fail(422, "PLAN_CARGO_PLACED_TWICE",
                  f"柜 {slot_index + 1} 中同一货物出现多次坐标",
                  cargo_ids=duplicated_placed[:20])
        both = sorted(set(coord_ids) & set(unplaced_ids))
        if both:
            _fail(422, "PLAN_CARGO_PLACED_AND_UNPLACED",
                  f"货物既在柜内又被标记为未装（快照不一致）",
                  cargo_ids=both[:20])
        ids = set(coord_ids) | set(unplaced_ids)
        accounted |= ids
        placements = []
        for coord in coords:
            cid = str(coord.get("cargo_id"))
            pkg = by_id.get(cid)
            if pkg is None:
                _fail(422, "PLAN_COORD_NOT_IN_CARGO_LIST",
                      f"柜内坐标 {cid} 不在该 Plan 的货物清单中（快照不一致）")
            pl = _placement(coord)
            # The stored footprint must be the master's own orientation.  A
            # mismatch means the snapshot was hand-edited, not solved.
            expected = ((pkg.width_mm, pkg.length_mm) if pl.rotated
                        else (pkg.length_mm, pkg.width_mm))
            if pkg.length_mm and (abs(pl.length_mm - expected[0]) > _EPS
                                  or abs(pl.width_mm - expected[1]) > _EPS):
                _fail(422, "PLAN_COORD_DIM_MISMATCH",
                      f"{cid} 快照尺寸 {pl.length_mm}×{pl.width_mm} 与货物清单"
                      f" {pkg.length_mm}×{pkg.width_mm} 不一致")
            placements.append(pl)
        unplaced = [{"cargo_id": cid, "reason": "快照记录为未装"} for cid in unplaced_ids]
        containers.append({
            "label": f"slot-{slot_index}",
            "profile": _container_for(bin_row, slots, index),
            "packages": [p for p in packages if p.cargo_id in ids],
            "placements": placements,
            "unplaced": unplaced,
            "validation": {},
            "strategy_bounds": None,
        })

    if not containers:
        _fail(422, "PLAN_HAS_NO_BIN", "该 Plan 快照没有柜位记录，无法校验")
    unaccounted = sorted(set(by_id) - accounted)
    if unaccounted:
        _fail(422, "PLAN_CARGO_UNACCOUNTED",
              f"货物清单中有 {len(unaccounted)} 件既不在柜内也不在待装清单中，快照不一致",
              cargo_ids=unaccounted[:20])

    cand = Candidate(name="stored-plan", method="server_revalidate", config={},
                     containers=containers)
    verification = cand.verify(_constraints(snapshot), stack_trial=True)
    verdict = verification.to_dict()

    # FINAL-POLISH F-01: an AUTO plan created before the rule-snapshot fix (or
    # one whose profile id cannot be resolved) carries an explicit UNRESOLVED
    # marker instead of a fake "unrestricted" profile.  Surface that fact in the
    # verdict so the UI/auditor can tell customer HARD rules were NOT proven.
    # This is a reporting-only flag: _constraints() above still reads the same
    # snapshot.rule_snapshot.profile and no constraint is relaxed or widened.
    rule_snapshot = snapshot.get("rule_snapshot")
    unresolved = (isinstance(rule_snapshot, dict)
                  and rule_snapshot.get("resolution") == "UNRESOLVED")

    hard = list(verdict.get("hard_error_codes") or [])
    customer = list(verdict.get("customer_error_codes") or [])
    evidence = list(verdict.get("evidence_codes") or [])
    per_container = list(verdict.get("per_container") or [])
    fill_complete = bool(verdict.get("fill_complete"))
    unplaced_count = sum(int(pc.get("unplaced_count") or 0) for pc in per_container)
    placed_count = sum(int(pc.get("placed_count") or 0) for pc in per_container)
    # Four outcomes, not three.  ``validator`` reports an unplaced carton as an
    # error and therefore calls an unfinished plan INFEASIBLE; that is the
    # solver's vocabulary ("this solve failed"), not the truth about a manual
    # draft the operator is still filling.  Without this branch a 40GP holding
    # 2 of 30 cartons was reported as "不可行 / 装不下" on screen.
    # Priority: hard safety > rules/evidence (statements about the cargo that IS
    # placed) > shortfall > pass.  Shortfall never becomes INFEASIBLE.
    if hard:
        status = "INFEASIBLE"
    elif customer or evidence or verdict.get("entry_blocked"):
        status = "CONDITIONAL"
    elif not fill_complete:
        status = "PARTIAL"
    else:
        status = "FEASIBLE"

    return {
        "status": status,
        "hard_error_codes": hard,
        "customer_error_codes": customer,
        "evidence_codes": evidence,
        "warning_codes": list(verdict.get("warning_codes") or []),
        "entry_blocked": list(verdict.get("entry_blocked") or []),
        "per_container": per_container,
        # Fill dimension, kept separate from safety: "not finished" is neither
        # "passed" nor "does not fit".
        "fill_complete": fill_complete,
        "fill_codes": list(verdict.get("fill_codes") or []),
        "placed_count": placed_count,
        "unplaced_count": unplaced_count,
        "physical_safety_ok": bool(verdict.get("physical_safety_ok")),
        "customer_rules_ok": bool(verdict.get("customer_rules_ok")),
        "evidence_sufficient": bool(verdict.get("evidence_sufficient")),
        # Evidence is never inherited from status.
        "delivery_eligible": (bool(verdict.get("delivery_eligible"))
                              and fill_complete and not customer and not hard),
        "validator": "loading.validator.validate (via Candidate.verify)",
        "validator_version": "V3.6-Gate1",
        # Kept for the existing lifecycle signature; server never promotes these.
        "support_evidence_verified": bool(verdict.get("evidence_sufficient")),
        "top_load_evidence_verified": False,
        "approved_exception_rule_ids": [],
        "validation_source": "SERVER_VALIDATOR",
        # F-01 rule-source provenance (reporting only, no effect on status).
        "rule_snapshot_status": "UNRESOLVED" if unresolved else "RESOLVED",
        "rule_snapshot_warning_codes": (
            ["RULE_SNAPSHOT_UNRESOLVED"] if unresolved else []),
        "rule_snapshot_warning": (
            str(rule_snapshot.get("warning") or
                "客户规则来源不完整，HARD 规则无法证明已执行")
            if unresolved else None),
    }


# ---------------------------------------------------------------------------
# one-cargo placement edit
# ---------------------------------------------------------------------------

def _overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (a["x"] < b["x"] + b["length_mm"] - _EPS
            and a["x"] + a["length_mm"] > b["x"] + _EPS
            and a["y"] < b["y"] + b["width_mm"] - _EPS
            and a["y"] + a["width_mm"] > b["y"] + _EPS)


def derive_supports(coord: dict[str, Any], others: list[dict[str, Any]]) -> list[str]:
    """Geometric supports: tops that touch this footprint, not client claims."""
    top = float(coord["z"])
    if top <= _EPS:
        return []
    supports: list[dict[str, Any]] = []
    for other in others:
        if other.get("cargo_id") == coord.get("cargo_id"):
            continue
        if abs((float(other.get("z") or 0) + float(other.get("height_mm") or 0)) - top) > 1:
            continue
        if _overlaps(coord, other):
            supports.append(other)
    return [str(s["cargo_id"]) for s in supports]


def apply_placement(snapshot: dict[str, Any], *, cargo_id: str, slot: int,
                    x: float, y: float, z: float, rotated: bool) -> dict[str, Any]:
    """Apply ONE placement to a copy of the snapshot.  Server-side arithmetic.

    The client supplies only the target coordinate and a discrete orientation.
    Dimensions, mass, support_below and tier are all derived here.
    """
    master = cargo_master(snapshot)
    pkg = next((row for row in master
                if str(row.get("cargo_id") or row.get("package_id")) == cargo_id), None)
    if pkg is None:
        _fail(422, "CARGO_NOT_IN_PLAN", f"{cargo_id} 不属于该 Plan 的货物清单")
    if not (pkg.get("length_mm") and pkg.get("width_mm") and pkg.get("height_mm")):
        _fail(422, "CARGO_MISSING_DIMENSION", f"{cargo_id} 缺少尺寸，禁止落位")

    bins = snapshot.get("per_bin") or []
    target = next((b for b in bins if int(b.get("slot", -1)) == slot), None)
    if target is None:
        _fail(422, "SLOT_NOT_IN_PLAN", f"柜位 {slot} 不在该 Plan 中")
    for b in bins:
        if any(str(c.get("cargo_id")) == cargo_id for c in (b.get("coords") or [])):
            _fail(409, "CARGO_ALREADY_PLACED",
                  f"{cargo_id} 已在柜 {int(b.get('slot', -1)) + 1}，如需换位请用移动操作")
    if cargo_id not in [str(i) for i in (target.get("unplaced") or [])]:
        _fail(409, "CARGO_NOT_UNPLACED", f"{cargo_id} 不在柜 {slot + 1} 的待装清单中")

    if rotated and not bool(pkg.get("can_rotate_90", True)):
        _fail(422, "ORIENTATION_NOT_ALLOWED", f"{cargo_id} 的规则不允许 90° 旋转")

    length = float(pkg["width_mm"] if rotated else pkg["length_mm"])
    width = float(pkg["length_mm"] if rotated else pkg["width_mm"])
    height = float(pkg["height_mm"])

    coord = {
        "cargo_id": cargo_id, "x": float(x), "y": float(y), "z": float(z),
        "length_mm": length, "width_mm": width, "height_mm": height,
        "rotated": bool(rotated),
        "tier": 0,
        "support_below": [],
        "mass_kg": _mass_of(pkg),
        "mass_basis": str(pkg.get("mass_basis") or pkg.get("weight_semantics") or "unlabelled"),
        "placed_by": "gate1_confirm_placement",
    }
    others = list(target.get("coords") or [])
    _attach(coord, others)

    edited = copy.deepcopy(snapshot)
    bin_row = next(b for b in edited["per_bin"] if int(b.get("slot", -1)) == slot)
    bin_row.setdefault("coords", []).append(coord)
    # 整柜重算：新落位的这件可能成为别的货物的新支撑（它也可能插在更低处），
    # 只给自己算一遍会留下过期的支撑图。
    recompute_supports(bin_row["coords"])
    # 未装池在全方案范围内共享：人工装柜里用户可以决定这件货去哪个柜，
    # 所以「未装」描述的是方案状态，不是某个柜的状态。只从目标柜移除会让
    # 同一件货在其它柜的 unplaced 里继续存在，落到校验器眼里就是「既装了又没装」。
    for b in edited["per_bin"]:
        b["unplaced"] = [i for i in (b.get("unplaced") or []) if str(i) != cargo_id]
        b["placed"] = len(b.get("coords") or [])
    edited["placed"] = sum(len(b.get("coords") or []) for b in edited["per_bin"])
    edited["unplaced"] = [i for i in (edited.get("unplaced") or []) if str(i) != cargo_id]
    return {"snapshot": edited, "coord": coord}


def locate_cargo(snapshot: dict[str, Any], cargo_id: str) -> dict[str, Any] | None:
    for b in snapshot.get("per_bin") or []:
        for c in (b.get("coords") or []):
            if str(c.get("cargo_id")) == cargo_id:
                return {"slot": int(b.get("slot", -1)), "coord": c}
    return None


def _coord_from_master(pkg: dict[str, Any], *, x: float, y: float, z: float,
                       rotated: bool, placed_by: str) -> dict[str, Any]:
    """Build one coordinate from the master row (dimensions/mass never trusted from input)."""
    length = float(pkg["width_mm"] if rotated else pkg["length_mm"])
    width = float(pkg["length_mm"] if rotated else pkg["width_mm"])
    return {
        "cargo_id": str(pkg.get("cargo_id") or pkg.get("package_id")),
        "x": float(x), "y": float(y), "z": float(z),
        "length_mm": length, "width_mm": width, "height_mm": float(pkg["height_mm"]),
        "rotated": bool(rotated),
        "tier": 0,
        "support_below": [],
        "mass_kg": _mass_of(pkg),
        "mass_basis": str(pkg.get("mass_basis") or pkg.get("weight_semantics") or "unlabelled"),
        "placed_by": placed_by,
    }


def _attach(coord: dict[str, Any], others: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive support_below / tier for ``coord`` against ``others`` in the same bin.

    V3.7.2：在 ID 列表之外，同时写入 `support_detail`（接触矩形、并集面积、
    覆盖比例、重心是否被撑住、最大无支撑跨度）。这样前端和报告能说清
    "被 A、B 两件联合撑住、覆盖 87%" 而不是只有一句"有支撑"。
    承压结论不在这个字段里，仍然只由 Validator 给。
    """
    analysis = analyze_support(coord, others)
    coord["support_below"] = list(analysis.support_ids)
    coord["support_detail"] = analysis.as_dict()
    if coord["support_below"]:
        tiers = {str(c.get("cargo_id")): int(c.get("tier") or 0) for c in others}
        coord["tier"] = 1 + max(tiers.get(sid, 0) for sid in coord["support_below"])
    else:
        coord["tier"] = 0
    return coord


def recompute_supports(coords: list[dict[str, Any]]) -> None:
    """按高度升序重算**整柜**的支撑与层级（原地修改）。

    为什么整柜重算而不是只算被编辑的那一件
    --------------------------------------
    一件货被移走或挪位，受影响的是压在它上面的整棵子树。只更新自己，
    上层货物会继续保留一个指向"已经挪走的 A"的 support_below，Validator
    随即报 SUPPORT_MISSING —— 那是误报，真正的问题是支撑图过期了。

    按 z 升序推导还有一个结构性好处：每条支撑边必然指向更低的货物，
    所以结果天然是有向无环图，不需要额外的防环处理。
    """
    ordered = sorted(coords, key=lambda c: (float(c.get("z") or 0), str(c.get("cargo_id") or "")))
    done: list[dict[str, Any]] = []
    tier_of: dict[str, int] = {}
    for c in ordered:
        cid = str(c.get("cargo_id") or "")
        analysis = analyze_support(c, done)
        c["support_below"] = list(analysis.support_ids)
        c["support_detail"] = analysis.as_dict()
        if c["support_below"]:
            c["tier"] = 1 + max(tier_of.get(s, 0) for s in c["support_below"])
        else:
            c["tier"] = 0
        tier_of[cid] = int(c["tier"])
        done.append(c)


def move_cargo(snapshot: dict[str, Any], *, cargo_id: str, to_slot: int,
               x: float, y: float, z: float, rotated: bool,
               from_slot: int | None = None) -> dict[str, Any]:
    """Relocate an ALREADY-PLACED cargo to a new pose, atomically.

    Why this is not ``apply_placement``
    -----------------------------------
    ``apply_placement`` is the first-placement path: it requires the cargo to be
    in the target bin's *unplaced* pool.  Reusing it for a move would mean
    "remove the old row, then place a new one" — two edits, so a failure in the
    middle could persist a plan with the cargo in NEITHER bin.

    This function edits ONE copy of the snapshot: the cargo is removed from its
    current bin and inserted into the target bin (or the same bin at a new pose)
    before anything is validated.  The caller validates the returned snapshot as
    a whole; either every change lands in one new DRAFT, or nothing is written.

    Cross-bin and same-bin moves share this path on purpose: the "cargo exists
    twice" and "cargo vanished" failure modes are precisely what a single
    snapshot edit cannot produce.
    """
    master = cargo_master(snapshot)
    pkg = next((row for row in master
                if str(row.get("cargo_id") or row.get("package_id")) == cargo_id), None)
    if pkg is None:
        _fail(422, "CARGO_NOT_IN_PLAN", f"{cargo_id} 不属于该 Plan 的货物清单")
    if not (pkg.get("length_mm") and pkg.get("width_mm") and pkg.get("height_mm")):
        _fail(422, "CARGO_MISSING_DIMENSION", f"{cargo_id} 缺少尺寸，禁止移动")
    if rotated and not bool(pkg.get("can_rotate_90", True)):
        _fail(422, "ORIENTATION_NOT_ALLOWED", f"{cargo_id} 的规则不允许 90° 旋转")

    current = locate_cargo(snapshot, cargo_id)
    if current is None:
        _fail(409, "CARGO_NOT_PLACED",
              f"{cargo_id} 当前不在任何柜内，首次落位请用 placements/confirm")
    if from_slot is not None and int(from_slot) != int(current["slot"]):
        _fail(409, "CARGO_SLOT_MISMATCH",
              f"{cargo_id} 实际在柜 {int(current['slot']) + 1}，与请求的柜 "
              f"{int(from_slot) + 1} 不一致",
              current_slot=int(current["slot"]), requested_slot=int(from_slot))

    bins = snapshot.get("per_bin") or []
    target = next((b for b in bins if int(b.get("slot", -1)) == int(to_slot)), None)
    if target is None:
        _fail(422, "SLOT_NOT_IN_PLAN", f"柜位 {to_slot} 不在该 Plan 中")

    edited = copy.deepcopy(snapshot)
    source_bin = next((b for b in edited["per_bin"]
                       if int(b.get("slot", -1)) == int(current["slot"])), None)
    if source_bin is None:
        _fail(422, "SLOT_NOT_IN_PLAN", "快照缺少货物当前所在柜位")
    source_bin["coords"] = [c for c in (source_bin.get("coords") or [])
                            if str(c.get("cargo_id")) != cargo_id]
    source_bin["placed"] = len(source_bin["coords"])

    dest_bin = next(b for b in edited["per_bin"] if int(b.get("slot", -1)) == int(to_slot))
    coord = _coord_from_master(pkg, x=x, y=y, z=z, rotated=rotated, placed_by="gate1r_move")
    _attach(coord, list(dest_bin.get("coords") or []))
    dest_bin.setdefault("coords", []).append(coord)
    # 源柜与目标柜都要整柜重算：
    #  · 目标柜：这件货可能撑起原本悬空的货；
    #  · 源柜：它可能正是上层货物的支撑，挪走后那些货的支撑图必须立刻失真
    #    并被 Validator 抓到——这正是"移动下层导致上层失去支撑"要被拒绝的机制。
    for b in (source_bin, dest_bin):
        recompute_supports(b["coords"])
    # 同 apply_placement：未装池是全方案共享的，移动要一次清干净。
    for b in edited["per_bin"]:
        b["unplaced"] = [i for i in (b.get("unplaced") or []) if str(i) != cargo_id]
        b["placed"] = len(b.get("coords") or [])

    edited["placed"] = sum(len(b.get("coords") or []) for b in edited["per_bin"])
    edited["unplaced"] = [i for i in (edited.get("unplaced") or []) if str(i) != cargo_id]
    return {"snapshot": edited, "coord": coord,
            "from_slot": int(current["slot"]), "to_slot": int(to_slot)}


def preview_placement(snapshot: dict[str, Any], *, cargo_id: str, slot: int,
                      x: float, y: float, z: float, rotated: bool) -> dict[str, Any]:
    """Non-writing preview: judge one candidate pose, return the verdict.

    Gate 1R §8.1 layer 2.  The 3D workbench needs a real verdict while the user
    drags, but it must not create versions on every mouse move.  This builds the
    candidate snapshot in memory and runs the same independent Validator — the
    answer is the one a confirm would get, and nothing is persisted.
    """
    if locate_cargo(snapshot, cargo_id) is not None:
        # Already placed: preview it as a move, so the caller gets the verdict
        # for the pose it is actually dragging to.
        edited = move_cargo(snapshot, cargo_id=cargo_id, to_slot=slot,
                            x=x, y=y, z=z, rotated=rotated)
        coord = edited["coord"]
    else:
        result = apply_placement(snapshot, cargo_id=cargo_id, slot=slot,
                                 x=x, y=y, z=z, rotated=rotated)
        edited, coord = result, result["coord"]
    verdict = validate_snapshot(edited["snapshot"])
    return {"verdict": verdict, "coord": coord,
            "legal": not (verdict["hard_error_codes"] or verdict["customer_error_codes"])}
