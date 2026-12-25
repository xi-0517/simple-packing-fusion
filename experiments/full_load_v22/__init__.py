"""简易装箱 V2.2 — Joint Stack Matching & Container Allocation（Shadow / Research）。

基于 V2.1 验收结果（通用 87/90、示例 86/90）的 P1–P5 最小增量改造：
- P1 多候选配垛 + 有界回溯（消除 combos.py 的 partners[0] 过早锁定）；
- P2 ALNS 配垛重建算子（Stack Destroy / Pair Exchange / Orphan Repair /
  Floor Reserve Repair / Color Group Rebuild）；
- P3 不可堆叠货底位预留（初始空间规划即占独立合法底位）；
- P4 配垛—分柜联合优化（颜色硬约束、不按件数平均）；
- P5 四件未装货专项复验（有界 Multi-Start + 小规模精确配对）。

保护红线（与 V2.1 一致）：
- 只读复用生产 Solver / Validator，不改规则档案、柜型、生产 Base、正式 Plan；
- 不改动 full_load/（V2.1）任何文件，保证可回退；
- 所有结果 Shadow，不写库、不构成出运依据，delivery_eligible 恒为 false。
"""
MODULE_ID = "SIMPLE_PACKING_FULL_LOAD_V22"
RULE_VERSION = "full-load-v22-2026-11-24"

from .engine import solve_v22  # noqa: E402,F401

__all__ = ["MODULE_ID", "RULE_VERSION", "solve_v22"]
