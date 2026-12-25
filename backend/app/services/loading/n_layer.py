"""Constraint-aware N-layer stacking (2–4 real layers).

Why this module exists
----------------------
``two_layer.py`` is a mature, tested two-layer solver and is kept unchanged.
It cannot express the customer's confirmed v13 rules, which need three layers
for LS / XY and four for DLLS/LS when a piece is 500 mm or less.  Rather than
bolt a third layer onto a solver whose configuration asserts
``target_layers == 2``, this module builds stacks as an explicit list of layers
and emits every layer with its own true ``z`` coordinate.

What it guarantees
------------------
* 100 % support: an upper piece's oriented footprint is fully inside the piece
  below it, at every layer, not just the first one.
* Heavy below: mass and volume never increase upwards.
* Customer layer rules: ``exact_layers`` is a hard target, ``max_layers`` a cap,
  and "4th layer only when the piece is <= 500 mm" is applied per piece.
* Customer compatibility: adjacent layers must be mutually compatible per the
  profile matrix.  No matrix is hardcoded here.
* Hard height cap: the sum of layer heights never exceeds the cap.
* Honest reporting: an unsatisfiable exact-layer group is reported as
  "search incomplete", never as physically impossible.

Packing
-------
Stacks are packed on the container floor with MaxRects (best short side fit).
Several deterministic orders are tried and the one that places the most
packages, then uses the least floor area, wins.
"""

from __future__ import annotations

import random
import re
from dataclasses import asdict, dataclass, field, replace

from .constraints import (compatible, effective_height_limit_mm, group_of,
                          group_prefixes, policy_for, policies_from_profile)
from .container_specs import ContainerProfile
from .manifest import CargoPackage
from .solver import (Placement, SolveResult, _mass_basis, _mass_of, _orientations,
                     _verified_gross, _EPS)

STRATEGY_CODE = "N_LAYER_CONSTRAINT_AWARE"
ALGORITHM_VERSION = "1.0"


@dataclass(frozen=True)
class LayerConfig:
    #: Highest layer count to attempt at all.  Per-group caps still apply.
    target_layers: int = 4
    allow_rotation: bool = True
    min_support_ratio: float = 1.0
    trial_mode: bool = True
    backtrack_nodes: int = 60_000
    hard_height_limit_mm: float | None = None
    preferred_height_mm: float | None = None
    stack_compatibility: dict = field(default_factory=dict)
    group_prefixes: tuple[str, ...] = ()
    enforce_exact_layers: bool = True
    #: Pair leftover singles with each other to save floor slots.
    merge_singles: bool = True
    #: Put a leftover single on top of an existing stack when the rules allow.
    top_off_singles: bool = True
    #: "off" (default) allows a stack to mix footprint sizes whenever the rules
    #: permit it.  "preferred" solves same-size-only first and only falls back to
    #: mixing when that leaves cargo behind, which is what a customer asking for
    #: "same sizes stacked together" actually means: a preference, not a wall.
    #: "only" is that rule as a wall: a piece may not be placed on a different
    #: footprint at all, and cargo left over is reported as what it is.
    same_size_stacking: str = "off"
    #: Allowed difference on each footprint edge, in millimetres.  0 means the
    #: two footprints must measure the same.  Applies to both modes; in
    #: ``preferred`` it decides which pairs the strict pass will accept, in
    #: ``only`` it decides which pairs are legal at all.
    same_size_tolerance_mm: int = 0
    #: Compare footprints after the 90° floor rotation, so 1000x800 and 800x1000
    #: count as the same size.  The vertical dimension is never compared: two
    #: cartons of different height are still the same footprint, and this rule
    #: says nothing about whether they may stack (layers, mass and support do).
    same_size_compare_orientation: bool = True
    #: Rank layouts by how little floor they leave unused and how few separate
    #: empty regions they leave, instead of by the bounding box alone.  An
    #: objective: it changes the ranking, never the legality of a plan.
    dense_arrangement: bool = False
    #: Seeded restarts for the final "does it fit at all" search.  The seed makes
    #: every run reproducible; 0 disables the search.
    random_restarts: int = 4000
    random_seed: int = 20261103
    #: How much heavier the upper piece may be before it is refused, in percent
    #: of the piece below.  0 keeps the historical rule (strict "no heavier
    #: above").  A shipment's weights come off a scale and the cabinet tare is
    #: spread evenly, so two cartons that are physically interchangeable can
    #: differ by a couple of percent; a hard zero forced the solver to refuse a
    #: pair the customer's own team stacked.  The tolerance is a number the
    #: customer file states, never a constant inside the solver.
    mass_inversion_tolerance_pct: float = 0.0
    #: Whether a larger *volume* may never sit on a smaller one.  Volume is not a
    #: structural property: what makes a stack legal is that the upper footprint
    #: is fully supported and the mass does not invert.  Both are checked
    #: separately below.  Kept as a switch so a customer that asked for the
    #: stricter reading keeps it.
    enforce_volume_monotonic: bool = True
    #: When the lower piece's footprint area is at least this many times the
    #: upper one's, the floor is what carries the load -- a wide base under a
    #: heavier but smaller piece is the normal way these racks are nested.  The
    #: pair is then allowed and every such layer is flagged
    #: ``OVERSIZE_BASE_OVERRIDE`` so it reaches the report instead of passing
    #: quietly.  ``None`` disables the override.
    oversize_base_area_ratio: float | None = None
    #: "even" spreads a footprint class evenly over its stacks, which is the
    #: historical behaviour.  "fill_first" fills each stack to its cap and leaves
    #: the remainder as a lone piece for the cross-class passes to place, which is
    #: what the customer's manual grouping does: seven racks of one size become
    #: 3+3+1, and the single one joins the biggest base available.
    stack_fill_strategy: str = "even"
    #: Which pieces share a stack, decided *before* any layer is chosen.
    #: "mass_first" (default) keeps the historical behaviour: pieces of one
    #: footprint are ordered heaviest first and stacked greedily.  "id_adjacent"
    #: pairs pieces whose cargo ids are neighbours inside the same cargo group,
    #: which is how an operator reads a packing list ("ZY-1 and ZY-2 go together")
    #: and what a real packing list typically says.  It only changes membership;
    #: every physical check still runs, and the layer order is still decided by
    #: mass, support and the customer's compatibility matrix -- never by id.
    pairing_mode: str = "mass_first"
    #: Largest footprint-area ratio a *number-adjacent* pair may have.  Two pieces
    #: whose ids are neighbours are only treated as a pair when their bases are
    #: within this factor; otherwise the id rule would glue a 650x650 piece to a
    #: 1260x1120 one just because their numbers happen to follow.  They are then
    #: left for the footprint-driven passes.  1.5 means "within 50 % of each
    #: other's base area".
    pairing_footprint_ratio: float = 1.5

    def validate(self) -> None:
        if not (1 <= self.target_layers <= 8):
            raise ValueError("INVALID_TARGET_LAYERS")
        if not (0 < self.min_support_ratio <= 1):
            raise ValueError("INVALID_SUPPORT_RATIO")
        if self.hard_height_limit_mm is not None and self.hard_height_limit_mm <= 0:
            raise ValueError("INVALID_HARD_HEIGHT_LIMIT")
        if self.same_size_stacking not in ("off", "preferred", "only"):
            raise ValueError("INVALID_SAME_SIZE_STACKING")
        if self.pairing_mode not in ("mass_first", "id_adjacent"):
            raise ValueError("INVALID_PAIRING_MODE")
        if not (1.0 <= float(self.pairing_footprint_ratio) <= 10.0):
            raise ValueError("INVALID_PAIRING_FOOTPRINT_RATIO")
        if not (0 <= int(self.same_size_tolerance_mm) <= 500):
            raise ValueError("INVALID_SAME_SIZE_TOLERANCE")
        if not (0 <= float(self.mass_inversion_tolerance_pct) <= 100):
            raise ValueError("INVALID_MASS_INVERSION_TOLERANCE")
        if self.oversize_base_area_ratio is not None and float(
                self.oversize_base_area_ratio) < 1.0:
            raise ValueError("INVALID_OVERSIZE_BASE_RATIO")
        if self.stack_fill_strategy not in ("even", "fill_first"):
            raise ValueError("INVALID_STACK_FILL_STRATEGY")

    def policies(self) -> dict:
        return policies_from_profile({"defaults": {
            "stack_compatibility": self.stack_compatibility,
            "group_prefixes": list(self.group_prefixes),
        }})

    def prefixes(self) -> list[str]:
        if self.group_prefixes:
            return list(self.group_prefixes)
        return group_prefixes(
            {"defaults": {"stack_compatibility": self.stack_compatibility}})


def _volume_m3(p: CargoPackage) -> float:
    if not (p.length_mm and p.width_mm and p.height_mm):
        return 0.0
    return (p.length_mm * p.width_mm * p.height_mm) / 1e9


def _stackable(p: CargoPackage) -> bool:
    if p.fragile:
        return False
    if p.stackable_known and not p.stackable:
        return False
    return True


