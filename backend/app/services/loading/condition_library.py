"""The loading condition library: named, versioned, typed packing requirements.

Why this module exists separately from ``customer_rules``
--------------------------------------------------------
``customer_rules`` answers "what does *this customer* require", evaluated per
package, and its output is a set of per-package ``PackingConstraints``.  A
condition answers "what did the operator ask for *this run*", and it can be
pairwise (may these two pieces stack?) or global (how compact is this layout?).
Folding the second into the first would mean inventing rule rows for things that
are not rules about a package.

So this is a *compilation* layer, not a second rule engine.  Every condition
ends up as either a parameter the solver already understands or a structured
field a solver phase will read.  Nothing here evaluates a condition itself, and
nothing here is allowed to become an alternative DSL: the moment a condition
needs a predicate over fields, it is a customer rule and belongs in
``customer_rules``.

Three types, and the difference is not cosmetic
-----------------------------------------------
* ``HARD``       the solver may not trade it away.  If it cannot be met the run
                 reports a result that says so; it never quietly becomes a
                 preference.
* ``OBJECTIVE``  influences ranking only.  It can never make an otherwise legal
                 plan illegal, and a plan that scores worse on it is still valid.
* ``PREFERENCE`` influences ranking and may be reported as unmet, with the
                 pieces it failed on.

``same_size_stacking`` is the awkward one: it is a preference in ``prefer`` mode
and a hard constraint in ``only`` mode.  That is modelled by ``type_overrides``
rather than by shipping two condition ids, because an operator should not have to
choose between two entries that describe one idea.

Unknown is not "off"
--------------------
Every failure mode raises instead of being ignored.  A misspelt parameter, a
condition that exists but has no solver yet, two entries for the same condition,
a scope pointing at a container that is not in the run -- all of them are errors
listed together, because a front end that silently drops one of them produces a
plan the operator did not ask for.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .n_layer import STRATEGY_CODE as N_LAYER_STRATEGY

# ---------------------------------------------------------------- vocabulary
HARD = "HARD"
OBJECTIVE = "OBJECTIVE"
PREFERENCE = "PREFERENCE"
CONDITION_TYPES = (HARD, OBJECTIVE, PREFERENCE)

CATEGORY_STACKING = "STACKING"
CATEGORY_ARRANGEMENT = "ARRANGEMENT"
CATEGORY_ROTATION = "ROTATION"
CATEGORY_SPACE = "SPACE"
CATEGORY_WEIGHT = "WEIGHT"
CATEGORIES = (
    CATEGORY_STACKING, CATEGORY_ARRANGEMENT, CATEGORY_ROTATION,
    CATEGORY_SPACE, CATEGORY_WEIGHT,
)
CATEGORY_LABELS = {
    CATEGORY_STACKING: "叠放条件",
    CATEGORY_ARRANGEMENT: "排列条件",
    CATEGORY_ROTATION: "旋转与方向",
    CATEGORY_SPACE: "空间与操作",
    CATEGORY_WEIGHT: "重量与平衡",
}

SCOPE_CONTAINER = "PER_CONTAINER"

#: Stable machine codes.  The UI shows prose; tests and exports assert on these.
E_UNKNOWN_CONDITION = "UNKNOWN_CONDITION"
E_NOT_IMPLEMENTED = "CONDITION_NOT_IMPLEMENTED"
E_DUPLICATE = "DUPLICATE_CONDITION"
E_UNKNOWN_PARAMETER = "UNKNOWN_PARAMETER"
E_INVALID_PARAMETER = "INVALID_PARAMETER"
E_UNKNOWN_SCOPE = "UNKNOWN_SCOPE_TARGET"
E_DISABLED = "CONDITION_DISABLED"
E_BAD_SHAPE = "INVALID_CONDITION_PAYLOAD"


class ConditionError(ValueError):
    """Structural problem with one condition entry, carrying a machine code."""

    def __init__(self, code: str, message: str, *, condition_id: str | None = None,
                 parameter: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.condition_id = condition_id
        self.parameter = parameter

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "condition_id": self.condition_id,
            "parameter": self.parameter,
        }


# ---------------------------------------------------------------- definitions
@dataclass(frozen=True)
class ParameterSpec:
    key: str
    kind: str                      # "enum" | "int" | "number" | "bool"
    label: str
    default: Any
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    help: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key, "kind": self.kind, "label": self.label,
            "default": self.default, "choices": list(self.choices),
            "minimum": self.minimum, "maximum": self.maximum, "help": self.help,
        }

    def coerce(self, value: Any, condition_id: str) -> Any:
        """Validate one parameter value, or raise with a reason."""
        if self.kind == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.lower() in ("true", "false"):
                return value.lower() == "true"
            raise ConditionError(
                E_INVALID_PARAMETER,
                f"参数 {self.label}（{self.key}）必须是布尔值，收到 {value!r}",
                condition_id=condition_id, parameter=self.key)
        if self.kind == "enum":
            text = str(value)
            if text not in self.choices:
                raise ConditionError(
                    E_INVALID_PARAMETER,
                    f"参数 {self.label}（{self.key}）只能是 {' / '.join(self.choices)}，收到 {text!r}",
                    condition_id=condition_id, parameter=self.key)
            return text
        if self.kind in ("int", "number"):
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ConditionError(
                    E_INVALID_PARAMETER,
                    f"参数 {self.label}（{self.key}）必须是数字，收到 {value!r}",
                    condition_id=condition_id, parameter=self.key) from exc
            if self.kind == "int" and abs(number - round(number)) > 1e-9:
                raise ConditionError(
                    E_INVALID_PARAMETER,
                    f"参数 {self.label}（{self.key}）必须是整数，收到 {value!r}",
                    condition_id=condition_id, parameter=self.key)
            if self.minimum is not None and number < self.minimum - 1e-9:
                raise ConditionError(
                    E_INVALID_PARAMETER,
                    f"参数 {self.label}（{self.key}）不得小于 {self.minimum:g}，收到 {number:g}",
                    condition_id=condition_id, parameter=self.key)
            if self.maximum is not None and number > self.maximum + 1e-9:
                raise ConditionError(
                    E_INVALID_PARAMETER,
                    f"参数 {self.label}（{self.key}）不得大于 {self.maximum:g}，收到 {number:g}",
                    condition_id=condition_id, parameter=self.key)
            return int(round(number)) if self.kind == "int" else number
        raise ConditionError(
            E_INVALID_PARAMETER, f"参数 {self.key} 的类型 {self.kind} 未定义",
            condition_id=condition_id, parameter=self.key)


@dataclass(frozen=True)
class ConditionDefinition:
    condition_id: str
    name: str
    version: str
    category: str
    condition_type: str
    description: str
    parameters: tuple[ParameterSpec, ...] = ()
    scope: str = SCOPE_CONTAINER
    #: ``(parameter, value, type)``: a parameter can promote the whole condition
    #: to a stricter type.  ``only`` is a wall; ``prefer`` is a wish.
    type_overrides: tuple[tuple[str, str, str], ...] = ()
    #: Where the compiled value is consumed.  Documentation for the reader, and
    #: the thing that makes "declared but not wired" visible in one grep.
    solver_handler: str = ""
    validator_handler: str | None = None
    #: Machine-readable statement of what this condition cannot be combined with.
    #: Empty means "no known conflict", not "no conflict was checked".
    conflict_rules: tuple[dict, ...] = ()
    implemented: bool = True
    enabled: bool = True
    notes: str = ""

    def effective_type(self, parameters: dict | None) -> str:
        values = parameters or {}
        for key, value, promoted in self.type_overrides:
            if str(values.get(key)) == value:
                return promoted
        return self.condition_type

    def normalise_parameters(self, raw: dict | None) -> dict:
        raw = raw or {}
        if not isinstance(raw, dict):
            raise ConditionError(
                E_BAD_SHAPE, "conditions[].parameters 必须是对象",
                condition_id=self.condition_id)
        known = {spec.key: spec for spec in self.parameters}
        unknown = [key for key in raw if key not in known]
        if unknown:
            # A typo that is silently dropped is a setting the operator believes
            # in and the solver never saw.
            raise ConditionError(
                E_UNKNOWN_PARAMETER,
                f"条件「{self.name}」不认识参数 {', '.join(sorted(unknown))}；"
                f"可用参数：{', '.join(sorted(known)) or '无'}",
                condition_id=self.condition_id)
        return {
            spec.key: spec.coerce(raw.get(spec.key, spec.default), self.condition_id)
            for spec in self.parameters
        }

    def to_dict(self) -> dict:
        return {
            "condition_id": self.condition_id,
            "name": self.name,
            "version": self.version,
            "category": self.category,
            "category_label": CATEGORY_LABELS.get(self.category, self.category),
            "condition_type": self.condition_type,
            "description": self.description,
            "parameters": [spec.to_dict() for spec in self.parameters],
            "scope": self.scope,
            "solver_handler": self.solver_handler,
            "validator_handler": self.validator_handler,
            "conflict_rules": [dict(rule) for rule in self.conflict_rules],
            "implemented": self.implemented,
            "enabled": self.enabled,
            "notes": self.notes,
        }


def _same_size() -> ConditionDefinition:
    return ConditionDefinition(
        condition_id="same_size_stacking",
        name="同尺寸叠放",
        version="1.0",
        category=CATEGORY_STACKING,
        condition_type=PREFERENCE,
        description=(
            "尺寸相同的包装件优先上下叠放在一起。尺寸按允许的底面 90° 旋转比较："
            "1000×800×600 与 800×1000×600 视为同尺寸，1000×800×600 与 1000×800×800 则不是。"
        ),
        parameters=(
            ParameterSpec(
                "mode", "enum", "模式", "prefer",
                choices=("prefer", "only"),
                help="prefer：尽量同尺寸叠放，装不下允许混尺寸；only：不同尺寸不得叠放"),
            ParameterSpec(
                "tolerance_mm", "int", "尺寸容差（mm）", 0,
                minimum=0, maximum=500,
                help="长宽各自的允许误差；0 表示必须完全一致"),
            ParameterSpec(
                "compare_orientation", "bool", "底面旋转视为同尺寸", True,
                help="开启时长宽互换仍算同尺寸；高度方向永远不会被旋转后比较"),
        ),
        type_overrides=(("mode", "only", HARD),),
        solver_handler="n_layer.LayerConfig.same_size_stacking; _can_stack_on -> SAME_SIZE_MISMATCH",
        validator_handler="validator.validate -> SAME_SIZE_ONLY_VIOLATED",
        conflict_rules=({
            "code": "SAME_SIZE_ONLY_VS_CUSTOMER_GROUP_RULE",
            "message": "「仅允许同尺寸叠放」与客户规则允许的跨组叠放冲突时，客户硬规则优先，"
                       "冲突会在结果中列出而不是自动取舍",
            "with": "customer_rule:stack_compatibility",
        },),
        implemented=True,
        notes=(
            "两种模式都必须继续通过层数、承重、支撑面积与限高校验；"
            "同尺寸只决定「谁可以和谁叠」，不决定「能不能叠」。"
        ),
    )


def _dense() -> ConditionDefinition:
    return ConditionDefinition(
        condition_id="dense_arrangement",
        name="密集排列",
        version="1.0",
        category=CATEGORY_ARRANGEMENT,
        condition_type=OBJECTIVE,
        description=(
            "在满足全部硬约束的前提下，优先减少底面空白与空间碎片，"
            "让货垛在柜内更紧凑、剩余空间更成块。"
        ),
        parameters=(),
        solver_handler="n_layer.LayerConfig.dense_arrangement; _layout_score(dense=True)",
        validator_handler=None,
        implemented=True,
        notes=(
            "启发式优化，不声称全局最优；不改变承重、支撑、限高与载重约束。"
            "货物总体积固定，因此评分看底面占用、包络区域与碎片，而不是体积利用率。"
        ),
    )


def _same_item() -> ConditionDefinition:
    return ConditionDefinition(
        condition_id="group_same_item",
        name="相同品名集中排列",
        version="0.1",
        category=CATEGORY_ARRANGEMENT,
        condition_type=PREFERENCE,
        description="品名相同的包装件尽量摆在相邻区域，便于清点与卸货。",
        solver_handler="",
        validator_handler=None,
        implemented=False,
        notes="尚未接入求解：当前排布不读取品名，只读取尺寸与重量。",
    )


def _door_reserve() -> ConditionDefinition:
    return ConditionDefinition(
        condition_id="reserve_door_area",
        name="柜门预留空间",
        version="0.1",
        category=CATEGORY_SPACE,
        condition_type=HARD,
        description="在柜门侧预留一段不得占用的空间，便于开门与卸货。",
        parameters=(
            ParameterSpec(
                "depth_mm", "int", "预留进深（mm）", 500,
                minimum=50, maximum=3000,
                help="从柜门内侧算起的禁止堆放深度"),
        ),
        solver_handler="",
        validator_handler=None,
        implemented=False,
        notes="尚未接入求解：现有单侧策略会占用柜门侧，两者叠加会互相挤压，需一并设计。",
    )


DEFINITIONS: dict[str, ConditionDefinition] = {
    definition.condition_id: definition
    for definition in (_same_size(), _dense(), _same_item(), _door_reserve())
}


def catalogue(*, implemented_only: bool = False) -> list[dict]:
    """Every condition the library knows, implemented or not.

    Unimplemented entries are returned on purpose: the front end has to be able
    to show them greyed out with a reason, which is a different thing from
    hiding them and letting the operator wonder.
    """
    items = [definition.to_dict() for definition in DEFINITIONS.values()]
    if implemented_only:
        items = [item for item in items if item["implemented"]]
    items.sort(key=lambda item: (
        0 if item["implemented"] else 1,
        CATEGORIES.index(item["category"]) if item["category"] in CATEGORIES else 99,
        item["condition_id"],
    ))
    return items


def get_definition(condition_id: str) -> ConditionDefinition:
    try:
        return DEFINITIONS[str(condition_id)]
    except KeyError as exc:
        raise ConditionError(
            E_UNKNOWN_CONDITION,
            f"未知装载条件：{condition_id}；本次不会忽略它，请检查条件编号",
            condition_id=str(condition_id)) from exc


# ------------------------------------------------------------------ compiled
@dataclass(frozen=True)
class AppliedCondition:
    condition_id: str
    name: str
    version: str
    category: str
    condition_type: str
    parameters: dict
    #: Container labels (``C1``/``C2``) this condition applies to.  ``None``
    #: means every slot in the run.
    applies_to: tuple[str, ...] | None = None

    def to_dict(self) -> dict:
        return {
            "condition_id": self.condition_id,
            "name": self.name,
            "version": self.version,
            "category": self.category,
            "category_label": CATEGORY_LABELS.get(self.category, self.category),
            "condition_type": self.condition_type,
            "parameters": dict(self.parameters),
            "applies_to": list(self.applies_to) if self.applies_to is not None else None,
            "applies_to_all": self.applies_to is None,
        }

    def applies_to_slot(self, label: str | None) -> bool:
        if self.applies_to is None:
            return True
        return str(label or "") in self.applies_to


@dataclass
class ConditionSet:
    applied: list[AppliedCondition] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    # -------------------------------------------------------------- accessors
    def get(self, condition_id: str) -> AppliedCondition | None:
        for item in self.applied:
            if item.condition_id == condition_id:
                return item
        return None

    def has(self, condition_id: str) -> bool:
        return self.get(condition_id) is not None

    def of_type(self, condition_type: str) -> list[AppliedCondition]:
        return [item for item in self.applied if item.condition_type == condition_type]

    @property
    def hard_ids(self) -> list[str]:
        return [item.condition_id for item in self.of_type(HARD)]

    def for_slot(self, label: str | None) -> "ConditionSet":
        """The subset that applies to one container.

        Returning a new ConditionSet (rather than filtering at each call site)
        keeps the compiled strategy for C1 independent of C2, which is the whole
        point of per-slot conditions.
        """
        chosen = [item for item in self.applied if item.applies_to_slot(label)]
        return ConditionSet(applied=chosen, conflicts=list(self.conflicts),
                            warnings=list(self.warnings))

    # ---------------------------------------------------------------- compile
    def to_strategy_options(self, label: str | None = None) -> dict:
        """The solver-facing form.

        Keys are deliberately the ones a solver phase reads, not a mirror of the
        library.  ``same_size`` is a structured block because the solver needs
        mode, tolerance and orientation separately; the legacy string
        ``same_size_stacking`` is written as well so a caller that predates the
        block keeps working.
        """
        subset = self.for_slot(label) if label is not None else self
        options: dict[str, Any] = {}

        same = subset.get("same_size_stacking")
        if same:
            parameters = same.parameters
            # The library's enum says ``prefer``; the solver's vocabulary says
            # ``preferred``.  Translating here -- the one place the two
            # vocabularies meet -- is what keeps ``prefer`` from reaching a
            # solver that only knows ``preferred`` and rejecting a valid choice
            # as an undefined mode.  ``mode`` in the block therefore speaks the
            # solver's language, not the panel's.
            mode = "only" if parameters.get("mode") == "only" else "preferred"
            options["same_size"] = {
                "mode": mode,
                "tolerance_mm": parameters.get("tolerance_mm", 0),
                "compare_orientation": parameters.get("compare_orientation", True),
            }
            options["same_size_stacking"] = mode

        if subset.has("dense_arrangement"):
            options["dense_arrangement"] = True

        # The echo the plan carries back: what the operator actually enabled.
        # Without it a reader cannot tell "no condition" from "condition lost".
        options["conditions"] = [item.to_dict() for item in subset.applied]
        return options

    def to_dict(self) -> dict:
        return {
            "applied": [item.to_dict() for item in self.applied],
            "conflicts": [dict(item) for item in self.conflicts],
            "warnings": list(self.warnings),
            "count": len(self.applied),
            "hard_count": len(self.of_type(HARD)),
            "objective_count": len(self.of_type(OBJECTIVE)),
            "preference_count": len(self.of_type(PREFERENCE)),
        }

    def summary_text(self) -> str:
        if not self.applied:
            return "未启用附加条件"
        names = "、".join(item.name for item in self.applied)
        return f"已启用 {len(self.applied)} 项：{names}"


# ------------------------------------------------------------------ normalise
def normalise(raw: Iterable[dict] | None, *,
              slot_labels: Iterable[str] | None = None) -> ConditionSet:
    """Turn a caller's list into a validated ConditionSet.

    All entries are checked before anything is raised, so a panel with three
    mistakes reports three mistakes instead of one per round trip.
    """
    errors: list[ConditionError] = []
    applied: list[AppliedCondition] = []
    known_labels = {str(label) for label in (slot_labels or [])} or None

    if raw is None:
        return ConditionSet()
    if isinstance(raw, dict):
        # Accept {"conditions": [...]} as well as the bare list: both shapes are
        # produced by the workbench depending on which card calls the API.
        raw = raw.get("conditions", [])
    if not isinstance(raw, (list, tuple)):
        raise ConditionError(E_BAD_SHAPE, "conditions 必须是数组")

    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            errors.append(ConditionError(
                E_BAD_SHAPE, f"conditions[{index}] 必须是对象"))
            continue
        condition_id = str(entry.get("condition_id") or entry.get("id") or "").strip()
        if not condition_id:
            errors.append(ConditionError(
                E_BAD_SHAPE, f"conditions[{index}] 缺少 condition_id"))
            continue
        if entry.get("enabled") is False:
            # An explicit "off" is not an error; it is simply not applied.
            continue
        if condition_id in seen:
            errors.append(ConditionError(
                E_DUPLICATE,
                f"条件「{condition_id}」被重复选择；同一条件只能出现一次",
                condition_id=condition_id))
            continue
        try:
            definition = get_definition(condition_id)
        except ConditionError as exc:
            errors.append(exc)
            continue
        seen.add(condition_id)
        if not definition.enabled:
            errors.append(ConditionError(
                E_DISABLED, f"条件「{definition.name}」已停用，不能选择",
                condition_id=condition_id))
            continue
        if not definition.implemented:
            errors.append(ConditionError(
                E_NOT_IMPLEMENTED,
                f"条件「{definition.name}」尚未接入求解，选择它不会改变装柜结果，因此被拒绝",
                condition_id=condition_id))
            continue
        try:
            parameters = definition.normalise_parameters(entry.get("parameters"))
        except ConditionError as exc:
            errors.append(exc)
            continue

        applies_to = entry.get("applies_to")
        if applies_to is not None:
            if not isinstance(applies_to, (list, tuple)) or not applies_to:
                errors.append(ConditionError(
                    E_BAD_SHAPE,
                    f"条件「{definition.name}」的 applies_to 必须是非空数组或省略",
                    condition_id=condition_id))
                continue
            labels = tuple(str(label) for label in applies_to)
            if known_labels is not None:
                missing = [label for label in labels if label not in known_labels]
                if missing:
                    errors.append(ConditionError(
                        E_UNKNOWN_SCOPE,
                        f"条件「{definition.name}」指定了不存在的柜位 {', '.join(missing)}；"
                        f"本次柜位为 {', '.join(sorted(known_labels))}",
                        condition_id=condition_id))
                    continue
            applies_to = labels
        else:
            applies_to = None

        applied.append(AppliedCondition(
            condition_id=definition.condition_id,
            name=definition.name,
            version=definition.version,
            category=definition.category,
            condition_type=definition.effective_type(parameters),
            parameters=parameters,
            applies_to=applies_to,
        ))

    if errors:
        raise ConditionSetError(errors)

    conflicts = detect_conflicts(applied)
    return ConditionSet(applied=applied, conflicts=conflicts)


class ConditionSetError(ValueError):
    """One or more entries failed validation.  Carries every error, not the first."""

    def __init__(self, errors: list[ConditionError]):
        super().__init__("; ".join(error.message for error in errors))
        self.errors = errors

    @property
    def code(self) -> str:
        return self.errors[0].code if self.errors else E_BAD_SHAPE

    def to_dict(self) -> dict:
        errors = [error.to_dict() for error in self.errors]
        return {
            "code": "INVALID_CONDITIONS",
            "message": "装载条件配置有误，未执行装柜计算",
            # The per-entry list travels twice on purpose: `errors` is the
            # backend's own contract, `details` is what the shared API client
            # already lifts into `ApiError.details`, so the panel can point at
            # the offending field instead of repeating one summary sentence.
            "errors": errors,
            "details": errors,
        }


# ------------------------------------------------------------------ conflicts
def detect_conflicts(applied: list[AppliedCondition]) -> list[dict]:
    """Condition-to-condition conflicts.

    Only conflicts that are true regardless of the cargo are listed here.  A
    conflict whose existence depends on the manifest (for example "only" versus
    a customer rule that forces two layers on a group with no same-size partner)
    cannot be decided at this layer and is reported by the solver phase, which is
    the only place that knows the packages.

    Empty means no *known* conflict, and the wording of every consumer says so;
    it must never read as "verified conflict-free".
    """
    conflicts: list[dict] = []
    by_id = {item.condition_id: item for item in applied}
    same = by_id.get("same_size_stacking")
    dense = by_id.get("dense_arrangement")
    if same and dense:
        # Not a conflict: one narrows which pairs may stack, the other ranks the
        # floor.  Recorded as a note so a reader does not assume they were
        # considered incompatible without explanation.
        pass
    return conflicts


# ------------------------------------------------------------------- compile
#: The one place the solver's stacking vocabulary becomes reader-facing text.
#: The report and the PDF export used to recognise only "preferred"; an `only`
#: run -- the strictest rule there is -- was printed as "允许混尺寸".
SAME_SIZE_LABELS = {
    "off": "未启用（允许混尺寸）",
    "preferred": "优先同尺寸，装不下才混尺寸",
    "only": "仅同尺寸叠放（不同底面不得成链）",
}


def describe_same_size(strategy: dict | None) -> str:
    mode = str((strategy or {}).get("same_size_stacking") or "off").lower()
    return SAME_SIZE_LABELS.get(mode, f"未知模式 {mode}")


#: Keys a condition can add to a compiled strategy.  A per-container compile
#: starts by removing them, so a rule scoped to C2 cannot survive in C1 simply
#: because the plan-level strategy happened to carry it.
CONDITION_STRATEGY_KEYS = ("same_size", "same_size_stacking", "dense_arrangement")


def compile_for_slot(strategy: dict, condition_set: ConditionSet,
                     label: str) -> tuple[dict, list[dict]]:
    """Compile the strategy for one container position.

    Returns the strategy and the applied-condition echo for that position.  The
    plan-level echo names every condition in the run, including ones scoped to a
    different box; reusing it would make the receipt claim a condition ran where
    it did not.  Both the multi-container solver and the option search call this
    so an offered option and its adopted plan are compiled the same way.
    """
    slot = {key: value for key, value in strategy.items()
            if key not in CONDITION_STRATEGY_KEYS}
    compiled = condition_set.to_strategy_options(label=label)
    echo = compiled.pop("conditions", [])
    slot.update(compiled)
    slot["conditions"] = echo
    return slot, echo


def compile_strategy(strategy: dict | None,
                     conditions: Iterable[dict] | None) -> dict | None:
    """Compile a condition selection into the strategy keys a solver reads.

    Shared by the single-container and the multi-container endpoints.  It lives
    here rather than in one endpoint because two entry points compiling the same
    list differently is how "the panel says yes but the second container says
    nothing" happens.

    Three behaviours worth stating, because each of them is a refusal to lie:

    * a value the caller already set is overwritten by the condition -- it is the
      newer, typed statement of intent -- and the discarded value is recorded in
      ``condition_overrides`` rather than dropped silently;
    * when no strategy was named, the one solver that executes these conditions
      is chosen and flagged ``strategy_code_source="CONDITION_DEFAULT"``, so the
      plan does not read as an operator decision;
    * nothing is chosen and nothing is returned when no conditions were sent, so
      an older caller keeps its previous default path.

    Raises ``ConditionSetError`` -- an empty selection is not an error, an
    impossible one is.
    """
    base = dict(strategy or {})
    if not conditions:
        return base or None
    compiled = normalise(conditions).to_strategy_options()
    applied = compiled.pop("conditions", [])
    overrides: list[dict] = []
    for key, value in compiled.items():
        if key in base and base[key] != value:
            overrides.append({"key": key, "discarded": base[key], "used": value})
        base[key] = value
    code = str(base.get("strategy_code") or base.get("code") or "").upper()
    executable_only_by = [key for key in ("same_size", "dense_arrangement") if key in compiled]
    if code and executable_only_by and code != N_LAYER_STRATEGY:
        # Refuse here rather than let build_plan raise: the multi-container
        # endpoint would turn that into a 500 halfway through a run, and the
        # operator would lose the sentence explaining which strategy to pick.
        names = "、".join(
            "同尺寸叠放" if key == "same_size" else "密集排列" for key in executable_only_by)
        raise ConditionSetError([ConditionError(
            "CONDITION_STRATEGY_MISMATCH",
            f"{names}只由 {N_LAYER_STRATEGY} 策略执行，本次指定的是 {code}；"
            "请改用该策略，或去掉这些条件。",
        )])
    if not code:
        base["strategy_code"] = N_LAYER_STRATEGY
        base["strategy_code_source"] = "CONDITION_DEFAULT"
    base["conditions"] = applied
    base["condition_overrides"] = overrides
    return base
