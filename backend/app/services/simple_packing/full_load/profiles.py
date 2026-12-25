"""客户规则档案选择、快照与一致性门禁（只读）。

权威来源是当前有效的 sample_customer_profile.json；数据库档案作为可选项，
不新建重复配置。任何计算都生成独立规则快照，历史结果只保留其当时的快照。
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[3]
DEMO_JSON = BACKEND / "resources" / "sample_customer_profile.json"

#: 可下拉选择的客户规则档案（id -> JSON 路径 + 展示别名）。
#: 这些是简易装箱 Shadow 专用档案，不修改生产客户规则。
CUSTOMER_JSON_PROFILES = {
    "sample": {"path": DEMO_JSON, "scope": "示例客户（手动指定）", "default_name": "示例客户"},
}

#: 通用规则 = 简易装箱基础模块的 25kg 规则，不使用任何客户类别规则。
GENERIC_ID = "generic"


def _customer_jsons() -> dict[str, dict]:
    """自动发现 resources 下所有客户档案（显式登记的优先，其余按文件名）。

    新增客户档案只需放一个 ``*_customer_profile.json``，不需要改代码；没有
    堆叠规则的客户也在档案里诚实声明 rules=[] + note，不伪造规则。
    """
    out = dict(CUSTOMER_JSON_PROFILES)
    for path in sorted((BACKEND / "resources").glob("*_customer_profile.json")):
        pid = path.name[: -len("_customer_profile.json")]
        if pid not in out:
            out[pid] = {"path": path, "scope": f"{pid}（手动指定）", "default_name": pid}
    return out


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _from_json(path: Path) -> tuple[dict, str, str]:
    raw = path.read_bytes()
    data = json.loads(raw)
    return data, _sha(raw), str(path.relative_to(BACKEND))


def list_profiles(db_rows: list[dict] | None = None) -> list[dict]:
    """返回可选规则档案清单（通用 + 示例 JSON + 数据库已启用档案）。"""
    out: list[dict] = [{
        "profile_id": GENERIC_ID,
        "name": "通用规则",
        "customer_id": None,
        "version": "1",
        "source": "simple_packing/rules.py (25kg 上限)",
        "sha256": None,
        "summary": "仅 25 kg 承托上限 + 几何/碰撞/门径；不识别客户类别规则",
        "scope": "所有客户",
    }]
    for profile_id, cfg in _customer_jsons().items():
        path = cfg["path"]
        if not path.is_file():
            continue
        data, sha, rel = _from_json(path)
        compat = (data.get("defaults") or {}).get("stack_compatibility") or {}
        defaults = data.get("defaults") or {}
        if data.get("note"):
            # 身份档案（无堆叠规则）等：用档案自述，避免下拉显示空白摘要。
            summary = str(data["note"])
        elif compat:
            summary = "；".join(f"{k}:{json.dumps(v, ensure_ascii=False)}"
                               for k, v in compat.items())
        else:
            # 无类别相容矩阵的档案：用全局策略摘要，便于下拉时看清规则。
            keys = ("target_layers", "max_stack_layers", "pairing_mode",
                    "mass_inversion_tolerance_pct", "hard_height_limit_mm")
            summary = "；".join(f"{k}:{json.dumps(defaults[k], ensure_ascii=False)}"
                               for k in keys if k in defaults)
        out.append({
            "profile_id": profile_id,
            "name": data.get("name") or cfg["default_name"],
            "customer_id": profile_id,
            "version": f"json@{sha[:12]}",
            "source": rel,
            "sha256": sha,
            "aliases": data.get("aliases") or [],
            "rule_ids": [r.get("rule_id") for r in data.get("rules") or []],
            "summary": summary,
            "scope": data.get("scope") or cfg["scope"],
        })
    for row in db_rows or []:
        if not row.get("enabled", True):
            continue
        out.append({
            "profile_id": f"db:{row.get('profile_id')}",
            "name": row.get("name"),
            "customer_id": row.get("customer_id"),
            "version": str(row.get("version")),
            "source": f"db:customer_rule_profiles#{row.get('profile_id')}",
            "sha256": row.get("sha256") or _sha(json.dumps(row, sort_keys=True,
                                                          ensure_ascii=False).encode()),
            "aliases": row.get("aliases") or [],
            "rule_ids": [r.get("rule_id") for r in row.get("rules") or []],
            "summary": "客户规则数据库档案（"
                       + ("；".join(r.get("rule_name") or r.get("rule_id")
                                    for r in (row.get("rules") or [])) or "无规则")
                       + "）",
            "scope": "数据库已启用档案",
        })
    return out


def load_profile(profile_id: str, db_rows: list[dict] | None = None) -> dict:
    """返回 {"profile": dict|None, "snapshot": dict, "warnings": [...]}。"""
    if profile_id == GENERIC_ID:
        return {
            "profile": None,
            "snapshot": {
                "profile_id": GENERIC_ID,
                "name": "通用规则",
                "version": "1",
                "source": "simple_packing/rules.py",
                "sha256": None,
                "loaded_at": datetime.now(timezone.utc).isoformat(),
                "profile": None,
            },
            "warnings": [],
        }
    if profile_id in _customer_jsons():
        cfg = _customer_jsons()[profile_id]
        data, sha, rel = _from_json(cfg["path"])
        return {
            "profile": data,
            "snapshot": {
                "profile_id": profile_id,
                "name": data.get("name"),
                "version": f"json@{sha[:12]}",
                "source": rel,
                "sha256": sha,
                "loaded_at": datetime.now(timezone.utc).isoformat(),
                "profile": deepcopy(data),
            },
            "warnings": [],
        }
    if profile_id.startswith("db:"):
        want = profile_id[3:]
        for row in db_rows or []:
            if str(row.get("profile_id")) == want and row.get("enabled", True):
                snap = deepcopy(row)
                snap.pop("sha256", None)
                raw = json.dumps(snap, sort_keys=True, ensure_ascii=False).encode()
                return {
                    "profile": row,
                    "snapshot": {
                        "profile_id": profile_id,
                        "name": row.get("name"),
                        "version": str(row.get("version")),
                        "source": f"db:customer_rule_profiles#{want}",
                        "sha256": _sha(raw),
                        "loaded_at": datetime.now(timezone.utc).isoformat(),
                        "profile": snap,
                    },
                    "warnings": [],
                }
    raise ValueError(f"UNKNOWN_PROFILE: {profile_id}")


def customer_mismatch(profile: dict | None, detected_company: str | None) -> list[dict]:
    """客户名称不一致 → 明显警告，要求显式确认；不自动改写来源数据。"""
    if profile is None or not detected_company:
        return []
    tokens = list(profile.get("aliases") or [])
    tokens.append(str(profile.get("name") or ""))
    company = str(detected_company)
    for token in tokens:
        if token and token in company:
            return []
    return [{
        "code": "CUSTOMER_PROFILE_MISMATCH",
        "severity": "warning",
        "message": (f"上传文件识别客户「{company}」与所选规则档案"
                    f"「{profile.get('name')}」不一致；本次为手动指定规则，"
                    "不会把上传资料改成该客户数据。请明确确认后继续。"),
        "detected_company": company,
        "selected_profile": profile.get("name"),
        "requires_confirmation": True,
    }]
