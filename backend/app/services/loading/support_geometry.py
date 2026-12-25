"""多箱联合承托的二维几何分析（V3.7.2 M3）。

这一层只回答一个几何问题：**上层货物的底面到底被下层顶面撑住了多少**。
它明确不回答"能不能承压"——承压由 Validator 用自己的顶载 / 层数 / 客户规则
判定。几何 PASS 不等于承压 PASS，两者在输出里必须分开写，不得互相冒充。

为什么需要它
------------
原来的支撑推导只看两条：顶面高度相等 + 二维投影有重叠。于是「压住 3 mm
也算支撑」，而两件下层货物夹着一条 800 mm 的缝、上层横跨过去，只要投影
各自重叠一点就通过。真实仓库里这正是掉货的场景。

这里把支撑拆成四个可以分别交代的量：

1. **接触区域**：上层底面与每个下层顶面的真实相交矩形（不是包围盒）。
2. **覆盖比例**：所有接触矩形的**并集**面积 ÷ 上层底面积。
   并集是关键——两件下层挨着放，重叠那一条不能算两次。
3. **重心投影**：重心落在并集内还是落在空处。
4. **最大无支撑跨度**：底板范围内最长的一段没有任何接触的宽度。
   两件下层分得很开时，凸包会跨过中间的空隙，重心可能刚好落在凸包里，
   但箱子实际是"架在两条凳子上"。这个量把那种情况显式暴露出来。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

#: 与 Validator 相同的接触判等容差（mm）。同高判定的唯一依据，别处不要另设。
HEIGHT_EPS = 1.0
#: 面积 / 长度的数值容差。
AREA_EPS = 1e-6

Rect = tuple[float, float, float, float]  # x, y, w, h


@dataclass
class ContactPatch:
    """一件下层货物对上层底面的实际接触矩形（单位 mm）。"""

    cargo_id: str
    x: float
    y: float
    length_mm: float
    width_mm: float
    area_mm2: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SupportAnalysis:
    """一次联合承托分析的完整结果。所有字段都是几何事实，不是结论。"""

    verdict: str                      # FULL / PARTIAL / NONE / NO_SUPPORT / HEIGHT_MISMATCH
    base_area_mm2: float
    contact_area_mm2: float
    ratio: float
    patches: list[ContactPatch]
    support_ids: list[str]
    center: tuple[float, float]
    center_basis: str                 # geometric（本系统没有逐件重心数据）
    center_supported: bool
    #: 两条方向各自的最长空白宽度（mm）。
    gap_x_mm: float
    gap_y_mm: float
    #: 需要跨越的净跨度：取两个方向的较小者。
    #: 理由：A、B 沿 x 排开、中间留缝时，箱子只要跨过那道缝就能搭上两头；
    #: 缝在 x 方向是 600、在 y 方向是整宽 1000，真正要跨的是 600。
    #: 取较大值会把"缝有多宽"说大，反而掩盖问题。
    max_gap_mm: float
    max_gap_where: dict[str, float] | None
    height_mismatch: list[dict[str, Any]]
    note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "base_area_mm2": round(self.base_area_mm2, 3),
            "contact_area_mm2": round(self.contact_area_mm2, 3),
            "ratio": round(self.ratio, 6),
            "patches": [p.as_dict() for p in self.patches],
            "support_ids": list(self.support_ids),
            "center": [round(self.center[0], 3), round(self.center[1], 3)],
            "center_basis": self.center_basis,
            "center_supported": self.center_supported,
            "gap_x_mm": round(self.gap_x_mm, 3),
            "gap_y_mm": round(self.gap_y_mm, 3),
            "max_gap_mm": round(self.max_gap_mm, 3),
            "max_gap_where": self.max_gap_where,
            "height_mismatch": self.height_mismatch,
            "note": self.note,
        }


def _num(row: dict[str, Any], *keys: str) -> float:
    for k in keys:
        v = row.get(k)
        if v is None or v == "":
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return 0.0


def _rect_of(row: dict[str, Any]) -> Rect:
    return (_num(row, "x"), _num(row, "y"),
            _num(row, "length_mm"), _num(row, "width_mm"))


def union_area(rects: Iterable[Rect]) -> float:
    """轴对齐矩形并集的面积。

    按 x 边界切条带、条带内合并 y 区间：两件下层货物重叠出的那一条
    只计一次。与 Validator 里 `_supported_area` 用的是同一套数学，
    所以「几何支撑比例」和「Validator 的覆盖判定」不会各说各话。
    """
    items = [r for r in rects if r[2] > AREA_EPS and r[3] > AREA_EPS]
    if not items:
        return 0.0
    xs = sorted({r[0] for r in items} | {r[0] + r[2] for r in items})
    total = 0.0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        if x1 - x0 <= AREA_EPS:
            continue
        spans = [(ry, ry + rh) for rx, ry, rw, rh in items
                 if rx < x1 - AREA_EPS and rx + rw > x0 + AREA_EPS]
        if not spans:
            continue
        spans.sort()
        merged = 0.0
        cur0, cur1 = spans[0]
        for y0, y1 in spans[1:]:
            if y0 <= cur1 + AREA_EPS:
                cur1 = max(cur1, y1)
            else:
                merged += cur1 - cur0
                cur0, cur1 = y0, y1
        merged += cur1 - cur0
        total += (x1 - x0) * merged
    return total


def point_in_union(rects: Iterable[Rect], px: float, py: float) -> bool:
    for rx, ry, rw, rh in rects:
        if rx - AREA_EPS <= px <= rx + rw + AREA_EPS \
                and ry - AREA_EPS <= py <= ry + rh + AREA_EPS:
            return True
    return False


def _max_gap_along(axis: str, rects: list[Rect], box: Rect) -> tuple[float, dict[str, float] | None]:
    """在底板范围内，沿某一条轴方向最长的「完全无接触」宽度。

    axis='y'：竖着切条带，看每个 x 位置在 y 方向上最长的空白段；
    axis='x'：横着切条带，看每个 y 位置在 x 方向上最长的空白段。

    用条带中点判断该条带是否被某个接触矩形覆盖：接触矩形的边界就是断点，
    所以条带内部要么全覆盖要么全不覆盖，中点判定是精确的。
    """
    bx, by, bw, bh = box
    if bw <= AREA_EPS or bh <= AREA_EPS:
        return 0.0, None

    if axis == "x":
        # 交换 x/y，复用同一条路径
        swapped = [(r[1], r[0], r[3], r[2]) for r in rects]
        gap, where = _max_gap_along("y", swapped, (by, bx, bh, bw))
        if where is None:
            return gap, None
        return gap, {"x": where["y"], "y": where["x"],
                     "x_to": where["y_to"], "y_to": where["x_to"]}

    cuts = {bx, bx + bw}
    for rx, _ry, rw, _rh in rects:
        cuts.add(min(bx + bw, max(bx, rx)))
        cuts.add(min(bx + bw, max(bx, rx + rw)))
    xs = sorted(cuts)

    best = 0.0
    where: dict[str, float] | None = None
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        if x1 - x0 <= AREA_EPS:
            continue
        mid = (x0 + x1) / 2
        spans = sorted((max(by, ry), min(by + bh, ry + rh))
                       for rx, ry, _rw, rh in rects
                       if rx <= mid <= rx + _rw)
        spans = [(a, b) for a, b in spans if b - a > AREA_EPS]
        cursor = by
        for a, b in spans:
            if a - cursor > best:
                best = a - cursor
                where = {"x": x0, "y": cursor, "x_to": x1, "y_to": a}
            cursor = max(cursor, b)
        if by + bh - cursor > best:
            best = by + bh - cursor
            where = {"x": x0, "y": cursor, "x_to": x1, "y_to": by + bh}
    return best, where


def analyze_support(upper: dict[str, Any], lowers: list[dict[str, Any]],
                    *, height_eps: float = HEIGHT_EPS) -> SupportAnalysis:
    """分析 `upper` 的底面被 `lowers` 顶面撑住了多少。

    `lowers` 应只包含**同一柜位内、位于上方面以下**的货物；本函数不再筛柜位，
    那是调用方的事（跨柜不可能有支撑）。
    """
    ux, uy, ul, uw = _rect_of(upper)
    base = ul * uw
    top = _num(upper, "z")
    upper_id = str(upper.get("cargo_id") or "")

    patches: list[ContactPatch] = []
    mismatches: list[dict[str, Any]] = []
    for low in lowers:
        lid = str(low.get("cargo_id") or "")
        if not lid or lid == upper_id:
            continue
        lz = _num(low, "z")
        lh = _num(low, "height_mm")
        ltop = lz + lh
        lx, ly, ll, lw = _rect_of(low)
        # 先看投影是否真相交（不相交的既不是支撑也不是高差问题）
        ix0, iy0 = max(ux, lx), max(uy, ly)
        ix1, iy1 = min(ux + ul, lx + ll), min(uy + uw, ly + lw)
        if ix1 - ix0 <= AREA_EPS or iy1 - iy0 <= AREA_EPS:
            continue
        if abs(ltop - top) > height_eps:
            mismatches.append({
                "cargo_id": lid, "top_mm": round(ltop, 3),
                "delta_mm": round(ltop - top, 3),
                "overlap_mm2": round((ix1 - ix0) * (iy1 - iy0), 3),
            })
            continue
        patches.append(ContactPatch(
            cargo_id=lid, x=round(ix0, 3), y=round(iy0, 3),
            length_mm=round(ix1 - ix0, 3), width_mm=round(iy1 - iy0, 3),
            area_mm2=round((ix1 - ix0) * (iy1 - iy0), 3),
        ))

    rects = [(p.x, p.y, p.length_mm, p.width_mm) for p in patches]
    contact = union_area(rects)
    ratio = (contact / base) if base > AREA_EPS else 0.0
    center = (ux + ul / 2, uy + uw / 2)
    center_ok = point_in_union(rects, center[0], center[1])

    box: Rect = (ux, uy, ul, uw)
    gap_y, where_y = _max_gap_along("y", rects, box)
    gap_x, where_x = _max_gap_along("x", rects, box)
    # 需要跨越的净跨度取两者较小值；只有一个方向有空档时就是那个方向的值。
    if gap_x <= AREA_EPS:
        max_gap, max_where = gap_y, where_y
    elif gap_y <= AREA_EPS:
        max_gap, max_where = gap_x, where_x
    elif gap_x <= gap_y:
        max_gap, max_where = gap_x, where_x
    else:
        max_gap, max_where = gap_y, where_y

    if not patches and mismatches:
        verdict = "HEIGHT_MISMATCH"
        note = ("投影相交的下层货物顶面与上层底面不齐，"
                "不构成共面承托；如无经确认的垫平结构，不得视为有效支撑")
    elif not patches:
        verdict = "NO_SUPPORT"
        note = "底面下方没有同高接触的下层货物"
    elif ratio >= 1 - 1e-4:
        verdict = "FULL"
        note = "底面被完全覆盖（并集面积口径，重叠不重复计算）"
    elif ratio > 0:
        verdict = "PARTIAL"
        note = "底面只被部分覆盖"
    else:  # pragma: no cover - 有 patch 时 ratio 必 > 0
        verdict = "NONE"
        note = "接触区域面积为零"

    return SupportAnalysis(
        verdict=verdict,
        base_area_mm2=base,
        contact_area_mm2=contact,
        ratio=ratio,
        patches=patches,
        support_ids=[p.cargo_id for p in patches],
        center=center,
        center_basis="geometric",
        center_supported=center_ok,
        gap_x_mm=gap_x,
        gap_y_mm=gap_y,
        max_gap_mm=max_gap,
        max_gap_where=max_where,
        height_mismatch=mismatches,
        note=note,
    )


def find_support_cycles(coords: list[dict[str, Any]]) -> list[list[str]]:
    """在 support_below 图里找环。

    正常的支撑图是「低→高」的有向无环图：任何一条边都指向 z 更小的货物。
    出现环意味着快照本身被写坏了（例如某次编辑把 A 的支撑记成 B、
    又把 B 的支撑记成 A）。这种图会让任何递归的载荷/层数计算失真，
    必须显式报出来，而不是静默当成 0 层。
    """
    graph: dict[str, list[str]] = {}
    for c in coords:
        cid = str(c.get("cargo_id") or "")
        if not cid:
            continue
        graph[cid] = [str(s) for s in (c.get("support_below") or [])]

    cycles: list[list[str]] = []
    state: dict[str, int] = {}   # 0 未访问 / 1 在栈上 / 2 已完成
    stack: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in graph:
                continue
            if state.get(nxt) == 1:
                idx = stack.index(nxt)
                cycles.append(stack[idx:] + [nxt])
            elif state.get(nxt, 0) == 0:
                visit(nxt)
        stack.pop()
        state[node] = 2

    for node in graph:
        if state.get(node, 0) == 0:
            visit(node)
    return cycles