def _footprint_key(p: CargoPackage) -> tuple[float, float]:
    """Physical footprint class; rotation-insensitive so 830x1000 == 1000x830."""
    a = float(p.length_mm or 0)
    b = float(p.width_mm or 0)
    return (round(min(a, b), 1), round(max(a, b), 1))


def _same_footprint(bottom: CargoPackage, top: CargoPackage, config: LayerConfig) -> bool:
    """Whether two packages count as the same size under the configured rule.

    Height is deliberately not compared: "same size stacking" is about the base
    that gets covered, and a 700 mm and an 800 mm carton on the same 1200x800
    footprint are the same size for this purpose.
    """
    a_l, a_w = float(bottom.length_mm or 0), float(bottom.width_mm or 0)
    b_l, b_w = float(top.length_mm or 0), float(top.width_mm or 0)
    if config.same_size_compare_orientation:
        a_l, a_w = min(a_l, a_w), max(a_l, a_w)
        b_l, b_w = min(b_l, b_w), max(b_l, b_w)
    tolerance = float(config.same_size_tolerance_mm or 0)
    return abs(a_l - b_l) <= tolerance + _EPS and abs(a_w - b_w) <= tolerance + _EPS


@dataclass
class _Member:
    package: CargoPackage
    length_mm: float
    width_mm: float
    height_mm: float
    rotated: bool
    #: Set when this layer was only allowed because the base underneath it is
    #: much larger than its own footprint.  Carried to the placement's warnings
    #: so an override is never invisible in the plan.
    review_flag: str = ""


@dataclass
class _Stack:
    members: list[_Member] = field(default_factory=list)
    stack_id: str = ""

    @property
    def bottom(self) -> _Member:
        return self.members[0]

    @property
    def height_mm(self) -> float:
        return sum(m.height_mm for m in self.members)

    @property
    def mass_kg(self) -> float:
        return sum((_mass_of(m.package) or 0.0) for m in self.members)

    @property
    def layers(self) -> int:
        return len(self.members)

    @property
    def foot(self) -> tuple[float, float]:
        return (self.bottom.length_mm, self.bottom.width_mm)

    def cargo_ids(self) -> list[str]:
        return [m.package.cargo_id for m in self.members]


def _group_of_package(package: CargoPackage, prefixes: list[str]) -> str:
    return group_of(package.case_id or package.cargo_id, prefixes)


def _best_orientation_pair(bottom: _Member, top_pkg: CargoPackage,
                           height_limit: float | None, used_height: float,
                           allow_rotation: bool):
    """Orientation for ``top_pkg`` fully supported by ``bottom``, or ``None``."""
    options = _orientations(top_pkg, height_limit)
    if not options:
        return None
    if not allow_rotation:
        options = options[:1]
    best = None
    for l, w, h, rotated in options:
        if used_height + h > (height_limit if height_limit is not None else 1e9) + _EPS:
            continue
        if l > bottom.length_mm + _EPS or w > bottom.width_mm + _EPS:
            continue
        waste = (bottom.length_mm * bottom.width_mm) - (l * w)
        score = (round(waste, 3), round(h, 3), round(l * w, 3))
        if best is None or score < best[0]:
            best = (score, (l, w, h, rotated))
    return best[1] if best else None


def _layer_limits(package: CargoPackage, prefixes: list[str], policies: dict,
                  config: LayerConfig) -> tuple[int | None, int | None, int | None]:
    """``(minimum, maximum, exact)`` for one package.

    Read from the package first, because that is where the customer-rule chain
    wrote its result (and where P（双层）lands on a single carton); fall back to
    the group policy for groups the matrix declares.  One function so the stack
    builder and the exact-layer check can never disagree.
    """
    minimum = package.min_stack_layers
    maximum = package.max_stack_layers
    exact = package.exact_stack_layers
    if policies:
        policy = policy_for(_group_of_package(package, prefixes), policies)
        if minimum is None:
            minimum = int(policy.min_layers)
        cap = policy.max_layers_for_height(package.height_mm)
        maximum = cap if maximum is None else min(int(maximum), cap)
        if exact is None and policy.exact_layers is not None:
            exact = int(policy.exact_layers)
    if not config.enforce_exact_layers:
        exact = None
    return minimum, maximum, exact


def _layer_cap(stack: _Stack, candidate: CargoPackage, config: LayerConfig,
               prefixes: list[str], policies: dict) -> int:
    """Tightest layer cap that applies to ``stack`` plus one more layer."""
    caps = [int(config.target_layers)]
    for member in stack.members:
        _low, high, exact = _layer_limits(member.package, prefixes, policies, config)
        if high is not None:
            caps.append(int(high))
        if exact is not None:
            caps.append(int(exact))
    _low, high, exact = _layer_limits(candidate, prefixes, policies, config)
    if high is not None:
        caps.append(int(high))
    if exact is not None:
        caps.append(int(exact))
    return min(caps)


def _can_stack_on(stack: _Stack, package: CargoPackage, config: LayerConfig,
                  prefixes: list[str], policies: dict,
                  height_limit: float | None) -> tuple[bool, str]:
    """Every customer and physical condition for one more layer.

    Two of the physical conditions are customer-configurable because a strict
    zero reading refused pairs the customer's own team stacks:

    * mass inversion -- with a tolerance the scale/tare rounding is absorbed,
      so a 2 % heavier carton may sit on a 1.9 % lighter one;
    * an oversize base -- when the piece below has a much larger footprint, the
      floor carries the load rather than the piece underneath, so a heavier
      smaller piece may go on top.  Those layers return
      ``OVERSIZE_BASE_OVERRIDE`` and are flagged in the placement warnings.

    Volume monotonicity is a separate switch: the 100 % support check above
    already guarantees the upper piece stands fully on the lower one, and volume
    says nothing about whether it is safe to do so.
    """
    if not stack.members:
        return True, "EMPTY"
    if not _stackable(package):
        return False, "NOT_STACKABLE"
    top_member = stack.members[-1]
    if not _stackable(top_member.package):
        return False, "SUPPORT_NOT_STACKABLE"
    if package.cargo_id == top_member.package.cargo_id:
        return False, "SAME_PACKAGE"
    if (config.same_size_stacking == "only"
            and not _same_footprint(top_member.package, package, config)):
        # A wall, not a wish: the operator said sizes may not be mixed, so this
        # pair is illegal whatever else would allow it.  Reported with its own
        # code so a reader can tell "no room" from "rule refused".
        return False, "SAME_SIZE_MISMATCH"
    if policies:
        allowed, reason = compatible(
            _group_of_package(top_member.package, prefixes),
            _group_of_package(package, prefixes), policies)
        if not allowed:
            return False, reason
    top_mass = _mass_of(package)
    current_mass = _mass_of(top_member.package)
    if top_mass is None or current_mass is None:
        return False, "MASS_UNKNOWN"
    bottom = top_member.package
    oversize_base = False
    if config.oversize_base_area_ratio is not None:
        base_area = float(bottom.length_mm or 0) * float(bottom.width_mm or 0)
        this_area = float(package.length_mm or 0) * float(package.width_mm or 0)
        if base_area > 0 and this_area > 0:
            oversize_base = (base_area / this_area) >= float(config.oversize_base_area_ratio)
    tolerance = 1.0 + float(config.mass_inversion_tolerance_pct) / 100.0
    within_tolerance = top_mass <= current_mass * tolerance + _EPS
    if not within_tolerance and not oversize_base:
        return False, "HEAVIER_ABOVE"
    if (config.enforce_volume_monotonic
            and _volume_m3(package) > _volume_m3(bottom) + 1e-9):
        return False, "LARGER_ABOVE"
    if bottom.max_top_load_kg is not None:
        above = top_mass
        if above > bottom.max_top_load_kg + _EPS:
            return False, "TOP_LOAD_EXCEEDED"
    if stack.layers + 1 > _layer_cap(stack, package, config, prefixes, policies):
        return False, "LAYER_CAP"
    if height_limit is not None and stack.height_mm + package.height_mm > height_limit + _EPS:
        return False, "HEIGHT_LIMIT"
    # Only the layers that could not have been placed on weight alone are
    # reported as an override.  A 2 % inversion that the tolerance already
    # covers is an ordinary stack, not something a reviewer must sign off.
    if oversize_base and not within_tolerance:
        return True, "OVERSIZE_BASE_OVERRIDE"
    return True, "OK"


def _single(package: CargoPackage, height_limit: float | None,
            allow_rotation: bool) -> _Stack | None:
    options = _orientations(package, height_limit)
    if not options:
        return None
    if not allow_rotation:
        options = options[:1]
    l, w, h, rotated = max(options, key=lambda o: (o[0] * o[1], -o[2]))
    return _Stack(members=[_Member(package, l, w, h, rotated)])


