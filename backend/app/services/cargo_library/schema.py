"""Cargo type taxonomy, four-layer geometry declarations and capability states.

Design rules (from the P0 audit and the task book):
- Display / Collision / Support / Handling are four SEPARATE declarations.  A
  pretty cylinder on screen is never evidence that cylinder collision exists.
- Every type carries an explicit capability state.  The current production
  solver is AABB-only, so every non-box type is CONSERVATIVE_APPROX or
  UNSUPPORTED -- never EXACT.  We do not claim a capability we do not have.
- Orientation sets are discrete and validated; we never assume six-way
  rotation by default.
- No default "safe bearing" number is manufactured.  ``top_load_kg`` and
  friends have status CONFIRMED/ESTIMATED/UNKNOWN/NOT_APPLICABLE.
- Six types are data, not hard-coded branches in the UI: the frontend reads
  ``list_types()`` from the API.
"""

from __future__ import annotations

from copy import deepcopy

SCHEMA_VERSION = "cargo-lib-1.0"

# Capability states ---------------------------------------------------------
EXACT = "EXACT"                          # real geometry participates in solving
CONSERVATIVE_APPROX = "CONSERVATIVE_APPROX"  # safe outer envelope, not exact
UNSUPPORTED = "UNSUPPORTED"              # visually shown but cannot be solved

GEOMETRY_CAPABILITIES = {
    "BOX": EXACT,
    "CYLINDER": CONSERVATIVE_APPROX,
    "PALLET_COMPOSITE": CONSERVATIVE_APPROX,
    "CONSERVATIVE_ENVELOPE": CONSERVATIVE_APPROX,
    "BAR": CONSERVATIVE_APPROX,
    "MACHINE_BASE": CONSERVATIVE_APPROX,
    "MESH": UNSUPPORTED,
}

# Weight / capacity evidence states ----------------------------------------
CONFIRMED = "CONFIRMED"
ESTIMATED = "ESTIMATED"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "NOT_APPLICABLE"
WEIGHT_STATES = (CONFIRMED, ESTIMATED, UNKNOWN, NOT_APPLICABLE)

# Orientation policy vocabulary (kept aligned with residual3d/orientation.py)
ORIENTATION_POLICIES = (
    "fixed",            # only as declared
    "horizontal_90",    # rotate about vertical axis (swap L/W on the floor)
    "upright_4",        # four floor orientations, keep upright
    "side_allowed",     # side laying permitted
    "custom",           # explicit discrete set in ``allowed_orientations``
)


def _field(name, label, kind, unit=None, required=False, default=None,
           minimum=None, choices=None, help_text=None):
    """Declarative parameter-field descriptor consumed by the dynamic form."""
    d = {
        "name": name, "label": label, "kind": kind, "required": required,
        "default": default,
    }
    if unit is not None:
        d["unit"] = unit
    if minimum is not None:
        d["minimum"] = minimum
    if choices is not None:
        d["choices"] = list(choices)
    if help_text is not None:
        d["help"] = help_text
    return d


