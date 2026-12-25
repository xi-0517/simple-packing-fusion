"""V2.1 满载寻优（Full Load Optimizer）独立子包。

保护红线：
- 不修改 simple_packing 顶层基础算法（AST 隔离测试只扫描顶层 *.py）。
- 不修改生产 loading Base、客户规则档案、柜型尺寸、Validator、正式 Plan。
- 只读复用生产 Solver 做空间落位，规则驱动配垛与承托追踪在本子包实现。
- 结果仅 Shadow / Research，不自动进入正式业务。

基础模块刻意隔离客户规则链；本子包是用户明确选择的「满载寻优」模式，
才按需读取客户规则档案，两者互不影响。
"""

MODULE_ID = "SIMPLE_PACKING_FULL_LOAD"
RULE_VERSION = "full-load-2026-11-21"

from .engine import solve_full_load, list_rule_profiles  # noqa: E402,F401

__all__ = ["MODULE_ID", "RULE_VERSION", "solve_full_load", "list_rule_profiles"]