def _balanced_layers(pieces: int, cap: int, floor: int,
                     strategy: str = "even") -> int:
    """How many layers this stack may take so the leftovers can still stack.

    Handing every carton to the first stack until it hits ``cap`` leaves a
    remainder that a ``min_layers`` rule then refuses, and a piece that had a
    legal partner gets thrown away.  With four XY cartons, cap 3 and floor 2,
    greedy gives 3+1 and loses one; balancing gives 2+2 and loads all four.

    Greedy is left alone whenever it already ends on a legal remainder — the
    floor is a bound to satisfy, not a reason to reshape every stack.

    ``strategy="fill_first"`` is the opposite trade-off and it is the one the
    customer actually uses when they group a shipment by hand: fill each stack
    to its cap, accept the lone piece, and place that piece on the largest base
    the cross-class passes can find.  Seven racks with a cap of three become
    3+3+1, not 3+2+2.  Both readings satisfy the layer rules; which one is right
    is a customer statement, so it is a parameter and not a constant.
    """
    cap = max(1, int(cap))
    floor = max(1, min(int(floor), cap))
    if strategy == "fill_first":
        if pieces <= cap:
            return max(pieces, floor) if pieces >= floor else pieces
        return cap
    if pieces <= cap:
        return max(pieces, floor) if pieces >= floor else pieces
    remainder = pieces % cap
    if remainder == 0 or remainder >= floor:
        return cap
    stacks = -(-pieces // cap)
    return min(cap, max(floor, -(-pieces // stacks)))


def _grow_stack(seed: CargoPackage, pool: list[CargoPackage], config: LayerConfig,
                prefixes: list[str], policies: dict,
                height_limit: float | None,
                layer_budget: int | None = None) -> _Stack | None:
    """Greedily add layers on top of ``seed``; consumed pieces leave ``pool``.

    ``layer_budget`` caps this stack below ``config.target_layers`` when the
    class has to be shared out evenly (see :func:`_balanced_layers`).
    """
    stack = _single(seed, height_limit, config.allow_rotation)
    if stack is None:
        return None
    limit = int(config.target_layers if layer_budget is None else layer_budget)
    while stack.layers < limit:
        best = None
        for candidate in pool:
            ok, reason = _can_stack_on(stack, candidate, config, prefixes, policies,
                                       height_limit)
            if not ok:
                continue
            orientation = _best_orientation_pair(stack.members[-1], candidate, height_limit,
                                                 stack.height_mm, config.allow_rotation)
            if orientation is None:
                continue
            l, w, h, rotated = orientation
            waste = (stack.members[-1].length_mm * stack.members[-1].width_mm) - (l * w)
            mass = _mass_of(candidate) or 0.0
            # Tight footprint first, then the heavier piece: light pieces end up
            # on top and the stack stays stable.
            score = (round(waste, 3), -round(mass, 3), candidate.cargo_id)
            if best is None or score < best[0]:
                best = (score, candidate, orientation, reason)
        if best is None:
            break
        _score, candidate, (l, w, h, rotated), reason = best
        pool.remove(candidate)
        review = ("OVERSIZE_BASE_OVERRIDE" if reason == "OVERSIZE_BASE_OVERRIDE" else "")
        stack.members.append(_Member(candidate, l, w, h, rotated, review))
    return stack


# ------------------------------------------------------------ pairing stage
def _natural_key(cargo_id: str) -> tuple:
    """Numeric-aware id key: ``ZY-2`` sorts before ``ZY-10``.

    Plain string comparison puts ``ZY-10`` before ``ZY-2`` because ``'1' < '2'``,
    which silently reshuffles a numbering an operator reads as sequential.
    """
    return tuple((0, int(part)) if part.isdigit() else (1, part)
                 for part in re.split(r"(\d+)", str(cargo_id or "")))


def _area(p: CargoPackage) -> float:
    return float(p.length_mm or 0) * float(p.width_mm or 0)


def _grown_group(members: list[CargoPackage], config: LayerConfig,
                 prefixes: list[str], policies: dict,
                 height_limit: float | None) -> _Stack | None:
    """Build one stack from an already-chosen member set.

    Two orders are tried: heaviest-first, and its exact reverse.  Heaviest-first
    is the normal reading of "heavy goes at the bottom", but it is not always
    placeable: a 1120x1260 piece cannot sit on a 1060x1120 one at all, so the only
    legal arrangement is the large piece underneath even though it is lighter --
    which is exactly the ``OVERSIZE_BASE_OVERRIDE`` case.  The direction is
    therefore whatever the placement check accepts, never a preference order.

    Returns ``None`` when neither order can be built, which is the signal to hand
    the group back rather than force it.
    """
    if len(members) < 2:
        return None
    heavy_first = sorted(members,
                         key=lambda p: (-(_mass_of(p) or 0.0), _natural_key(p.cargo_id)))
    # The reverse of the heavy-first order, not a second sort: two pieces of equal
    # mass would sort identically either way, and the large-base-light-piece case
    # is exactly a pair where the mass order cannot be used at all.
    for ordered in (heavy_first, list(reversed(heavy_first))):
        seed, pool = ordered[0], ordered[1:]
        stack = _grow_stack(seed, pool, config, prefixes, policies, height_limit, len(ordered))
        if stack is not None and stack.layers == len(ordered):
            return stack
    return None


def _pair_leftovers(pool: list[CargoPackage], config: LayerConfig,
                    prefixes: list[str], policies: dict,
                    height_limit: float | None
                    ) -> tuple[list[_Stack], list[CargoPackage]]:
    """Pair what is left by closest base area, not by id.

    Two pieces go together when the customer's matrix allows their groups and the
    bases are close in absolute area -- a 650x650 rack and an 850x950 one are a
    plausible pair; the same rack under a 1260x1120 base is not, even if the
    numbers follow each other.  Candidate pairs are ranked once and then taken
    greedily, so the cost is O(n^2) checks rather than a search.
    """
    candidates = []
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            a, b = pool[i], pool[j]
            allowed, _reason = compatible(_group_of_package(a, prefixes),
                                          _group_of_package(b, prefixes), policies)
            if not allowed:
                continue
            gap = abs(_area(a) - _area(b))
            candidates.append((round(gap, 3), _natural_key(a.cargo_id),
                               _natural_key(b.cargo_id), i, j))
    candidates.sort()

    stacks: list[_Stack] = []
    used: set[int] = set()
    for _gap, _ka, _kb, i, j in candidates:
        if i in used or j in used:
            continue
        stack = _grown_group([pool[i], pool[j]], config, prefixes, policies, height_limit)
        if stack is None:
            continue
        stacks.append(stack)
        used.add(i)
        used.add(j)
    remaining = [p for k, p in enumerate(pool) if k not in used]
    return stacks, remaining


def _pair_by_id(packages: list[CargoPackage], config: LayerConfig,
                prefixes: list[str], policies: dict, height_limit: float | None
                ) -> tuple[list[_Stack], list[CargoPackage], dict[str, str]]:
    """Decide group membership by cargo id, before any layer is chosen.

    Three passes, each of which can only *remove* a candidate, never relax a
    check:

    1. inside one cargo group, ids that are neighbours form a group, provided
       their base areas are within ``pairing_footprint_ratio``;
    2. whatever is left finds its closest partner by base area, inside the group;
    3. still unpaired pieces may cross cargo groups, again by closest base area
       and only where the matrix and physics agree.

    Returns ``(stacks, leftovers, notes)``.  ``notes`` records why a neighbour
    pair was skipped, so "the numbering did not apply" and "the physics refused"
    stay distinguishable in the report.
    """
    ratio_limit = float(config.pairing_footprint_ratio)
    notes: dict[str, str] = {}
    stacks: list[_Stack] = []
    leftovers: list[CargoPackage] = []

    by_group: dict[str, list[CargoPackage]] = {}
    for p in packages:
        by_group.setdefault(_group_of_package(p, prefixes), []).append(p)

    for group_name, members in sorted(by_group.items()):
        members = sorted(members, key=lambda p: _natural_key(p.cargo_id))
        _low, _high, _exact = _layer_limits(members[0], prefixes, policies, config)
        size = int(config.target_layers)
        if _exact is not None:
            size = min(size, int(_exact))
        if _high is not None:
            size = min(size, int(_high))
        if size < 2:
            # One layer is a customer rule (P 双层, for instance): not a pairing
            # problem, so this stage leaves those pieces alone.
            leftovers.extend(members)
            continue

        if size >= 3:
            # A three-layer group is several pieces by definition; the cap is the
            # only splitter, and the remainder stays lone on purpose (LS 3+3+1).
            index = 0
            while len(members) - index >= 2:
                block = members[index:index + min(size, len(members) - index)]
                stack = _grown_group(block, config, prefixes, policies, height_limit)
                if stack is None:
                    notes[block[0].cargo_id] = "PAIR_PHYSICS_REFUSED"
                    leftovers.extend(block)
                else:
                    stacks.append(stack)
                index += len(block)
            leftovers.extend(members[index:])
            continue

        index = 0
        while index < len(members):
            if index + 1 >= len(members):
                leftovers.append(members[index])
                break
            first, second = members[index], members[index + 1]
            ratio = max(_area(first), _area(second)) / max(1.0, min(_area(first), _area(second)))
            if ratio > ratio_limit:
                notes[second.cargo_id] = "PAIR_FOOTPRINT_GAP"
                leftovers.append(first)
                index += 1
                continue
            stack = _grown_group([first, second], config, prefixes, policies, height_limit)
            if stack is None:
                notes[second.cargo_id] = "PAIR_PHYSICS_REFUSED"
                leftovers.append(first)
                index += 1
                continue
            stacks.append(stack)
            index += 2

    merged, still = _pair_leftovers(leftovers, config, prefixes, policies, height_limit)
    stacks.extend(merged)
    return stacks, still, notes


# ------------------------------------------------------------------ floor pack
def _split_free(free: list[tuple[float, float, float, float]],
                used: tuple[float, float, float, float]) -> list[tuple[float, float, float, float]]:
    x, y, l, w = used
    remaining: list[tuple[float, float, float, float]] = []
    for fx, fy, fw, fh in free:
        if x >= fx + fw - _EPS or x + l <= fx + _EPS or y >= fy + fh - _EPS or y + w <= fy + _EPS:
            remaining.append((fx, fy, fw, fh))
            continue
        if x > fx + _EPS:
            remaining.append((fx, fy, x - fx, fh))
        if x + l < fx + fw - _EPS:
            remaining.append((x + l, fy, fx + fw - (x + l), fh))
        if y > fy + _EPS:
            remaining.append((fx, fy, fw, y - fy))
        if y + w < fy + fh - _EPS:
            remaining.append((fx, y + w, fw, fy + fh - (y + w)))
    return remaining


def _prune(free: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float, float]]:
    out: list[tuple[float, float, float, float]] = []
    for i, a in enumerate(free):
        contained = False
        for j, b in enumerate(free):
            if i == j:
                continue
            if (a[0] >= b[0] - _EPS and a[1] >= b[1] - _EPS
                    and a[0] + a[2] <= b[0] + b[2] + _EPS
                    and a[1] + a[3] <= b[1] + b[3] + _EPS
                    and (a != b or i > j)):
                contained = True
                break
        if not contained:
            out.append(a)
    return out


def _variants(stack: _Stack, allow_rotation: bool) -> list[tuple[float, float, bool]]:
    l, w = stack.foot
    out = [(l, w, False)]
    if (allow_rotation and abs(l - w) > _EPS
            and all(m.package.can_rotate_90 for m in stack.members)):
        out.append((w, l, True))
    return out


def _placement_score(heuristic: str, fw: float, fh: float, l: float, w: float,
                     fx: float, fy: float) -> tuple:
    """Score a candidate free rectangle for one stack; lower is better."""
    short = min(fw - l, fh - w)
    long_side = max(fw - l, fh - w)
    if heuristic == "baf":          # best area fit: least wasted rectangle
        return (round((fw * fh) - (l * w), 3), round(short, 3), fy, fx)
    if heuristic == "bl":           # bottom-left: hug the front-left corner
        return (round(fy, 3), round(fx, 3), round(short, 3))
    if heuristic == "bssf_long":    # short side fit, then prefer the long wall
        return (round(short, 3), round(long_side, 3), -fy, -fx)
    return (round(short, 3), round(long_side, 3), fy, fx)


def _placed_rects(placed: list[tuple["_Stack", float, float, bool]]
                  ) -> tuple[list[tuple[float, float, float, float]], float, float, float]:
    """Floor rectangles of a layout, plus its envelope and covered area."""
    rects: list[tuple[float, float, float, float]] = []
    max_x = max_y = covered = 0.0
    for stack, x, y, rotated in placed:
        length = stack.foot[1] if rotated else stack.foot[0]
        width = stack.foot[0] if rotated else stack.foot[1]
        rects.append((x, y, length, width))
        max_x = max(max_x, x + length)
        max_y = max(max_y, y + width)
        covered += length * width
    return rects, max_x, max_y, covered


def _fragments(rects: list[tuple[float, float, float, float]],
               max_x: float, max_y: float) -> int:
    """How many separate empty regions the floor carries inside the envelope.

    One leftover block at the door is usable space; the same area split into
    four slivers is not.  That difference is what a bounding box cannot see, so
    it is counted directly: the envelope is cut at every rectangle edge, cells
    are marked covered, and the uncovered cells are counted as connected
    regions.  Cells are exact -- the cut lines are the edges themselves -- so
    the answer is a count, not a sampling estimate.
    """
    if not rects or max_x <= _EPS or max_y <= _EPS:
        return 0
    xs = sorted({0.0, round(max_x, 3)} | {round(r[0], 3) for r in rects}
                | {round(r[0] + r[2], 3) for r in rects})
    ys = sorted({0.0, round(max_y, 3)} | {round(r[1], 3) for r in rects}
                | {round(r[1] + r[3], 3) for r in rects})
    nx, ny = len(xs) - 1, len(ys) - 1
    if nx <= 0 or ny <= 0:
        return 0
    xi = {value: index for index, value in enumerate(xs)}
    yi = {value: index for index, value in enumerate(ys)}
    covered = [bytearray(ny) for _ in range(nx)]
    for rx, ry, rl, rw in rects:
        i0, i1 = xi[round(rx, 3)], xi[round(rx + rl, 3)]
        j0, j1 = yi[round(ry, 3)], yi[round(ry + rw, 3)]
        for i in range(i0, i1):
            row = covered[i]
            for j in range(j0, j1):
                row[j] = 1
    regions = 0
    for i in range(nx):
        for j in range(ny):
            if covered[i][j]:
                continue
            regions += 1
            covered[i][j] = 1
            stack = [(i, j)]
            while stack:
                a, b = stack.pop()
                for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    na, nb = a + da, b + db
                    if 0 <= na < nx and 0 <= nb < ny and not covered[na][nb]:
                        covered[na][nb] = 1
                        stack.append((na, nb))
    return regions


def _layout_score(placed: list[tuple["_Stack", float, float, bool]],
                  container_width_mm: float | None = None,
                  dense: bool = False) -> tuple:
    """Rank a finished floor layout; larger is better.

    Priority is the order the business asked for, and it is the order of these
    keys:

    1. how many stacks the floor took -- a layout that fits one more stack
       always wins, because fitting the cargo is a hard constraint;
    2. how close the lateral centre of mass sits to the container's centre
       line, computed from each stack's real mass and real position, not from a
       left/right count.  Two layouts that carry the same cargo are not equally
       good: the one whose weight sits closer to mid-ship rolls less;
    3. how tight the bounding box is, so the residual space stays usable.

    Lateral offset is second, not first, on purpose: balance may never cost a
    stack.  When the width is unknown the term drops out and the ranking is the
    previous one.

    ``dense=True`` (the ``dense_arrangement`` condition) replaces the third
    group.  The bounding box alone cannot tell a clean block from a staggered
    load with the same outline, so the compactness is measured as the floor left
    unused *inside* the envelope and the number of separate empty regions --
    both smaller is better.  It is a ranking change only: every legality rule
    was already applied upstream, so a layout that ranks worse here is still a
    valid plan, not a violation.
    """
    if not placed:
        return (0, 0.0, 0.0, 0.0, 0.0, 0.0) if dense else (0, 0.0, 0.0, 0.0, 0.0)
    rects, max_x, max_y, covered = _placed_rects(placed)
    # Packages, not stacks.  Two layouts can both use six floor slots while one
    # of them carries nine cartons and the other eight, because a slot holds one
    # or two layers; ranking by stack count made those two a tie, and any
    # tiebreak added later would then be free to throw a carton away.
    packages = sum(s.layers for s, _x, _y, _r in placed)
    lateral = 0.0
    if container_width_mm:
        total = sum(s.mass_kg for s, _x, _y, _r in placed)
        if total > 0:
            cg_y = sum((y + (s.foot[0] if r else s.foot[1]) / 2.0) * s.mass_kg
                       for s, _x, y, r in placed) / total
            lateral = -round(abs(cg_y - container_width_mm / 2.0), 1)
    if dense:
        envelope = max_x * max_y
        unused = max(0.0, envelope - covered)
        return (packages, lateral, -round(unused, 3), -_fragments(rects, max_x, max_y),
                -round(max_x, 3), -round(max_y, 3))
    return (packages, lateral, -round(max_x, 3), -round(max_y, 3),
            -round(max_x * max_y, 3))


def _pack_blf(stacks: list[_Stack], container: ContainerProfile, config: LayerConfig,
              ) -> tuple[list[tuple[_Stack, float, float, bool]], list[_Stack]]:
    """Bottom-left-fill: lowest y first, then the leftmost x.

    MaxRects splits free space into rectangles and therefore never produces the
    staggered y offsets a tight interlocked load needs.  Bottom-left fill scans
    the candidate x positions created by already placed units and drops each new
    unit into the lowest gap, which is what makes a 15-unit mixed load fit a
    20GP floor.
    """
    limit_l = container.internal_length_mm
    limit_w = container.internal_width_mm
    placed: list[tuple[_Stack, float, float, bool]] = []
    failed: list[_Stack] = []
    boxes: list[tuple[float, float, float, float]] = []
    for stack in stacks:
        best = None
        for l, w, unit_rotated in _variants(stack, config.allow_rotation):
            if l > limit_l + _EPS or w > limit_w + _EPS:
                continue
            xs = {0.0}
            for bx, by, bl, bw in boxes:
                xs.add(bx + bl)
                xs.add(bx)
            for x in sorted(xs):
                if x + l > limit_l + _EPS:
                    continue
                y = 0.0
                for _ in range(len(boxes) + 2):
                    moved = False
                    for bx, by, bl, bw in boxes:
                        if x < bx + bl - _EPS and x + l > bx + _EPS and y < by + bw - _EPS and y + w > by + _EPS:
                            y = by + bw
                            moved = True
                    if not moved:
                        break
                if y + w > limit_w + _EPS:
                    continue
                score = (round(y, 3), round(x, 3), round(w, 3))
                if best is None or score < best[0]:
                    best = (score, x, y, l, w, unit_rotated)
        if best is None:
            failed.append(stack)
            continue
        _score, x, y, l, w, unit_rotated = best
        boxes.append((x, y, l, w))
        placed.append((stack, x, y, unit_rotated))
    return placed, failed


def _pack_rows(stacks: list[_Stack], container: ContainerProfile, config: LayerConfig,
               cross_first: bool = False, prefer_rotated: bool = False
               ) -> tuple[list[tuple[_Stack, float, float, bool]], list[_Stack]]:
    """Row (shelf) packing with one orientation per stack.

    MaxRects alone fragments a homogeneous set: fourteen 830x1000 units leave
    3 m² of slivers yet no 0.83 m² hole.  Two rows of seven use the width
    exactly.  This pass tries the uniform layouts that a rectangle splitter
    cannot discover, and is cheap enough to run alongside it.
    """
    along_limit = container.internal_width_mm if cross_first else container.internal_length_mm
    cross_limit = container.internal_length_mm if cross_first else container.internal_width_mm
    along = 0.0
    cross = 0.0
    row_cross = 0.0
    placed: list[tuple[_Stack, float, float, bool]] = []
    failed: list[_Stack] = []
    for stack in stacks:
        variants = [v for v in _variants(stack, config.allow_rotation)]
        if len(variants) > 1 and prefer_rotated:
            variants = variants[1:] + variants[:1]
        a, b, unit_rotated = variants[0]
        if cross_first:
            a, b = b, a
        if a > along_limit + _EPS or b > cross_limit + _EPS:
            failed.append(stack)
            continue
        if along + a > along_limit + _EPS:
            # Start a new row.
            cross += row_cross
            along = 0.0
            row_cross = 0.0
        if cross + b > cross_limit + _EPS:
            failed.append(stack)
            continue
        x, y = (cross, along) if cross_first else (along, cross)
        placed.append((stack, x, y, unit_rotated))
        along += a
        row_cross = max(row_cross, b)
    return placed, failed


def _pack_stacks(stacks: list[_Stack], container: ContainerProfile,
                 config: LayerConfig,
                 heuristic: str = "bssf") -> tuple[list[tuple[_Stack, float, float, bool]], list[_Stack]]:
    """MaxRects floor packing with a selectable placement heuristic."""
    free = [(0.0, 0.0, container.internal_length_mm, container.internal_width_mm)]
    placed: list[tuple[_Stack, float, float, bool]] = []
    failed: list[_Stack] = []
    for stack in stacks:
        best = None
        for l, w, unit_rotated in _variants(stack, config.allow_rotation):
            for fx, fy, fw, fh in free:
                if l > fw + _EPS or w > fh + _EPS:
                    continue
                score = _placement_score(heuristic, fw, fh, l, w, fx, fy)
                if best is None or score < best[0]:
                    best = (score, fx, fy, l, w, unit_rotated)
        if best is None:
            failed.append(stack)
            continue
        _score, x, y, l, w, unit_rotated = best
        free = _prune(_split_free(free, (x, y, l, w)))
        placed.append((stack, x, y, unit_rotated))
    return placed, failed


_REASON_SEPARATOR = "｜"


def _blocked_reason(code: str, message: str) -> str:
    """A reason a human can read and a caller can branch on."""
    return f"{code}{_REASON_SEPARATOR}{message}"


def _split_reason(reason: str) -> tuple[str | None, str]:
    code, separator, message = (reason or "").partition(_REASON_SEPARATOR)
    if separator and code.isupper() and "_" in code:
        return code, message
    return None, reason


def _emit(placed: list[tuple[_Stack, float, float, bool]],
          unplaced_stacks: list[_Stack],
          reasons: dict[str, str]) -> tuple[list[Placement], list[dict]]:
    out: list[Placement] = []
    for index, (stack, x, y, unit_rotated) in enumerate(placed, start=1):
        stack_id = f"NL{index:02d}"
        z = 0.0
        previous: str | None = None
        base_l = stack.bottom.width_mm if unit_rotated else stack.bottom.length_mm
        base_w = stack.bottom.length_mm if unit_rotated else stack.bottom.width_mm
        for tier, member in enumerate(stack.members):
            if unit_rotated:
                l, w = member.width_mm, member.length_mm
                rotated = not member.rotated
            else:
                l, w = member.length_mm, member.width_mm
                rotated = member.rotated
            px = x + (base_l - l) / 2
            py = y + (base_w - w) / 2
            warnings: list[str] = []
            if _mass_of(member.package) is None:
                warnings.append("缺少重量数据")
            if member.review_flag == "OVERSIZE_BASE_OVERRIDE":
                # Never a silent pass: the base below is at least the configured
                # area ratio wider, so the floor carries the load, but the piece
                # above is heavier and the top load is not evidenced.
                warnings.append(
                    "底面覆压放行：上层单件重量大于下层，因下层底面积显著更大而允许叠放；"
                    "顶面承压无书面证据，需人工确认（OVERSIZE_BASE_OVERRIDE）")
            out.append(Placement(
                cargo_id=member.package.cargo_id, x=round(px, 3), y=round(py, 3), z=round(z, 3),
                length_mm=l, width_mm=w, height_mm=member.height_mm, rotated=rotated,
                tier=tier, mass_basis=_mass_basis(member.package),
                gross_weight_kg=_verified_gross(member.package),
                planning_mass_kg=_mass_of(member.package),
                support_below=[previous] if previous else [],
                warnings=warnings, source_line_id=member.package.source_line_id,
                stack_id=stack_id,
            ))
            z += member.height_mm
            previous = member.package.cargo_id
    unplaced: list[dict] = []
    for stack in unplaced_stacks:
        for member in stack.members:
            cid = member.package.cargo_id
            reason = reasons.get(cid, "底层空间不足，未能放置")
            code, message = _split_reason(reason)
            unplaced.append({"cargo_id": cid, "code": code, "reason": message})
    return out, unplaced


def _exact_requirement(stack: _Stack, prefixes: list[str], policies: dict,
                       config: LayerConfig) -> int | None:
    if not config.enforce_exact_layers:
        return None
    required = []
    for member in stack.members:
        _low, _high, exact = _layer_limits(member.package, prefixes, policies, config)
        if exact is not None:
            required.append(int(exact))
    return max(required) if required else None


def _min_requirement(stack: _Stack, prefixes: list[str], policies: dict,
                     config: LayerConfig) -> int | None:
    """The tallest floor any member of this stack demands."""
    required = []
    for member in stack.members:
        minimum, _high, _exact = _layer_limits(member.package, prefixes, policies, config)
        if minimum is not None:
            required.append(int(minimum))
    return max(required) if required else None


def _can_split(stack: _Stack, prefixes: list[str], policies: dict,
               config: LayerConfig) -> bool:
    """Splitting a stack into singles is only legal when no layer rule is broken."""
    if stack.layers <= 1:
        return False
    for member in stack.members:
        policy = policy_for(_group_of_package(member.package, prefixes), policies)
        if config.enforce_exact_layers and policy.exact_layers is not None:
            return False
    return True


def _attempt(stacks: list[_Stack], container: ContainerProfile, config: LayerConfig,
             prefixes: list[str], policies: dict,
             reasons: dict[str, str], packer) -> tuple:
    """Pack once; when stacks do not fit, break the splittable ones into singles."""
    placed, failed = packer(stacks)
    if not failed:
        return placed, []
    kept = [s for s in stacks if all(s is not f for f in failed)]
    expanded = list(kept)
    rejected: list[_Stack] = []
    for stack in failed:
        if _can_split(stack, prefixes, policies, config):
            for member in stack.members:
                expanded.append(_Stack(members=[member]))
        else:
            rejected.append(stack)
    placed, failed_again = packer(expanded)
    return placed, rejected + failed_again


def build_stacks(packages: list[CargoPackage], config: LayerConfig | None = None,
                 container_height_mm: float | None = None
                 ) -> tuple[list["_Stack"], dict[str, str]]:
    """Phases A-D: build every legal stack, without touching the floor.

    Exposed so the multi-container layer and the tests can inspect the stack
    plan (and its layer composition) separately from the floor packing.
    """
    cfg = config or LayerConfig()
    cfg.validate()
    prefixes = cfg.prefixes()
    policies = cfg.policies()
    height_limit = effective_height_limit_mm(
        container_height_mm, cfg.hard_height_limit_mm, cfg.preferred_height_mm)

    usable: list[CargoPackage] = []
    blocked: dict[str, str] = {}
    for p in packages:
        if not (p.length_mm and p.width_mm and p.height_mm) or min(
                p.length_mm or 0, p.width_mm or 0, p.height_mm or 0) <= 0:
            blocked[p.cargo_id] = "尺寸不完整，无法排布"
            continue
        if height_limit is not None and p.height_mm > height_limit + _EPS:
            blocked[p.cargo_id] = (
                f"单件高度 {p.height_mm:g}mm 超过客户硬高度上限 {height_limit:g}mm，不可装载")
            continue
        usable.append(p)

    # --- 0. pairing stage (opt-in) ---------------------------------------
    # Membership is decided first, layers second.  With the default
    # ``mass_first`` this block does nothing and every historical result stands.
    # ``pairing_notes`` records why a neighbour pair was skipped
    # (PAIR_FOOTPRINT_GAP / PAIR_PHYSICS_REFUSED); tests and the analysis scripts
    # read it, and the pieces involved simply continue into the normal passes.
    stacks: list[_Stack] = []
    pairing_notes: dict[str, str] = {}
    if cfg.pairing_mode == "id_adjacent" and len(usable) >= 2:
        paired, remaining, pairing_notes = _pair_by_id(usable, cfg, prefixes, policies,
                                                       height_limit)
        stacks.extend(paired)
        usable = remaining

    # --- A. one chain per footprint class --------------------------------
    by_class: dict[tuple[float, float], list[CargoPackage]] = {}
    for p in usable:
        by_class.setdefault(_footprint_key(p), []).append(p)
    # How many of this footprint the shipment actually holds.  A lower bound of
    # "stack at least two high" cannot be met by a class that only has one
    # carton in it, and refusing that carton would throw away freight the rules
    # never meant to exclude — it says "when you stack these, go two high".
    class_totals = {key: len(items) for key, items in by_class.items()}

    for _key, members in sorted(by_class.items(), key=lambda kv: (-kv[0][0] * kv[0][1], kv[0])):
        # Heaviest first so the heavy piece lands at the bottom.
        members.sort(key=lambda p: (-(_mass_of(p) or 0.0), p.cargo_id))
        pool = list(members)
        # Share the class out evenly instead of filling the first stack to its
        # ceiling.  Only the lower bound matters here: a class with no
        # ``min_layers`` keeps the old fill-to-cap behaviour (floor defaults 1).
        _low, _high, _exact = _layer_limits(members[0], prefixes, policies, cfg)
        class_cap = int(cfg.target_layers)
        if _exact is not None:
            class_cap = min(class_cap, int(_exact))
        if _high is not None:
            class_cap = min(class_cap, int(_high))
        class_floor = int(_low) if _low is not None else 1
        while pool:
            seed = pool.pop(0)
            budget = _balanced_layers(len(pool) + 1, class_cap, class_floor,
                                      cfg.stack_fill_strategy)
            stack = _grow_stack(seed, pool, cfg, prefixes, policies, height_limit, budget)
            if stack is None:
                blocked[seed.cargo_id] = "没有合法摆放方向"
                continue
            stacks.append(stack)

    # --- B. pair leftover singles across classes -------------------------
    if cfg.merge_singles:
        singles = [s for s in stacks if s.layers == 1]
        stacks = [s for s in stacks if s.layers > 1]
        singles.sort(key=lambda s: -(s.foot[0] * s.foot[1]))
        consumed: set[int] = set()
        for i, bottom in enumerate(singles):
            if i in consumed:
                continue
            for j in range(i + 1, len(singles)):
                if j in consumed:
                    continue
                top = singles[j]
                ok, reason = _can_stack_on(bottom, top.bottom.package, cfg, prefixes,
                                           policies, height_limit)
                if not ok:
                    continue
                orientation = _best_orientation_pair(bottom.members[-1], top.bottom.package,
                                                     height_limit, bottom.height_mm,
                                                     cfg.allow_rotation)
                if orientation is None:
                    continue
                l, w, h, rotated = orientation
                review = ("OVERSIZE_BASE_OVERRIDE"
                          if reason == "OVERSIZE_BASE_OVERRIDE" else "")
                bottom.members.append(_Member(top.bottom.package, l, w, h, rotated, review))
                consumed.add(j)
                break
        stacks.extend(s for i, s in enumerate(singles) if i not in consumed)

    # --- C. put a leftover single on top of an existing stack ------------
    if cfg.top_off_singles:
        singles = [s for s in stacks if s.layers == 1]
        others = [s for s in stacks if s.layers > 1]
        still: list[_Stack] = []
        for single in singles:
            package = single.bottom.package
            best = None
            for target in others:
                ok, reason = _can_stack_on(target, package, cfg, prefixes, policies,
                                           height_limit)
                if not ok:
                    continue
                orientation = _best_orientation_pair(target.members[-1], package, height_limit,
                                                     target.height_mm, cfg.allow_rotation)
                if orientation is None:
                    continue
                l, w, h, rotated = orientation
                waste = (target.members[-1].length_mm * target.members[-1].width_mm) - (l * w)
                score = (round(waste, 3), target.cargo_ids())
                if best is None or score < best[0]:
                    best = (score, target, orientation, reason)
            if best is None:
                still.append(single)
                continue
            _score, target, (l, w, h, rotated), reason = best
            review = ("OVERSIZE_BASE_OVERRIDE" if reason == "OVERSIZE_BASE_OVERRIDE" else "")
            target.members.append(_Member(package, l, w, h, rotated, review))
        stacks = others + still

    # --- D. reject stacks that cannot satisfy a layer rule ----------------
    # "exactly two" and "at least two" are different sentences.  Until now only
    # the ceiling was read, so a lone carton that its own rule said must be
    # doubled was quietly counted as loaded.  A rejected stack keeps its reason,
    # and the reason carries a machine code so a caller can tell "no legal pair
    # exists" from "no floor space left".
    rejected: list[_Stack] = []
    for stack in list(stacks):
        required = _exact_requirement(stack, prefixes, policies, cfg)
        if required is not None and stack.layers != required:
            stacks.remove(stack)
            rejected.append(stack)
            for member in stack.members:
                if member.package.p_sales_exact_two_layers:
                    blocked[member.package.cargo_id] = _blocked_reason(
                        "PACKAGE_PAIR_NOT_FOUND",
                        f"P（双层）要求恰好 {required} 层，但没有找到合法配对件；"
                        "该件列为未装载，不以单层放行")
                else:
                    blocked[member.package.cargo_id] = _blocked_reason(
                        "EXACT_LAYERS_UNMET",
                        f"客户规则要求该组恰好 {required} 层，当前只凑成 {stack.layers} 层；"
                        "搜索未完成，非物理不可行")
            continue
        floor = _min_requirement(stack, prefixes, policies, cfg)
        available = class_totals.get(_footprint_key(stack.bottom.package), 0)
        if floor is not None and stack.layers < floor and available >= floor:
            stacks.remove(stack)
            rejected.append(stack)
            for member in stack.members:
                if member.package.p_sales_exact_two_layers:
                    blocked[member.package.cargo_id] = _blocked_reason(
                        "PACKAGE_PAIR_NOT_FOUND",
                        f"P（双层）要求恰好 {floor} 层，但没有找到合法配对件；"
                        "该件列为未装载，不以单层放行")
                else:
                    blocked[member.package.cargo_id] = _blocked_reason(
                        "MIN_LAYERS_UNMET",
                        f"客户规则要求至少 {floor} 层，当前只凑成 {stack.layers} 层；"
                        "该件列为未装载")
    return stacks, blocked


def solve_layers(packages: list[CargoPackage], container: ContainerProfile,
                 config: LayerConfig | None = None,
                 preference: dict | None = None) -> SolveResult:
    """Solve one container, honouring the customer's same-size preference.

    Phase A always builds one chain per footprint class, so identical cartons
    stack with each other first.  What ``same_size_stacking="preferred"`` adds is
    the refusal to *then* mix sizes into those chains: phases B and C exist to
    save floor slots by putting a smaller single on top of a bigger one, and a
    customer who wants same sizes stacked together would rather keep that floor
    clear than see a 1550 mm case on a 1740 mm one.

    The preference must not cost space, though -- that is what "尽量" means.  The
    strict pass runs first; it stays the answer when it places everything, and
    only when it leaves cargo on the floor does the mixing pass get a chance, and
    then only if it actually places more.

    ``same_size_stacking="only"`` has no such trade-off to make.  It is a hard
    filter inside ``_can_stack_on``, so the mixing passes run and simply find
    nothing: a 1550 mm case may not sit on a 1740 mm one at any point, and cargo
    that ends up on the floor is reported as unplaced rather than quietly
    stacked on the wrong size.  One pass, no fallback -- a fallback here would be
    the rule being broken exactly when it is inconvenient.
    """
    cfg = config or LayerConfig()
    cfg.validate()
    if cfg.same_size_stacking != "preferred":
        return _solve_once(packages, container, cfg, preference)

    strict_cfg = replace(cfg, merge_singles=False, top_off_singles=False)
    strict = _solve_once(packages, container, strict_cfg, preference)
    if len(strict.placements) >= _placeable_count(packages, strict_cfg, container):
        return strict
    mixed = _solve_once(packages, container, cfg, preference)
    return mixed if len(mixed.placements) > len(strict.placements) else strict


def _placeable_count(packages: list[CargoPackage], config: LayerConfig,
                     container: ContainerProfile) -> int:
    """How many packages could physically be placed, before any floor packing.

    Used only to decide whether the same-size-only pass came up short.  A piece
    with no dimensions, or one taller than the effective cap, was never going to
    be placed by either pass, so counting it as "missing" would make the strict
    result look incomplete and force a pointless fallback.
    """
    limit = effective_height_limit_mm(
        container.internal_height_mm, config.hard_height_limit_mm, config.preferred_height_mm)
    count = 0
    for package in packages:
        dims = (package.length_mm, package.width_mm, package.height_mm)
        if not all(dims) or min(dims) <= 0:
            continue
        if limit is not None and package.height_mm > limit + _EPS:
            continue
        count += 1
    return count


def _preference_orders(preference: dict) -> list:
    """Extra floor-packing orders derived from an operator preference.

    All packers below fill from x=0 forward (the container front), so the order
    a stack is handed to the packer is what decides whether it ends up deep
    inside or next to the doors.  Two orders are enough to express both
    directions: the pieces wanted at the door go last, the pieces wanted deep
    inside go first.  Nothing else about the candidate is changed -- every
    legality check still runs unchanged.

    Only used when a preference was supplied; with none, the historical order
    list is used verbatim.
    """
    if not preference:
        return []
    door = set(preference.get("door_ids") or ())
    inner = set(preference.get("inner_ids") or ())
    out: list = []

    def hits(stack: "_Stack", ids: set[str]) -> bool:
        return any(cid in ids for cid in stack.cargo_ids())

    if door:
        out.append(lambda s: (1 if hits(s, door) else 0,
                              -(s.foot[0] * s.foot[1]), s.cargo_ids()))
    if inner:
        out.append(lambda s: (0 if hits(s, inner) else 1,
                              -(s.foot[0] * s.foot[1]), s.cargo_ids()))
    return out


def _preference_measure(placed: list[tuple["_Stack", float, float, bool]],
                        container_length_mm: float | None,
                        preference: dict | None) -> tuple[int, float]:
    """``(preferred packages on board, how close they are to their end)``.

    Measured from the emitted coordinates, not from the input order: a stack
    handed to the packer first can still be pushed away by an earlier column, so
    the only honest check is where it landed.  The score is 0..1, larger better,
    averaged over the pieces the preference actually names.

    The count is separate and comes first.  Without it a layout that drops the
    very piece it was asked to place could score better than one that carries
    it -- "put the big case by the door" must never be answered by leaving the
    big case behind.
    """
    if not preference or not container_length_mm:
        return 0, 0.0
    door = set(preference.get("door_ids") or ())
    inner = set(preference.get("inner_ids") or ())
    if not door and not inner:
        return 0, 0.0
    length = float(container_length_mm)
    total = 0.0
    counted = 0
    for stack, x, _y, rotated in placed:
        base = stack.foot[1] if rotated else stack.foot[0]
        progress = min(1.0, max(0.0, (x + base) / length))
        for cid in stack.cargo_ids():
            if cid in door:
                total += progress
                counted += 1
            elif cid in inner:
                total += 1.0 - progress
                counted += 1
    return counted, (total / counted if counted else 0.0)


def _preference_score(placed: list[tuple["_Stack", float, float, bool]],
                      container_length_mm: float | None,
                      preference: dict | None) -> float:
    """The 0..1 distance term alone, for callers that only need the score."""
    return _preference_measure(placed, container_length_mm, preference)[1]


def _rank_layout(score: tuple, placed: list[tuple["_Stack", float, float, bool]],
                 container: ContainerProfile, preference: dict | None) -> tuple:
    """Insert the preference terms straight after the hard package count.

    Position matters: ``score[0]`` is how many packages the layout carries and
    the next key is how many of the *preferred* packages it carries, so the
    preference can only ever decide between two layouts that already carry the
    same cargo -- and it can never be satisfied by leaving its own target on the
    quay.  Balance and compactness stay behind both: a box loaded in a
    preference order is not worth a worse centre of gravity.
    """
    if not preference:
        return score
    kept, value = _preference_measure(placed, container.internal_length_mm, preference)
    return score[:1] + (kept, round(value, 6)) + score[1:]


def _solve_once(packages: list[CargoPackage], container: ContainerProfile,
                config: LayerConfig,
                preference: dict | None = None) -> SolveResult:
    cfg = config or LayerConfig()
    cfg.validate()
    prefixes = cfg.prefixes()
    policies = cfg.policies()
    container_limit = effective_height_limit_mm(
        container.internal_height_mm, cfg.hard_height_limit_mm, cfg.preferred_height_mm)
    # Stacks are built against the customer cap only; the container ceiling is
    # enforced again when the stack is emitted, because a container pick that
    # the customer cap allowed may still not fit this particular box.
    stacks, blocked = build_stacks(packages, cfg, container.internal_height_mm)

    # --- E. pack the floor: several orders x several heuristics ----------
    orders = _preference_orders(preference) + [
        lambda s: (-(s.foot[0] * s.foot[1]), -s.height_mm, -s.mass_kg, s.cargo_ids()),
        lambda s: (-max(s.foot), -min(s.foot), -s.height_mm),
        lambda s: (-s.height_mm, -(s.foot[0] * s.foot[1])),
        lambda s: (-s.mass_kg, -(s.foot[0] * s.foot[1])),
        lambda s: (-s.foot[1], -s.foot[0]),
        lambda s: (-s.layers, -(s.foot[0] * s.foot[1])),
        lambda s: (-(s.foot[0] + s.foot[1]), -(s.foot[0] * s.foot[1])),
        lambda s: (-min(s.foot), -max(s.foot)),
        lambda s: (-(s.foot[0] * s.foot[1] * s.layers),),
        lambda s: (-s.foot[0], -s.foot[1]),
    ]
    heuristics = ("bssf", "baf", "bl", "bssf_long")
    packers = [
        (lambda st, h=h: _pack_stacks(st, container, cfg, h)) for h in heuristics
    ] + [
        (lambda st, cf=cf, pr=pr: _pack_rows(st, container, cfg, cf, pr))
        for cf in (False, True) for pr in (False, True)
    ] + [
        (lambda st: _pack_blf(st, container, cfg)),
    ]
    total_layers = sum(s.layers for s in stacks)
    dense = bool(cfg.dense_arrangement)
    best_placements: list[Placement] = []
    best_unplaced: list[dict] = []
    best_score: tuple = _rank_layout(
        _layout_score([], container.internal_width_mm, dense), [], container, preference)
    for key in orders:
        ordered = sorted(stacks, key=key)
        for packer in packers:
            placed, failed = _attempt(ordered, container, cfg, prefixes, policies,
                                      blocked, packer)
            placements, unplaced = _emit(placed, failed, blocked)
            score = _rank_layout(
                _layout_score(placed, container.internal_width_mm, dense),
                placed, container, preference)
            if score > best_score:
                best_score = score
                best_placements = placements
                best_unplaced = unplaced
            # With a preference in play the first layout that fits everything is
            # only the *first* answer, not the best one: the search keeps looking
            # so the preference can actually choose among legal layouts.  With no
            # preference the historical early exit is unchanged.
            if len(placements) == total_layers and not preference:
                break
        if len(best_placements) == total_layers and not preference:
            break

    # --- F. local search: promote the stacks that failed to the front -----
    # Floor packing is order-sensitive.  When a stack does not fit, trying the
    # same packers with that stack moved first explores a different family of
    # layouts.  Deterministic, bounded, and only run when something is left over.
    if len(best_placements) < total_layers:
        order = sorted(stacks, key=orders[0])
        for _round in range(8):
            if len(best_placements) >= total_layers:
                break
            improved = False
            for packer in packers:
                placed, failed = _attempt(order, container, cfg, prefixes, policies,
                                          blocked, packer)
                if not failed:
                    continue
                placements, unplaced = _emit(placed, failed, blocked)
                score = _rank_layout(
                    _layout_score(placed, container.internal_width_mm, dense),
                    placed, container, preference)
                if score > best_score:
                    best_score = score
                    best_placements = placements
                    best_unplaced = unplaced
                    improved = True
                if failed:
                    failed_ids = {id(s) for s in failed}
                    order = [s for s in order if id(s) in failed_ids] + [
                        s for s in order if id(s) not in failed_ids]
                    break
            if not improved and _round > 2:
                break

    # --- G. seeded restarts: the last resort for a tight floor -----------
    # Bottom-left fill is order sensitive.  Four thousand seeded shuffles are
    # cheap (a few seconds) and deterministic, and they are what turns a 14-unit
    # near miss into the 15-unit interlocked load.  Never runs when the floor
    # already took everything.
    if len(best_placements) < total_layers and cfg.random_restarts > 0:
        rng = random.Random(cfg.random_seed)
        for _ in range(int(cfg.random_restarts)):
            order = list(stacks)
            rng.shuffle(order)
            placed, failed = _pack_blf(order, container, cfg)
            placements, unplaced = _emit(placed, failed, blocked)
            score = _rank_layout(
                _layout_score(placed, container.internal_width_mm, dense),
                placed, container, preference)
            if score > best_score:
                best_score = score
                best_placements = placements
                best_unplaced = unplaced
            if len(best_placements) >= total_layers:
                break

    placed_ids = {p.cargo_id for p in best_placements}
    reported = {u["cargo_id"] for u in best_unplaced}
    for p in packages:
        if p.cargo_id in placed_ids or p.cargo_id in reported:
            continue
        code, message = _split_reason(blocked.get(p.cargo_id, ""))
        best_unplaced.append({"cargo_id": p.cargo_id, "code": code,
                              "reason": message or "未能在集装箱内找到合法位置"})

    occ_l = max((p.x + p.length_mm for p in best_placements), default=0)
    occ_w = max((p.y + p.width_mm for p in best_placements), default=0)
    used_volume = sum(p.length_mm * p.width_mm * p.height_mm for p in best_placements) / 1e9
    return SolveResult(
        placements=best_placements, unplaced=best_unplaced,
        occupied_length_mm=round(occ_l, 1), occupied_width_mm=round(occ_w, 1),
        used_volume_m3=round(used_volume, 4),
        heuristic=("N-layer constraint-aware: per-footprint-class chains, 100% support, "
                   "heavy below, customer exact/max layers, hard height cap, MaxRects floor"),
        stacking_requested=True,
        stacked_count=sum(1 for p in best_placements if p.tier > 0),
    )


def _vertical_groups(placements: list[Placement]) -> list[list[Placement]]:
    """Rebuild every stack from the support relations, bottom first."""
    children: dict[str, list[Placement]] = {}
    for placement in placements:
        for support in placement.support_below:
            children.setdefault(support, []).append(placement)
    groups: list[list[Placement]] = []
    for root in placements:
        if root.support_below:
            continue
        members: list[Placement] = []
        pending = [root]
        while pending:
            current = pending.pop()
            members.append(current)
            pending.extend(children.get(current.cargo_id, []))
        members.sort(key=lambda p: p.z)
        groups.append(members)
    return groups


def same_size_report(placements: list[Placement], config: LayerConfig) -> dict:
    """How the same-size rule actually came out, read off the placements.

    ``preferred`` is allowed to leave mixed stacks behind -- that is what
    "尽量" means -- so those are counted and named rather than called errors.
    ``only`` may not, so anything mixed there is listed as a violation and the
    validator judges it separately from the coordinates.
    """
    groups = [group for group in _vertical_groups(placements) if len(group) > 1]
    tolerance = float(config.same_size_tolerance_mm or 0)
    mixed: list[dict] = []

    def edges(placement: Placement) -> list[float]:
        pair = [float(placement.length_mm), float(placement.width_mm)]
        if config.same_size_compare_orientation:
            pair.sort()
        return pair

    for group in groups:
        reference = edges(group[0])
        offenders = []
        for member in group[1:]:
            current = edges(member)
            # The same tolerance the search used, or the report would call a
            # pair mixed that the rule explicitly permits.
            if (abs(current[0] - reference[0]) > tolerance + _EPS
                    or abs(current[1] - reference[1]) > tolerance + _EPS):
                offenders.append(member)
        if offenders:
            sizes = sorted({f"{e[0]:g}×{e[1]:g}" for e in (edges(m) for m in group)})
            mixed.append({
                "stack_id": group[0].stack_id,
                "members": [member.cargo_id for member in group],
                "offending": [member.cargo_id for member in offenders],
                "sizes": sizes,
            })
    satisfied = len(groups) - len(mixed)
    return {
        "mode": config.same_size_stacking,
        "tolerance_mm": tolerance,
        "compare_orientation": bool(config.same_size_compare_orientation),
        "hard": config.same_size_stacking == "only",
        "stack_count": len(groups),
        "satisfied_stacks": satisfied,
        "mixed_stacks": len(mixed),
        "satisfied_ratio": round(satisfied / len(groups), 4) if groups else 1.0,
        "mixed": mixed,
        # Same-size only decides *who may sit on whom*.  Whether they may stack
        # at all is still decided by mass, support, layers and the height cap.
        "note": "同尺寸规则只决定谁可以和谁叠放；能否叠放仍由重量、支撑、层数与限高决定。"
                "本统计由求解器输出，validator 会从坐标独立复核。",
    }


def density_report(placements: list[Placement], enabled: bool) -> dict:
    """The compactness numbers the ``dense_arrangement`` objective ranks on.

    Computed from the final coordinates, not from the solver's own score, so the
    number in the report is the one the plan actually has.  Everything here is a
    two-dimensional floor estimate: layers do not consume floor, and the sum of
    disjoint empty regions is not a usable area when they are not connected.
    """
    floor = [p for p in placements if p.z <= _EPS]
    rects = [(p.x, p.y, p.length_mm, p.width_mm) for p in floor]
    max_x = max((r[0] + r[2] for r in rects), default=0.0)
    max_y = max((r[1] + r[3] for r in rects), default=0.0)
    covered = sum(r[2] * r[3] for r in rects)
    envelope = max_x * max_y
    unused = max(0.0, envelope - covered)
    return {
        "enabled": bool(enabled),
        "method": "HEURISTIC",
        "method_note": "启发式评分，不声称全局最优；只影响同样满足硬约束的方案之间的排序。",
        "floor_pieces": len(floor),
        "floor_covered_m2": round(covered / 1e6, 4),
        "envelope_length_mm": round(max_x, 1),
        "envelope_width_mm": round(max_y, 1),
        "envelope_m2": round(envelope / 1e6, 4),
        "unused_inside_envelope_m2": round(unused / 1e6, 4),
        "floor_coverage_ratio": round(covered / envelope, 4) if envelope else 0.0,
        "empty_regions": _fragments(rects, max_x, max_y),
        "area_note": "二维底面估计；不相连的空白区不得相加当作可用面积。",
    }


def strategy_block(config: LayerConfig, container: ContainerProfile) -> dict:
    limit = effective_height_limit_mm(
        container.internal_height_mm, config.hard_height_limit_mm, config.preferred_height_mm)
    return {
        "strategy_code": STRATEGY_CODE,
        "algorithm_version": ALGORITHM_VERSION,
        "target_layers": config.target_layers,
        "priority": "CHAIN_PER_FOOTPRINT_CLASS",
        "priority_note": "同底面积成链、重货在下、100% 支撑；客户层数与硬高度逐层生效",
        "allow_rotation": config.allow_rotation,
        "min_support_ratio": config.min_support_ratio,
        "trial_mode": config.trial_mode,
        "container_height_mm": container.internal_height_mm,
        "hard_height_limit_mm": config.hard_height_limit_mm,
        "preferred_height_mm": config.preferred_height_mm,
        "effective_height_limit_mm": limit,
        "height_limit_source": "CUSTOMER_HARD_LIMIT" if (
            config.hard_height_limit_mm is not None
            and round(limit or 0, 3) == round(float(config.hard_height_limit_mm), 3)
        ) else "CONTAINER_INTERNAL",
        "stack_matrix_source": "CUSTOMER_PROFILE" if config.stack_compatibility else "NONE",
        "stack_groups": sorted(config.stack_compatibility.keys()),
        "same_size_stacking": config.same_size_stacking,
        "same_size": {
            "mode": config.same_size_stacking,
            "tolerance_mm": config.same_size_tolerance_mm,
            "compare_orientation": config.same_size_compare_orientation,
            "hard": config.same_size_stacking == "only",
            "orientation_note": "长宽互换视为同尺寸；高度不参与同尺寸比较。",
        },
        "dense_arrangement": config.dense_arrangement,
        "pairing": {
            "mode": config.pairing_mode,
            "footprint_ratio": float(config.pairing_footprint_ratio),
            "note": ("按编号相邻配对，再按物理判据决定上下层"
                     if config.pairing_mode == "id_adjacent"
                     else "历史口径：同规格按重量优先成垛"),
        },
        "physical_relaxations": {
            "mass_inversion_tolerance_pct": config.mass_inversion_tolerance_pct,
            "enforce_volume_monotonic": config.enforce_volume_monotonic,
            "oversize_base_area_ratio": config.oversize_base_area_ratio,
            "note": "重量倒挂容差与底面覆压放行均为客户档案口径；"
                    "底面覆压的每一层都会写入 warnings，不得当作承压合格。",
        },
        "stack_fill_strategy": config.stack_fill_strategy,
        "stack_fill_note": ("先填满每垛至层数上限，余数留作落单件，交给跨组搭配" 
                            if config.stack_fill_strategy == "fill_first"
                            else "按占地面积类内平均分配层数"),
    }
