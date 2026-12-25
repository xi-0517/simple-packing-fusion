"""Shared-load layer packing: bridge a wide package over several level tops.

Why this exists
---------------
Plain ``layer`` packing can only put an upper package on **one** lower top face
whose rectangle fully contains it.  A large, light package (e.g. 2500x1500 mm,
900 kg) can be wider than any single top face, yet still be physically placeable
if two *level, gap-free* top faces together carry it.  That is the everyday
loading trick of bridging one crate across two neighbours.

This is an independent strategy, **not** a rescue pass on a finished ``layer``
solution: the layer heuristic fills every heavy base's top face with small
cartons before anyone gets to ask whether that face was needed as a bridge deck.
Here the search runs in three explicit phases so a deck can actually exist:

1. ``bases``   -- large-footprint packages go onto the floor first and are kept
   free of small cartons;
2. ``bridges`` -- overflow large packages are placed on a single top face, or
   across two or more level, contiguous top faces, or (when no level pair
   exists) by lifting a free-standing floor package onto a shorter neighbour
   to *make* a level pair;
3. ``fill``    -- only now are the remaining small packages packed into floor
   gaps and free top faces.

Nothing here guesses a weight or invents a bearing capacity:

* supporting top faces must sit at the same height (within the float guard) and
  be contiguous, and their union must fully cover the upper package's footprint;
* the upper weight is split by **contact area** across the supporters;
* each supporter -- and every package above it in the support chain -- must
  still satisfy the module's absolute 25 kg rule; a declared lower top-load
  rating, when present, is enforced as a stricter ceiling;
* height, door and payload limits are unchanged;
* nothing is ever stacked on top of a shared bridge (conservative: its top is
  near the height ceiling and its multi-point support chain is already complex).

Shared loads are recorded as an *additive* structure (``SharedLoad``) rather
than being forced into the single-parent ``Node`` tree.  The tree stays a
truthful single-parent model for ordinary stacks.  If no legal bridge exists,
the package stays unplaced -- exactly like every other strategy here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..loading.container_specs import ContainerProfile
from .layer_packing import (
    LAYER_ORDER_VARIANTS, _balance_key, _floor_candidates, _order,
    _overlaps, _reason_for,
)
from .models import Node, SimplePackage, Stack, stack_bounds, stack_weight
from .packing import ContainerLoad, PackAttempt, PlacedStack
from .rules import (
    EPS,
    SUPPORT_EVIDENCE_DIMENSION,
    UPPER_LOAD_TOLERANCE_KG,
)
from .stacking import Rect, _first_fit


# ---------------------------------------------------------------------------
# reported structures (consumed by the orchestration layer)
# ---------------------------------------------------------------------------
@dataclass
class SharedSupport:
    """One lower face carrying part of a bridged package."""

    package_id: str
    contact_mm2: float
    share_kg: float


@dataclass
class SharedLoad:
    """A package bridging several level top faces at one height."""

    package_id: str
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    rotated: bool
    x: float
    y: float
    supports: list[SharedSupport] = field(default_factory=list)
    weight_kg: float | None = None
    container_index: int = 0
    warnings: list[str] = field(default_factory=list)
    #: Set when a floor package was lifted onto a neighbour to level the tops.
    lift: dict | None = None

    @property
    def contact_total_mm2(self) -> float:
        return sum(s.contact_mm2 for s in self.supports)

    def to_dict(self) -> dict:
        data = {
            "package_id": self.package_id,
            "container_index": self.container_index,
            "placement": {
                "x": round(self.x, 3), "y": round(self.y, 3),
                "z": round(self.z_mm, 3),
                "length_mm": round(self.length_mm, 3),
                "width_mm": round(self.width_mm, 3),
                "height_mm": round(self.height_mm, 3),
                "rotated": bool(self.rotated),
            },
            "weight_kg": self.weight_kg,
            "support_split": [
                {
                    "package_id": s.package_id,
                    "contact_m2": round(s.contact_mm2 / 1e6, 4),
                    "share_kg": round(s.share_kg, 3),
                    "contact_ratio": round(
                        s.contact_mm2 / self.contact_total_mm2, 4)
                    if self.contact_total_mm2 else None,
                }
                for s in self.supports
            ],
            "support_mode": "shared_load_area_split",
            "warnings": list(self.warnings),
        }
        if self.lift is not None:
            data["lift"] = self.lift
        return data


# ---------------------------------------------------------------------------
# solver-internal placement record
# ---------------------------------------------------------------------------
@dataclass
class _Placed:
    """One physically placed package in world coordinates inside a container."""

    package: SimplePackage
    x: float
    y: float
    z: float
    length: float
    width: float
    height: float
    rotated: bool
    #: Single parent for an ordinary stack; a list for the *reverse* index only
    #: (a shared bridge stores every supporter here, but is kept out of the tree).
    parents: list[str] = field(default_factory=list)
    #: For a shared bridge: supporter id -> kg assigned by contact area.
    share: dict[str, float] = field(default_factory=dict)
    is_bridge: bool = False
    tier: int = 0
    stack_id: str | None = None
    lift: dict | None = None

    @property
    def pid(self) -> str:
        return self.package.package_id

    @property
    def top(self) -> float:
        return self.z + self.height

    @property
    def weight(self) -> float:
        return self.package.weight_kg or 0.0


# ---------------------------------------------------------------------------
# pure geometry helpers
# ---------------------------------------------------------------------------
def _union_covers(rects: list[Rect], px: float, py: float,
                  length: float, width: float) -> tuple[bool, list[float]]:
    """Exact coverage test of a footprint by the union of axis-aligned rects.

    Returns ``(covers, contacts)`` where ``contacts[i]`` is the area of
    ``rects[i]`` that actually lies under the target footprint.  The service
    re-runs this from the final coordinates, so a solver bug cannot hide.
    """
    target = Rect(px, py, length, width)
    xs = {target.x, target.x + target.l}
    ys = {target.y, target.y + target.w}
    for r in rects:
        xs.update((r.x, r.x + r.l))
        ys.update((r.y, r.y + r.w))
    xs_sorted = sorted(x for x in xs if target.x - EPS <= x <= target.x + target.l + EPS)
    ys_sorted = sorted(y for y in ys if target.y - EPS <= y <= target.y + width + EPS)
    contacts = [0.0] * len(rects)
    for i in range(len(xs_sorted) - 1):
        x0, x1 = xs_sorted[i], xs_sorted[i + 1]
        if x1 - x0 <= EPS:
            continue
        for j in range(len(ys_sorted) - 1):
            y0, y1 = ys_sorted[j], ys_sorted[j + 1]
            if y1 - y0 <= EPS:
                continue
            for k, r in enumerate(rects):
                if (x0 >= r.x - EPS and x1 <= r.x + r.l + EPS
                        and y0 >= r.y - EPS and y1 <= r.y + r.w + EPS):
                    contacts[k] += (x1 - x0) * (y1 - y0)
                    break
    covered = abs(sum(contacts) - length * width) <= 1.0
    if not covered:
        return False, contacts
    if any(c <= 1.0 for c in contacts):
        # A face with no unique contact is not a supporter; keep the verdict
        # strict so every listed supporter really carries a positive share.
        return False, contacts
    return True, contacts


def _contiguous(rects: list[Rect]) -> bool:
    """Faces must join along an edge, not merely touch at a point or overlap."""
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            ox = min(a.x + a.l, b.x + b.l) - max(a.x, b.x)
            oy = min(a.y + a.w, b.y + b.w) - max(a.y, b.y)
            if ox > EPS and oy > EPS:
                return False  # real 2-D overlap is not a clean edge join
            if ox > EPS and oy < -EPS:
                return False  # gap along y while aligned along x
            if oy > EPS and ox < -EPS:
                return False  # gap along x while aligned along y
            if abs(ox) <= EPS and abs(oy) <= EPS:
                return False  # point contact
    return True


def _subtract(free: list[Rect], used: Rect) -> list[Rect]:
    """Remove ``used`` from each rectangle in ``free`` (guillotine, 4 strips)."""
    out: list[Rect] = []
    for r in free:
        x0 = max(r.x, used.x)
        x1 = min(r.x + r.l, used.x + used.l)
        y0 = max(r.y, used.y)
        y1 = min(r.y + r.w, used.y + used.w)
        if x1 <= x0 + EPS or y1 <= y0 + EPS:
            out.append(r)
            continue
        if x0 > r.x + EPS:
            out.append(Rect(r.x, r.y, x0 - r.x, r.w))
        if r.x + r.l > x1 + EPS:
            out.append(Rect(x1, r.y, r.x + r.l - x1, r.w))
        if y0 > r.y + EPS:
            out.append(Rect(x0, r.y, x1 - x0, y0 - r.y))
        if r.y + r.w > y1 + EPS:
            out.append(Rect(x0, y1, x1 - x0, r.y + r.w - y1))
    return [r for r in out if r.l > 1.0 and r.w > 1.0]


# ---------------------------------------------------------------------------
# load bookkeeping over the internal placement list
# ---------------------------------------------------------------------------
def _by_id(pieces: list[_Placed]) -> dict[str, _Placed]:
    return {p.pid: p for p in pieces}


def _ancestors(pid: str, pieces: list[_Placed]) -> list[str]:
    result: list[str] = []
    seen = {pid}
    stack = list(_by_id(pieces).get(pid).parents or []) if _by_id(pieces).get(pid) else []
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        result.append(current)
        item = _by_id(pieces).get(current)
        if item:
            stack.extend(item.parents)
    return result


def _carried(pid: str, pieces: list[_Placed], seen: set[str] | None = None) -> float:
    """Weight currently resting on ``pid`` (bridge shares counted separately)."""
    seen = set() if seen is None else seen
    if pid in seen:
        return 0.0
    seen.add(pid)
    total = 0.0
    for other in pieces:
        if pid not in other.parents:
            continue
        if other.is_bridge:
            total += other.share.get(pid, 0.0)
        else:
            total += other.weight + _carried(other.pid, pieces, seen)
    return total


def _limit(item: _Placed) -> float:
    """Strictest ceiling this package may carry: 25 kg rule and declared cap."""
    limit = item.weight + UPPER_LOAD_TOLERANCE_KG
    declared = item.package.declared_top_load_kg
    if declared is not None and 0 <= declared < limit:
        limit = declared
    return limit


def _free_faces(pieces: list[_Placed]) -> dict[str, tuple[float, list[Rect]]]:
    """Uncovered top faces, keyed by owner id, with the world height.

    A shared bridge never offers its own top as a deck: its top sits close to
    the height ceiling and its support chain is already multi-point.
    """
    faces: dict[str, tuple[float, list[Rect]]] = {}
    for item in pieces:
        if item.is_bridge:
            continue
        free = [Rect(item.x, item.y, item.length, item.width)]
        for other in pieces:
            if other is item or not other.parents:
                continue
            # A bridge does not *offer* a deck of its own, but it DOES cover
            # part of each supporter's face and must be subtracted from it.
            if abs(other.z - item.top) > 0.5:
                continue
            x0 = max(item.x, other.x)
            x1 = min(item.x + item.length, other.x + other.length)
            y0 = max(item.y, other.y)
            y1 = min(item.y + item.width, other.y + other.width)
            if x1 > x0 + EPS and y1 > y0 + EPS:
                free = _subtract(free, Rect(x0, y0, x1 - x0, y1 - y0))
        if free:
            faces[item.pid] = (item.top, free)
    return faces


def _floor_boxes(pieces: list[_Placed]) -> list[tuple[float, float, float, float]]:
    return [(p.x, p.y, p.length, p.width) for p in pieces if p.z <= EPS]


def _free_standing(item: _Placed, pieces: list[_Placed]) -> bool:
    return not any(item.pid in other.parents for other in pieces)


# ---------------------------------------------------------------------------
# placement attempts (all independently re-check the 25 kg rule)
# ---------------------------------------------------------------------------
def _place_on_floor(package: SimplePackage, pieces: list[_Placed],
                    container: ContainerProfile, door_width: float,
                    stack_id: str) -> _Placed | None:
    boxes = _floor_boxes(pieces)
    orientations = (False, True) if package.can_rotate_90 else (False,)
    best: tuple[tuple[float, float], float, float, bool] | None = None
    for rotated in orientations:
        length = package.width_mm if rotated else package.length_mm
        width = package.length_mm if rotated else package.width_mm
        if min(length, width) > door_width + EPS:
            continue
        for x, y in _floor_candidates(boxes, length, width, container):
            # ``_overlaps`` from layer_packing expects (x, y, l, w) tuples.
            if _overlaps(boxes, x, y, length, width):
                continue
            key = (y, x)
            if best is None or key < best[0]:
                best = (key, x, y, rotated)
    if best is None:
        return None
    _key, x, y, rotated = best
    length = package.width_mm if rotated else package.length_mm
    width = package.length_mm if rotated else package.width_mm
    return _Placed(package, x, y, 0.0, length, width,
                   float(package.height_mm), rotated, stack_id=stack_id)


def _try_single_top(package: SimplePackage, pieces: list[_Placed],
                    height_limit: float, rejections: list[dict]) -> _Placed | None:
    """First free face that fully carries ``package`` under every rule."""
    if not package.weight_known:
        return None
    weight = package.weight_kg or 0.0
    index = _by_id(pieces)
    for owner_id, (top_z, free) in _free_faces(pieces).items():
        owner = index.get(owner_id)
        if owner is None:
            continue
        fit = _first_fit(free, package)
        if fit is None:
            continue
        if top_z + package.height_mm > height_limit + EPS:
            continue
        chain = [owner_id] + _ancestors(owner_id, pieces)
        blocked = False
        for node_id in chain:
            node = index.get(node_id)
            if node and _carried(node_id, pieces) + weight > _limit(node) + EPS:
                blocked = True
                break
        if blocked:
            rejections.append({
                "code": "UPPER_LOAD_EXCEEDED",
                "package_id": package.package_id,
                "candidate_support": owner_id,
                "upper_total_weight_kg": round(_carried(owner_id, pieces) + weight, 3),
                "limit_kg": round(_limit(owner), 3),
                "message": f"{package.package_id} 叠到 {owner_id} 后超过 25 kg 规则",
            }) if len(rejections) < 200 else None
            continue
        length = package.width_mm if fit.rotated else package.length_mm
        width = package.length_mm if fit.rotated else package.width_mm
        return _Placed(
            package, fit.rect.x, fit.rect.y, top_z, length, width,
            float(package.height_mm), fit.rotated,
            parents=[owner_id], tier=owner.tier + 1,
        )
    return None


def _bridge_on_faces(package: SimplePackage,
                     faces: list[tuple[_Placed, Rect, float]],
                     height_limit: float,
                     pieces: list[_Placed]) -> tuple[_Placed, SharedLoad] | None:
    """Try to bridge ``package`` across ``faces`` already at the same height."""
    if not package.weight_known or len(faces) < 2:
        return None
    weight = package.weight_kg or 0.0
    top_z = faces[0][2]
    if top_z + package.height_mm > height_limit + EPS:
        return None
    index = _by_id(pieces)
    orientations = [(False, package.length_mm, package.width_mm)]
    if package.can_rotate_90 and abs(package.length_mm - package.width_mm) > EPS:
        orientations.append((True, package.width_mm, package.length_mm))

    best: tuple[float, _Placed, SharedLoad] | None = None
    for rotated, length, width in orientations:
        xs = {0.0}
        ys = {0.0}
        for _owner, rect, _z in faces:
            xs.update((rect.x, rect.x + rect.l - length))
            ys.update((rect.y, rect.y + rect.w - width))
        for px in sorted(xs):
            for py in sorted(ys):
                if px < -EPS or py < -EPS:
                    continue
                contacting: list[tuple[_Placed, Rect, float]] = []
                for owner, rect, z in faces:
                    ix = max(0.0, min(px + length, rect.x + rect.l)
                             - max(px, rect.x))
                    iy = max(0.0, min(py + width, rect.y + rect.w)
                             - max(py, rect.y))
                    if ix * iy > 1.0:
                        contacting.append((owner, rect, ix * iy))
                if len(contacting) < 2:
                    continue
                rects = [c[1] for c in contacting]
                if not _contiguous(rects):
                    continue
                covered, contacts = _union_covers(rects, px, py, length, width)
                if not covered:
                    continue
                total_contact = sum(contacts)
                shares = [weight * c / total_contact for c in contacts]
                supports: list[SharedSupport] = []
                split: dict[str, float] = {}
                legal = True
                for (owner, _rect, _area), share, contact in zip(
                        contacting, shares, contacts):
                    chain = [owner.pid] + _ancestors(owner.pid, pieces)
                    for node_id in chain:
                        node = index.get(node_id)
                        if node and _carried(node_id, pieces) + share \
                                > _limit(node) + EPS:
                            legal = False
                            break
                    if not legal:
                        break
                    supports.append(SharedSupport(
                        package_id=owner.pid, contact_mm2=contact, share_kg=share))
                    # Two faces of one package are not expected, but if they
                    # occur the shares must still accumulate.
                    split[owner.pid] = split.get(owner.pid, 0.0) + share
                if not legal:
                    continue
                placed = _Placed(
                    package, px, py, top_z, length, width,
                    float(package.height_mm), rotated,
                    parents=[s.package_id for s in supports],
                    share=split, is_bridge=True,
                    tier=max((f[0].tier for f in contacting), default=0) + 1,
                )
                bridge = SharedLoad(
                    package_id=package.package_id, z_mm=top_z,
                    length_mm=length, width_mm=width,
                    height_mm=float(package.height_mm), rotated=rotated,
                    x=px, y=py, supports=supports, weight_kg=weight,
                    warnings=[
                        "共同承压：按接触面积分摊重量；25 kg 规则已逐承托件及"
                        "其上方链路校验，但多件共同受力、包装承压与现场绑扎"
                        "仍需人工确认",
                    ],
                )
                # Several positions can bridge legally.  Prefer the one that
                # leaves the largest *contiguous* free patch on the supporter
                # faces; a fragmented remainder wastes space for the small
                # cargo filled afterwards.  This is a search preference only.
                leftovers: list[Rect] = []
                for (owner, rect, _area), _share, contact in zip(
                        contacting, shares, contacts):
                    used = Rect(
                        max(px, rect.x), max(py, rect.y),
                        min(px + length, rect.x + rect.l) - max(px, rect.x),
                        min(py + width, rect.y + rect.w) - max(py, rect.y),
                    )
                    leftovers.extend(_subtract([rect], used))
                score = max((r.area for r in leftovers), default=0.0)
                if best is None or score > best[0] + EPS:
                    best = (score, placed, bridge)
    return None if best is None else (best[1], best[2])


def _try_shared_bridge(package: SimplePackage, pieces: list[_Placed],
                       height_limit: float) -> tuple[_Placed, SharedLoad] | None:
    """Bridge on top faces that are already level in the current layout."""
    faces = _free_faces(pieces)
    by_height: dict[float, list[tuple[_Placed, Rect, float]]] = {}
    for owner_id, (top_z, rects) in faces.items():
        owner = _by_id(pieces).get(owner_id)
        if owner is None:
            continue
        for rect in rects:
            by_height.setdefault(round(top_z, 6), []).append((owner, rect, top_z))
    for height, group in sorted(by_height.items(), reverse=True):
        if len(group) < 2 or height + package.height_mm > height_limit + EPS:
            continue
        result = _bridge_on_faces(package, group, height_limit, pieces)
        if result is not None:
            return result
    return None


def _try_lift_and_bridge(
    package: SimplePackage, pieces: list[_Placed],
    height_limit: float, container: ContainerProfile,
) -> tuple[_Placed, SharedLoad] | None:
    """Lift a free-standing floor package to level two support faces, then bridge.

    Three roles, all currently on the floor:

    * ``lifted`` -- moved from the floor onto ``host``; its height makes a new
      top face level with ``partner``;
    * ``host``   -- stays on the floor and carries ``lifted`` plus its bridge
      share;
    * ``partner``-- an existing face at the new height, contiguous with the
      lifted face.

    Every link is checked against the absolute 25 kg rule before it is kept.
    """
    if not package.weight_known:
        return None
    faces_before = _free_faces(pieces)
    floor = [p for p in pieces if p.z <= EPS and not p.is_bridge]

    for lifted in floor:
        if not _free_standing(lifted, pieces):
            continue
        l_h = lifted.height
        # A package lifted onto another one may be turned: e.g. a 1600x1500
        # crate was placed 1500-deep on the floor but must stand 1500x1600 to
        # sit on a 1550-deep neighbour and line up with a third face.
        orientations = [(lifted.length, lifted.width, lifted.rotated)]
        if (lifted.package.can_rotate_90
                and abs(lifted.length - lifted.width) > EPS):
            orientations.append((lifted.width, lifted.length,
                                 not lifted.rotated))

        for l_len, l_wid, l_rot in orientations:
            result = None
            for host in floor:
                if host is lifted or not _free_standing(host, pieces):
                    continue
                if l_len > host.length + EPS or l_wid > host.width + EPS:
                    continue
                new_top = host.top + l_h
                if new_top + package.height_mm > height_limit + EPS:
                    continue
                if _carried(host.pid, pieces) + lifted.weight > _limit(host) + EPS:
                    continue
                for hx in (host.x, host.x + host.length - l_len):
                    for hy in (host.y, host.y + host.width - l_wid):
                        lifted_rect = Rect(hx, hy, l_len, l_wid)
                        clash = False
                        for other in pieces:
                            if other is lifted or other is host or other.is_bridge:
                                continue
                            if (hx < other.x + other.length - EPS
                                    and hx + l_len > other.x + EPS
                                    and hy < other.y + other.width - EPS
                                    and hy + l_wid > other.y + EPS
                                    and host.top < other.top - EPS
                                    and other.z < new_top - EPS):
                                clash = True
                                break
                        if clash:
                            continue
                        partners: list[tuple[_Placed, Rect, float]] = []
                        for owner_id, (top_z, rects) in faces_before.items():
                            owner = _by_id(pieces).get(owner_id)
                            if owner is None or owner is lifted or owner is host:
                                continue
                            if abs(top_z - new_top) > 0.5:
                                continue
                            if not _free_standing(owner, pieces):
                                continue
                            for rect in rects:
                                partners.append((owner, rect, top_z))
                        if not partners:
                            continue
                        deck = [(lifted, lifted_rect, new_top)] + partners
                        # Move the lifted package *before* checking the load
                        # chain: host now carries it, which the walk must see.
                        old = (lifted.x, lifted.y, lifted.z,
                               lifted.length, lifted.width, lifted.rotated,
                               lifted.parents, lifted.tier)
                        lifted.x, lifted.y, lifted.z = hx, hy, host.top
                        lifted.length, lifted.width, lifted.rotated = \
                            l_len, l_wid, l_rot
                        lifted.parents = [host.pid]
                        lifted.tier = host.tier + 1
                        result = _bridge_on_faces(package, deck, height_limit,
                                                  pieces)
                        if result is None:
                            (lifted.x, lifted.y, lifted.z,
                             lifted.length, lifted.width, lifted.rotated,
                             lifted.parents, lifted.tier) = old
                            continue
                        placed_bridge, bridge = result
                        lift_meta = {
                            "package_id": lifted.pid,
                            "rested_on": host.pid,
                            "from_floor": {
                                "x": round(old[0], 3), "y": round(old[1], 3),
                            },
                            "to": {"x": round(hx, 3), "y": round(hy, 3),
                                   "z": round(host.top, 3)},
                            "rotated_for_lift": bool(l_rot != old[5]),
                            "added_weight_kg": round(lifted.weight, 3),
                            "aligned_with": [p[0].pid for p in partners],
                            "deck_top_z": round(new_top, 3),
                        }
                        lifted.lift = lift_meta
                        bridge.lift = lift_meta
                        bridge.warnings.append(
                            f"垫高：{lifted.pid} 从地面移到 {host.pid} 顶面 "
                            f"z={host.top:.0f}mm，"
                            f"与 {','.join(p[0].pid for p in partners)} 顶面齐平"
                            "形成承托面；原地面位释放，各层 25 kg 规则已复核。")
                        return placed_bridge, bridge
                if result is not None:
                    break
    return None


# ---------------------------------------------------------------------------
# one container, phased
# ---------------------------------------------------------------------------
@dataclass
class _Fill:
    load: ContainerLoad
    shared: list[SharedLoad]
    pieces: list[_Placed]
    remaining: list[SimplePackage]


def _finalise(load: ContainerLoad, pieces: list[_Placed]) -> None:
    """Build single-parent ``Stack`` trees from the internal placement list."""
    index = _by_id(pieces)
    nodes: dict[str, Node] = {
        p.pid: Node(package=p.package, x=0.0, y=0.0, z=0.0,
                    rotated=p.rotated, layer=p.tier)
        for p in pieces if not p.is_bridge
    }
    for p in pieces:
        if p.is_bridge:
            continue
        for parent_id in p.parents:
            parent = nodes.get(parent_id)
            if parent is not None:
                parent.children.append(nodes[p.pid])

    for p in pieces:
        if p.is_bridge or p.parents:
            continue
        root = nodes[p.pid]
        length, width, height = stack_bounds(root)
        total = stack_weight(root)
        stack = Stack(
            stack_id=p.stack_id or f"S{len(load.placements) + 1:03d}",
            root=root,
            footprint_l_mm=length, footprint_w_mm=width, height_mm=height,
            total_weight_kg=total,
            support_evidence=SUPPORT_EVIDENCE_DIMENSION,
            warnings=[],
        )
        for other in pieces:
            if other.is_bridge or other is p:
                continue
            if p.pid not in _ancestors(other.pid, pieces):
                continue
            node = nodes[other.pid]
            node.x = round(other.x - p.x, 3)
            node.y = round(other.y - p.y, 3)
            node.z = round(other.z - p.z, 3)
        load.placements.append(PlacedStack(
            stack=stack, container_index=load.index,
            x=round(p.x, 3), y=round(p.y, 3), rotated=False,
        ))
        load.mass_kg = round(load.mass_kg + (total or 0.0), 3)
        if any(not other.package.weight_known and p.pid in _ancestors(other.pid, pieces)
               for other in pieces):
            load.unknown_mass_count += 1
        load.floor_area_mm2 = round(load.floor_area_mm2 + length * width, 3)
    del index  # kept for readability; ids are resolved through ``nodes`` above


def _fill_one_container(
    ordered: list[SimplePackage], container: ContainerProfile,
    height_limit: float, rejections: list[dict], id_start: int,
    big_threshold_mm2: float,
) -> _Fill:
    load = ContainerLoad(index=0)
    pieces: list[_Placed] = []
    shared: list[SharedLoad] = []
    remaining: list[SimplePackage] = []
    door_width = float(container.door_width_mm)
    payload_limit = float(container.max_payload_kg or 0.0)
    stack_no = id_start

    def mass_ok(package: SimplePackage) -> bool:
        mass = package.weight_kg or 0.0
        return not (payload_limit and load.mass_kg + mass > payload_limit + EPS)

    big = [p for p in ordered if p.footprint_mm2 >= big_threshold_mm2]
    small = [p for p in ordered if p.footprint_mm2 < big_threshold_mm2]

    # -- phase 1: reserve floor positions for large bases -------------------
    for package in big:
        if not mass_ok(package):
            remaining.append(package)
            continue
        stack_no += 1
        placed = _place_on_floor(package, pieces, container, door_width,
                                 f"S{stack_no:03d}")
        if placed is None:
            remaining.append(package)
            continue
        pieces.append(placed)
        load.mass_kg = round(load.mass_kg + placed.weight, 3)

    # -- phase 2: bridges for large packages the floor could not take -------
    still_big: list[SimplePackage] = []
    for package in remaining:
        if not mass_ok(package):
            still_big.append(package)
            continue
        result = _try_single_top(package, pieces, height_limit, rejections)
        if result is None:
            result_pair = _try_shared_bridge(package, pieces, height_limit)
            if result_pair is not None:
                placed, bridge = result_pair
                pieces.append(placed)
                shared.append(bridge)
                load.mass_kg = round(load.mass_kg + placed.weight, 3)
                continue
            result_pair = _try_lift_and_bridge(package, pieces, height_limit,
                                               container)
            if result_pair is not None:
                placed, bridge = result_pair
                pieces.append(placed)
                shared.append(bridge)
                load.mass_kg = round(load.mass_kg + placed.weight, 3)
                continue
        else:
            pieces.append(result)
            load.mass_kg = round(load.mass_kg + result.weight, 3)
            continue
        still_big.append(package)
    remaining = still_big + small

    # -- phase 3: fill floor gaps and free top faces with the rest ----------
    # ``remaining`` keeps the base ordering (large overflow first, then small
    # cargo).  Re-sorting it here was tested and made results worse: heavy
    # bases were offered ahead of the awkward flat cartons that need the wide
    # leftover strips.
    final_remaining: list[SimplePackage] = []
    for package in remaining:
        if not mass_ok(package):
            final_remaining.append(package)
            continue
        stack_no += 1
        placed = _place_on_floor(package, pieces, container, door_width,
                                 f"S{stack_no:03d}")
        if placed is not None:
            pieces.append(placed)
            load.mass_kg = round(load.mass_kg + placed.weight, 3)
            continue
        placed = _try_single_top(package, pieces, height_limit, rejections)
        if placed is not None:
            pieces.append(placed)
            load.mass_kg = round(load.mass_kg + placed.weight, 3)
            continue
        if package.footprint_mm2 >= big_threshold_mm2:
            result = _try_shared_bridge(package, pieces, height_limit)
            if result is None:
                result = _try_lift_and_bridge(package, pieces, height_limit,
                                              container)
            if result is not None:
                placed, bridge = result
                pieces.append(placed)
                shared.append(bridge)
                load.mass_kg = round(load.mass_kg + placed.weight, 3)
                continue
        final_remaining.append(package)

    _finalise(load, pieces)
    return _Fill(load=load, shared=shared, pieces=pieces,
                 remaining=final_remaining)


# ---------------------------------------------------------------------------
# full attempt / strategy entry point
# ---------------------------------------------------------------------------
def _attempt_shared(
    ordered: list[SimplePackage], container: ContainerProfile,
    max_containers: int, height_limit: float, rejections: list[dict],
    big_threshold_mm2: float,
) -> tuple[PackAttempt, list[SharedLoad]]:
    loads: list[ContainerLoad] = []
    shared_all: list[SharedLoad] = []
    remaining = list(ordered)
    stack_no = 0
    for index in range(max(1, max_containers)):
        fill = _fill_one_container(remaining, container, height_limit,
                                   rejections, stack_no, big_threshold_mm2)
        load = fill.load
        load.index = index
        for item in load.placements:
            item.container_index = index
            item.stack.container_index = index
        for bridge in fill.shared:
            bridge.container_index = index
        loads.append(load)
        shared_all.extend(fill.shared)
        stack_no = max([stack_no] + [
            int(p.stack.stack_id[1:]) for p in load.placements
            if p.stack.stack_id.startswith("S") and p.stack.stack_id[1:].isdigit()
        ])
        remaining = fill.remaining
        if not remaining:
            break

    unplaced: list[tuple[Stack, str]] = []
    for package in remaining:
        root = Node(package=package, x=0.0, y=0.0, z=0.0, layer=0)
        stack = Stack(
            stack_id=f"U{len(unplaced) + 1:03d}", root=root,
            footprint_l_mm=float(package.length_mm or 0),
            footprint_w_mm=float(package.width_mm or 0),
            height_mm=float(package.height_mm or 0),
            total_weight_kg=package.weight_kg,
            support_evidence=SUPPORT_EVIDENCE_DIMENSION,
            warnings=["共同承压分层满铺：地板、普通顶面与共享承托面均无法放入该货物"],
        )
        unplaced.append((stack, _reason_for(package, container, height_limit)))

    placed_count = sum(p.stack.package_count
                       for load in loads for p in load.placements) + len(shared_all)
    attempt = PackAttempt(
        variant="shared", loads=loads, unplaced=unplaced,
        placed_package_count=placed_count,
        balance_key=_balance_key(loads, container),
    )
    return attempt, shared_all


def solve_shared(
    packages: list[SimplePackage],
    container: ContainerProfile,
    max_containers: int = 1,
    height_limit: float | None = None,
    rejections: list[dict] | None = None,
) -> tuple[PackAttempt, list[dict], list[SharedLoad]]:
    """Try several base-first orderings and keep the one loading most pieces.

    The threshold deciding what counts as a "large base" is derived from the
    cargo itself (a fraction of the median footprint) instead of a fixed
    millimetre constant, so the strategy behaves the same on small cartons and
    on oversize crates.
    """
    usable = [p for p in packages if p.has_geometry]
    if height_limit is None:
        height_limit = float(min(container.internal_height_mm,
                                 container.door_height_mm))
    areas = sorted(p.footprint_mm2 for p in usable)
    median = areas[len(areas) // 2] if areas else 0.0
    # A package qualifies as a potential bridge deck / deck-carrier once its
    # footprint is at least the median (and at least 1 m2).  Using 2x the
    # median here broke small cargo sets: with only two bases and one bridged
    # piece, the upper footprint is at most the sum of the two bases, so it
    # could never reach 2x the median and was never offered to the bridge
    # phase.  The real booking file is unaffected (median ~0.47 m2 -> 1 m2).
    big_threshold = max(median, 1.0e6)

    attempts: list[tuple[PackAttempt, list[dict], list[SharedLoad]]] = []
    for variant in LAYER_ORDER_VARIANTS:
        local_rejections: list[dict] = []
        attempt, bridges = _attempt_shared(
            _order(usable, variant), container, max_containers,
            height_limit, local_rejections, big_threshold)
        attempt.variant = variant
        attempts.append((attempt, local_rejections, bridges))

    best, best_rejections, best_bridges = min(
        attempts,
        key=lambda triple: (-triple[0].placed_package_count,
                            triple[0].balance_key),
    )
    if rejections is not None:
        rejections[:] = best_rejections
    for load in best.loads:
        for place in load.placements:
            place.stack.container_index = load.index
            place.stack.x = place.x
            place.stack.y = place.y
            place.stack.rotated = False
    summary = [
        {
            "variant": attempt.variant,
            "placed_package_count": attempt.placed_package_count,
            "shared_bridge_count": len(bridges),
            "containers_used": sum(1 for load in attempt.loads if load.placements),
            "balance_key": list(attempt.balance_key),
            "selected": attempt is best,
        }
        for attempt, _local, bridges in attempts
    ]
    return best, summary, best_bridges


__all__ = ["solve_shared", "SharedLoad", "SharedSupport", "_union_covers"]
