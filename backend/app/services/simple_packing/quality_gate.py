"""V3.7 质量门禁：在求解之前把「这份货物数据能不能用」说清楚。

为什么需要
----------
反方向的错误比缺功能更贵：一份缺尺寸或缺重量的箱单，过去会一路走到求解器，
再在很深的地方以「NO_KNOWN_MASS」「NO_VALID_CARGO」这种内部措辞失败；操作员
看到的是算法报错，而不是「第 7 行的宽没有读到」。

这里不发明新规则，只把货物**自己已经带上的**问题码（`SimplePackage.issues`
里的 `MISSING_DIMENSION` / `MISSING_WEIGHT` / `UNKNOWN_WEIGHT`）汇总成一份可
判定的结论，并在建方案时把它写进快照。

三档结论，不合并
----------------
``BLOCKED``      有货物缺三维尺寸——几何上根本无法落位。硬拦。
``CONDITIONAL``  能算，但结论带条件：缺重量 / 重量口径未确认 / 件数靠隐含。
                 放行，但必须记录，不能事后当成「数据齐全」。
``READY``        三样都有且口径已确认。

``CONDITIONAL`` 故意**不**拦：重量口径未确认在真实箱单里是常态（本轮四份锦州
箱单全部如此），拦掉等于让系统无法使用；但它是必须被记录的既有事实，所以写进
快照的 ``quality_gate`` 里，而不是消失。

红线：这里只做「输入是否完整」的判断，不碰客户规则、不改堆叠/承压口径，
也绝不把 UNKNOWN 当成通过。
"""
from __future__ import annotations

from typing import Iterable

from app.services.loading.weight_semantics import is_verified_gross

BLOCKING_CODES = {
    # 缺三维 → 没有任何位置能满足它，早说比晚说好。
    "MISSING_DIMENSION": "缺少三维尺寸，无法参与精确排布",
}
CONDITIONAL_CODES = {
    "MISSING_WEIGHT": "缺少可用重量，配重与承压无法计算",
    "UNKNOWN_WEIGHT": "重量口径不是已确认毛重",
}

VERDICT_READY = "READY"
VERDICT_CONDITIONAL = "CONDITIONAL"
VERDICT_BLOCKED = "BLOCKED"


def _package_id(row: dict) -> str:
    return str(row.get("package_id") or row.get("id") or "?")


def assess(packages: Iterable[dict], *,
           implied_count_packages: int = 0) -> dict:
    """Summarise the packages' own declared issues into one verdict.

    ``packages`` is the same shape the API receives, so this can be called
    before anything is written.  Nothing here mutates the input.
    """
    rows = [r for r in packages if isinstance(r, dict)]
    blocking: list[dict] = []
    conditional: list[dict] = []
    malformed = 0

    for row in rows:
        codes = {str((i or {}).get("code") or "") for i in (row.get("issues") or [])
                 if isinstance(i, dict)}
        # 不依赖 issues 存在：直接看数值，避免上游少打一个 issue 就整条门禁失效。
        dims = [row.get("length_mm"), row.get("width_mm"), row.get("height_mm")]
        if any(v is None or float(v or 0) <= 0 for v in dims):
            codes.add("MISSING_DIMENSION")
        if float(row.get("weight_kg") or 0) <= 0:
            codes.add("MISSING_WEIGHT")
        # 重量口径也直接看：与解析同源（weight_semantics.is_verified_gross），
        # 免得门禁和解析各判一套。
        semantics = row.get("weight_semantics")
        if semantics is not None and not is_verified_gross(semantics):
            codes.add("UNKNOWN_WEIGHT")
        if not codes:
            continue
        hit_block = [c for c in codes if c in BLOCKING_CODES]
        if hit_block:
            blocking.append({
                "package_id": _package_id(row),
                "codes": sorted(hit_block),
                "message": BLOCKING_CODES[hit_block[0]],
            })
            malformed += 1
        hit_cond = [c for c in codes if c in CONDITIONAL_CODES]
        if hit_cond:
            conditional.append({
                "package_id": _package_id(row),
                "codes": sorted(hit_cond),
                "message": CONDITIONAL_CODES[hit_cond[0]],
            })

    if blocking:
        verdict = VERDICT_BLOCKED
    elif conditional or implied_count_packages:
        verdict = VERDICT_CONDITIONAL
    else:
        verdict = VERDICT_READY

    return {
        "verdict": verdict,
        "package_count": len(rows),
        "blocking": blocking[:50],
        "blocking_count": len(blocking),
        "conditional": conditional[:50],
        "conditional_count": len(conditional),
        "implied_count_packages": int(implied_count_packages or 0),
        # 供报告/前端直接引用的一句话结论，避免各写一套文案。
        "summary": _summary_text(verdict, len(rows), len(blocking),
                                 len(conditional), int(implied_count_packages or 0)),
    }


def _summary_text(verdict: str, total: int, blocked: int,
                  conditional: int, implied: int) -> str:
    if verdict == VERDICT_BLOCKED:
        return f"{blocked}/{total} 件缺三维尺寸，无法排布；补齐后才能求解。"
    if verdict == VERDICT_CONDITIONAL:
        bits = []
        if conditional:
            bits.append(f"{conditional} 件重量不可用或口径未确认")
        if implied:
            bits.append(f"{implied} 件件数为隐含单件（表内无件数列）")
        return "可以求解，但结论有条件：" + "；".join(bits) + "。"
    return f"{total} 件尺寸与重量齐全，无附加条件。"


def assert_solvable(gate: dict) -> None:
    """Raise the structured refusal the API layer turns into a 422.

    Kept out of ``assess`` on purpose: assessing is read-only and must stay
    callable from reporting code that has no right to reject anything.
    """
    if gate.get("verdict") != VERDICT_BLOCKED:
        return
    raise ValueError(gate.get("summary") or "货物数据不完整，无法求解。")