# ---------------------------------------------------------------------------
# Six cargo types.  Each is pure data.
# ---------------------------------------------------------------------------
def _box() -> dict:
    return {
        "type_id": "box",
        "name": "箱装货物",
        "name_en": "Boxed cargo",
        "category": "general",
        "applies_to": ["纸箱", "木箱", "普通包装箱", "工业包装箱", "封闭包装件"],
        "geometry": {
            "display_model": "BOX",
            "collision_model": "BOX",
            "support_model": "FULL_BOTTOM_FACE",
            "handling_model": ["NO_TILT", "OPTIONAL_NO_STACK", "OPTIONAL_NO_ROTATE"],
        },
        "capability": GEOMETRY_CAPABILITIES["BOX"],
        "capability_note": "长方体是生产求解器的原生模型，碰撞与支撑为精确 AABB 计算。",
        "parameters": [
            _field("length_mm", "长", "number", "mm", True, minimum=0),
            _field("width_mm", "宽", "number", "mm", True, minimum=0),
            _field("height_mm", "高", "number", "mm", True, minimum=0),
            _field("gross_weight_kg", "单件毛重", "number", "kg", False, minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="horizontal_90"),
            _field("stackable", "可叠放", "bool", default=True),
            _field("max_stack_layers", "最大叠层", "integer", "层", minimum=1),
            _field("top_load_kg", "最大上方承重", "number", "kg", minimum=0,
                   help_text="留空表示未知，不得当作无限承载。"),
            _field("top_load_status", "承重证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
            _field("min_support_ratio", "最小支撑面积比例", "number", minimum=0,
                   help_text="0..1，留空表示未知。"),
            _field("group_id", "货物分组", "string"),
            _field("priority", "装载优先级", "integer", default=0),
        ],
        "default_constraints": {
            "orientation_policy": "horizontal_90",
            "stackable": True,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#4C8BF5", "shape": "box"},
    }


def _drum() -> dict:
    return {
        "type_id": "drum",
        "name": "桶装货物",
        "name_en": "Drum cargo",
        "category": "industrial",
        "applies_to": ["铁桶", "塑料桶", "化工桶", "油桶", "圆柱形工业容器"],
        "geometry": {
            "display_model": "CYLINDER",
            "collision_model": "BOX",  # current solver only has AABB -> envelope
            "support_model": "CIRCLE_FOOTPRINT",
            "handling_model": ["UPRIGHT_ONLY_OPTION", "ANTI_ROLL", "ANTI_SLIP", "WEDGE_REQUIRED"],
        },
        "capability": GEOMETRY_CAPABILITIES["CYLINDER"],
        "capability_note": (
            "当前求解器无圆柱碰撞；以直径×直径×高的外接长方体参与计算（保守近似），"
            "圆-圆/圆-箱精确碰撞尚未实现，禁止标记为 EXACT。"
        ),
        "parameters": [
            _field("diameter_mm", "直径", "number", "mm", True, minimum=0),
            _field("height_mm", "高", "number", "mm", True, minimum=0),
            _field("gross_weight_kg", "单件毛重", "number", "kg", minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("upright_only", "只允许立放", "bool", default=True,
                   help_text="卧放需显式关闭并指定姿态。"),
            _field("allow_side_lay", "允许卧放", "bool", default=False),
            _field("allow_upside_down", "允许倒置", "bool", default=False),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="fixed"),
            _field("stackable", "允许上下叠放", "bool", default=False),
            _field("max_stack_layers", "最大叠层", "integer", "层", minimum=1),
            _field("top_load_kg", "最大承压", "number", "kg", minimum=0),
            _field("top_load_status", "承压证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
            _field("anti_roll_required", "需要防滚", "bool", default=True),
            _field("anti_slip_mat_required", "需要防滑垫", "bool", default=False),
            _field("wedge_required", "需要木楔固定", "bool", default=False),
            _field("bottom_support_radius_mm", "底部有效支撑半径", "number", "mm", minimum=0),
        ],
        "default_constraints": {
            "upright_only": True,
            "stackable": False,
            "anti_roll_required": True,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#E8912D", "shape": "cylinder"},
    }


def _pallet() -> dict:
    return {
        "type_id": "pallet",
        "name": "托盘货物",
        "name_en": "Palletised cargo",
        "category": "unitload",
        "applies_to": ["木托盘", "塑料托盘", "托盘箱", "打托纸箱", "打托机械配件"],
        "geometry": {
            "display_model": "PALLET_COMPOSITE",
            "collision_model": "BOX",
            "support_model": "PALLET_BOTTOM",
            "handling_model": ["FORKLIFT_POCKETS", "OVERHANG_LIMIT", "STACK_LIMIT"],
        },
        "capability": GEOMETRY_CAPABILITIES["PALLET_COMPOSITE"],
        "capability_note": (
            "托盘底座+上部货物以整体外接包络参与求解；叉孔、局部悬空与托盘底板承压"
            "尚未进入碰撞计算，标记为保守近似。"
        ),
        "parameters": [
            _field("pallet_length_mm", "托盘长", "number", "mm", True, minimum=0),
            _field("pallet_width_mm", "托盘宽", "number", "mm", True, minimum=0),
            _field("pallet_height_mm", "托盘高", "number", "mm", True, minimum=0),
            _field("load_length_mm", "上货长", "number", "mm", minimum=0),
            _field("load_width_mm", "上货宽", "number", "mm", minimum=0),
            _field("load_height_mm", "上货高", "number", "mm", minimum=0),
            _field("load_overhang_mm", "上货超出托盘边缘", "number", "mm", minimum=0, default=0),
            _field("pallet_weight_kg", "托盘自重", "number", "kg", minimum=0),
            _field("load_weight_kg", "上货重量", "number", "kg", minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="horizontal_90"),
            _field("stackable", "允许托盘叠放", "bool", default=False),
            _field("max_stack_layers", "最大叠层", "integer", "层", minimum=1),
            _field("pallet_top_load_kg", "托盘最大承重", "number", "kg", minimum=0),
            _field("load_top_load_kg", "上货最大承压", "number", "kg", minimum=0),
            _field("top_load_status", "承重证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
            _field("fork_pocket_height_mm", "叉车孔高度", "number", "mm", minimum=0),
            _field("support_type", "底部支撑方式", "string"),
        ],
        "default_constraints": {
            "orientation_policy": "horizontal_90",
            "stackable": False,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#8B6F47", "shape": "pallet"},
        # derived overall envelope: pallet + load, used by the adapter
        "envelope_rule": {
            "length_mm": "pallet_length_mm",
            "width_mm": "pallet_width_mm",
            "height_mm": "pallet_height_mm + load_height_mm",
            "gross_weight_kg": "pallet_weight_kg + load_weight_kg",
        },
    }


def _casting() -> dict:
    return {
        "type_id": "casting",
        "name": "铸件货物",
        "name_en": "Cast / irregular cargo",
        "category": "industrial",
        "applies_to": ["铸铁件", "铸钢件", "机械铸件", "异形金属件", "重型工业零部件"],
        "geometry": {
            "display_model": "CONSERVATIVE_ENVELOPE",
            "collision_model": "BOX",
            "support_model": "CUSTOM_SUPPORT_POINTS",
            "handling_model": ["NO_TILT_DIRECTIONS", "DUNNAGE_REQUIRED", "NO_CONTACT_ZONES"],
        },
        "capability": GEOMETRY_CAPABILITIES["CONSERVATIVE_ENVELOPE"],
        "capability_note": (
            "无真实网格/凸包碰撞；用三维外廓包络 + 自定义支撑点做保守判断。"
            "缺少实际形状资料时禁止判定可安全叠放，必须标记近似。"
        ),
        "parameters": [
            _field("length_mm", "外廓长", "number", "mm", True, minimum=0),
            _field("width_mm", "外廓宽", "number", "mm", True, minimum=0),
            _field("height_mm", "外廓高", "number", "mm", True, minimum=0),
            _field("gross_weight_kg", "单件毛重", "number", "kg", minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("support_points", "底部支撑点（相对坐标）", "points", "mm",
                   help_text="形如 [{x,y}]，用于计算支撑多边形与有效支撑面积。"),
            _field("support_area_mm2", "实际支撑面积", "number", "mm2", minimum=0),
            _field("center_of_gravity", "重心相对坐标", "point", "mm",
                   help_text="形如 {x,y,z}；未知则留空，不得假设几何中心即重心。"),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="fixed"),
            _field("forbidden_tilt_directions", "禁止倾斜方向", "string"),
            _field("stackable", "允许叠放", "bool", default=False),
            _field("top_load_kg", "最大上方承重", "number", "kg", minimum=0),
            _field("top_load_status", "承重证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
            _field("dunnage_required", "需要垫木/支架", "bool", default=True),
            _field("contact_forbidden_zones", "禁止接触区域", "string"),
        ],
        "default_constraints": {
            "orientation_policy": "fixed",
            "stackable": False,
            "dunnage_required": True,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#6E7B8B", "shape": "irregular"},
    }


def _bar() -> dict:
    return {
        "type_id": "bar",
        "name": "长条型货物",
        "name_en": "Long / bar cargo",
        "category": "industrial",
        "applies_to": ["钢管", "铝型材", "钢型材", "木方", "长轴", "管材捆", "长条机械部件"],
        "geometry": {
            "display_model": "BAR",
            "collision_model": "BOX",
            "support_model": "MULTI_POINT_LINE",
            "handling_model": ["DIRECTION_LIMIT", "DUNNAGE_REQUIRED", "LASHING_REQUIRED"],
        },
        "capability": GEOMETRY_CAPABILITIES["BAR"],
        "capability_note": (
            "长条以包络长方体参与求解；交错摆放、多点支撑与垫木位置约束尚未进入碰撞计算，"
            "标记为保守近似。"
        ),
        "parameters": [
            _field("length_mm", "长度", "number", "mm", True, minimum=0),
            _field("section_shape", "截面形状", "enum",
                   choices=["rectangle", "circle", "other"], default="rectangle"),
            _field("section_width_mm", "截面宽/直径", "number", "mm", True, minimum=0),
            _field("section_height_mm", "截面高", "number", "mm", minimum=0),
            _field("gross_weight_kg", "单件毛重", "number", "kg", minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="fixed"),
            _field("allow_stagger", "允许交错摆放", "bool", default=False),
            _field("support_point_count", "支撑点数量", "integer", minimum=1),
            _field("support_spacing_mm", "支撑间距", "number", "mm", minimum=0),
            _field("dunnage_required", "需要垫木", "bool", default=True),
            _field("lashing_required", "需要绑扎", "bool", default=True),
            _field("stackable", "允许叠放", "bool", default=False),
            _field("max_stack_layers", "最大叠层", "integer", "层", minimum=1),
            _field("top_load_kg", "最大承压", "number", "kg", minimum=0),
            _field("top_load_status", "承压证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
        ],
        "default_constraints": {
            "orientation_policy": "fixed",
            "stackable": False,
            "dunnage_required": True,
            "lashing_required": True,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#3FA796", "shape": "bar"},
    }


def _machine() -> dict:
    return {
        "type_id": "machine",
        "name": "机械设备及底座货物",
        "name_en": "Machine & base cargo",
        "category": "industrial",
        "applies_to": ["机床", "工业设备", "发动机", "机械组件", "钢制底座设备"],
        "geometry": {
            "display_model": "MACHINE_BASE",
            "collision_model": "BOX",
            "support_model": "BASE_FOOTPRINT",
            "handling_model": ["LIFTING_POINTS", "FORKLIFT_POSITION", "FIXING_REQUIRED", "NO_STACK"],
        },
        "capability": GEOMETRY_CAPABILITIES["MACHINE_BASE"],
        "capability_note": (
            "设备外廓+底座以包络体参与求解；重心、吊装点、叉车位置与倾覆风险仅作数据记录与"
            "保守提示，未进入精确物理验证。"
        ),
        "parameters": [
            _field("length_mm", "整体长", "number", "mm", True, minimum=0),
            _field("width_mm", "整体宽", "number", "mm", True, minimum=0),
            _field("height_mm", "整体高", "number", "mm", True, minimum=0),
            _field("base_length_mm", "底座长", "number", "mm", minimum=0),
            _field("base_width_mm", "底座宽", "number", "mm", minimum=0),
            _field("gross_weight_kg", "毛重", "number", "kg", minimum=0),
            _field("quantity", "数量", "integer", "件", True, default=1, minimum=1),
            _field("center_of_gravity", "重心相对坐标", "point", "mm"),
            _field("orientation_policy", "姿态策略", "enum", choices=ORIENTATION_POLICIES,
                   default="fixed"),
            _field("forbidden_tilt_directions", "禁止倾斜方向", "string"),
            _field("lifting_points", "吊装点", "points", "mm"),
            _field("forklift_position", "叉车作业位置", "string"),
            _field("stackable", "允许堆叠", "bool", default=False),
            _field("top_load_kg", "最大承压", "number", "kg", minimum=0),
            _field("top_load_status", "承压证据状态", "enum", choices=WEIGHT_STATES,
                   default="UNKNOWN"),
            _field("fixing_required", "需要特殊固定", "bool", default=True),
        ],
        "default_constraints": {
            "orientation_policy": "fixed",
            "stackable": False,
            "fixing_required": True,
            "top_load_status": "UNKNOWN",
        },
        "rendering": {"color": "#B0529B", "shape": "machine"},
    }


CARGO_TYPES = {
    t["type_id"]: t
    for t in (_box(), _drum(), _pallet(), _casting(), _bar(), _machine())
}


def list_types() -> list[dict]:
    """Frontend-facing list: no Python internals, safe to JSON-serialise."""
    return [
        {
            "type_id": t["type_id"], "name": t["name"], "name_en": t["name_en"],
            "category": t["category"], "applies_to": list(t["applies_to"]),
            "geometry": deepcopy(t["geometry"]),
            "capability": t["capability"], "capability_note": t["capability_note"],
            "parameters": deepcopy(t["parameters"]),
            "default_constraints": deepcopy(t["default_constraints"]),
            "rendering": deepcopy(t["rendering"]),
        }
        for t in CARGO_TYPES.values()
    ]


def get_type(type_id: str) -> dict | None:
    t = CARGO_TYPES.get(str(type_id or "").lower())
    return deepcopy(t) if t else None


def capability_of(type_id: str) -> str:
    t = CARGO_TYPES.get(str(type_id or "").lower())
    return t["capability"] if t else UNSUPPORTED


# ---------------------------------------------------------------------------
# Validation -- declarative, no silent coercion, no invented defaults.
# ---------------------------------------------------------------------------
def validate_instance(type_id: str, values: dict) -> dict:
    """Validate a typed cargo instance against its schema.

    Returns ``{"valid": bool, "errors": [...], "warnings": [...], "capability": str,
    "envelope": {...} | None}``.  It does NOT mutate the caller's values and
    never fills an unknown safety number with a guessed one.
    """
    t = CARGO_TYPES.get(str(type_id or "").lower())
    errors: list[dict] = []
    warnings: list[dict] = []
    if t is None:
        return {
            "valid": False,
            "errors": [{"code": "UNKNOWN_CARGO_TYPE", "message": f"未知货物类型：{type_id}"}],
            "warnings": [], "capability": UNSUPPORTED, "envelope": None,
        }

    values = values or {}
    for f in t["parameters"]:
        name = f["name"]
        present = name in values and values.get(name) not in (None, "")
        if f["required"] and not present:
            errors.append({"code": "MISSING_FIELD", "field": name,
                           "message": f"缺少必填参数：{f['label']}（{name}）"})
            continue
        if not present:
            continue
        raw = values[name]
        if f["kind"] in ("number", "integer"):
            try:
                num = float(raw)
            except (TypeError, ValueError):
                errors.append({"code": "INVALID_NUMBER", "field": name,
                               "message": f"{f['label']} 必须是数字"})
                continue
            if f.get("minimum") is not None and num < f["minimum"]:
                errors.append({"code": "BELOW_MINIMUM", "field": name,
                               "message": f"{f['label']} 不得小于 {f['minimum']}"})
            if f["kind"] == "integer" and num != int(num):
                errors.append({"code": "NOT_INTEGER", "field": name,
                               "message": f"{f['label']} 必须是整数"})
        if f.get("choices") and str(raw) not in f["choices"]:
            errors.append({"code": "INVALID_CHOICE", "field": name,
                           "message": f"{f['label']} 必须是 {', '.join(f['choices'])} 之一"})

    # Safety evidence: unknown bearing must be surfaced, never treated as 0/infinite.
    status = values.get("top_load_status")
    if status in (None, "", "UNKNOWN") and (
        values.get("stackable") is True
    ):
        warnings.append({
            "code": "TOP_LOAD_UNVERIFIED",
            "message": "标记为可叠放但承重证据状态为 UNKNOWN；不得当作无限承载，需人工确认。",
        })
    if capability_of(t["type_id"]) == CONSERVATIVE_APPROX:
        warnings.append({
            "code": "CONSERVATIVE_GEOMETRY",
            "message": t["capability_note"],
        })

    envelope = _envelope_for(t, values) if not errors else None
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "capability": t["capability"],
        "envelope": envelope,
    }


def _num(values, key, default=0.0) -> float:
    try:
        return float(values.get(key)) if values.get(key) not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _envelope_for(t: dict, values: dict) -> dict | None:
    """Conservative outer envelope (mm) for the AABB-only solver.

    This is deliberately a *bounding box*.  The capability state on the type
    tells callers it is an approximation for every non-box shape.
    """
    tid = t["type_id"]
    if tid == "box":
        L, W, H = _num(values, "length_mm"), _num(values, "width_mm"), _num(values, "height_mm")
    elif tid == "drum":
        d = _num(values, "diameter_mm")
        L = W = d
        H = _num(values, "height_mm")
    elif tid == "pallet":
        L = _num(values, "pallet_length_mm")
        W = _num(values, "pallet_width_mm")
        H = _num(values, "pallet_height_mm") + _num(values, "load_height_mm")
    elif tid == "casting":
        L, W, H = _num(values, "length_mm"), _num(values, "width_mm"), _num(values, "height_mm")
    elif tid == "bar":
        L = _num(values, "length_mm")
        W = _num(values, "section_width_mm")
        H = _num(values, "section_height_mm") or W
    elif tid == "machine":
        L, W, H = _num(values, "length_mm"), _num(values, "width_mm"), _num(values, "height_mm")
    else:
        return None
    if min(L, W, H) <= 0:
        return None
    return {
        "length_mm": round(L, 3),
        "width_mm": round(W, 3),
        "height_mm": round(H, 3),
        "volume_m3": round(L * W * H / 1e9, 6),
        "model": "CONSERVATIVE_AABB",
        "exact": t["capability"] == EXACT,
    }
