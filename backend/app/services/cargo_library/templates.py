"""Three-tier cargo template store with append-only versions and snapshots.

Tiers:
- ``system``   : public base templates shipped with the app (read-only at runtime).
- ``customer`` : per-customer templates, isolated by ``customer_id``.
- ``ephemeral``: task-local, never persisted to the shared store.

Rules:
- Editing a template creates a NEW immutable version; history is append-only.
- A formal Plan stores a *snapshot* of the version it used, so later template
  edits cannot rewrite history.
- This store never writes a LoadingPlan and never touches the production rules.
"""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schema import CARGO_TYPES, SCHEMA_VERSION, UNKNOWN, get_type, validate_instance

_RESOURCE_DIR = Path(__file__).resolve().parents[2] / "resources" / "cargo_library"
_CUSTOMER_FILE = _RESOURCE_DIR / "customer_templates.json"
_SYSTEM_FILE = _RESOURCE_DIR / "system_templates.json"
_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load(path: Path) -> dict:
    if not path.exists():
        return {"version": SCHEMA_VERSION, "templates": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": SCHEMA_VERSION, "templates": []}
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("templates", [])
    return data


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _default_system_templates() -> dict:
    """Public templates: geometry only.  No unverified bearing numbers."""
    def entry(tid, name, values, note=""):
        return {
            "template_id": f"sys::{tid}",
            "name": name,
            "tier": "system",
            "customer_id": None,
            "type_id": tid,
            "values": values,
            "note": note,
            "version": 1,
            "enabled": True,
            "created_at": "2026-11-25T00:00:00+00:00",
            "updated_at": "2026-11-25T00:00:00+00:00",
        }

    templates = [
        entry("box", "标准纸箱", {
            "length_mm": None, "width_mm": None, "height_mm": None,
            "gross_weight_kg": None, "quantity": 1,
            "orientation_policy": "horizontal_90", "stackable": True,
            "top_load_status": UNKNOWN,
        }, "仅基础几何，尺寸与承重需按实际箱单填写。"),
        entry("box", "普通木箱", {
            "length_mm": None, "width_mm": None, "height_mm": None,
            "gross_weight_kg": None, "quantity": 1,
            "orientation_policy": "fixed", "stackable": True,
            "top_load_status": UNKNOWN,
        }, "默认仅原姿态；可否叠放需客户确认。"),
        entry("drum", "普通铁桶", {
            "diameter_mm": None, "height_mm": None, "gross_weight_kg": None,
            "quantity": 1, "upright_only": True, "stackable": False,
            "anti_roll_required": True, "top_load_status": UNKNOWN,
        }, "保守外接包络；防滚为提示，未进入碰撞计算。"),
        entry("drum", "可叠放空桶", {
            "diameter_mm": None, "height_mm": None, "gross_weight_kg": None,
            "quantity": 1, "upright_only": True, "stackable": True,
            "anti_roll_required": True, "top_load_status": UNKNOWN,
        }, "仅在客户确认承重后使用。"),
        entry("pallet", "标准木托盘", {
            "pallet_length_mm": None, "pallet_width_mm": None,
            "pallet_height_mm": None, "load_height_mm": None,
            "pallet_weight_kg": None, "load_weight_kg": None, "quantity": 1,
            "stackable": False, "top_load_status": UNKNOWN,
        }, "整体包络；叉孔/悬空未建模。"),
        entry("bar", "常见钢管", {
            "length_mm": None, "section_shape": "circle",
            "section_width_mm": None, "gross_weight_kg": None, "quantity": 1,
            "orientation_policy": "fixed", "dunnage_required": True,
            "lashing_required": True, "top_load_status": UNKNOWN,
        }, "长条包络；垫木与绑扎为作业要求。"),
        entry("machine", "一般机械设备", {
            "length_mm": None, "width_mm": None, "height_mm": None,
            "gross_weight_kg": None, "quantity": 1,
            "orientation_policy": "fixed", "stackable": False,
            "fixing_required": True, "top_load_status": UNKNOWN,
        }, "重心/吊装为数据记录，未做倾覆精确验证。"),
    ]
    return {"version": SCHEMA_VERSION, "templates": templates, "history": {}}


class TemplateStore:
    """File-backed store.  System tier is seeded on first read, never rewritten."""

    def __init__(self, resource_dir: Path | None = None):
        self._dir = Path(resource_dir) if resource_dir else _RESOURCE_DIR
        self._customer_file = self._dir / "customer_templates.json"
        self._system_file = self._dir / "system_templates.json"

    # -- storage -----------------------------------------------------------
    def _system(self) -> dict:
        if not self._system_file.exists():
            data = _default_system_templates()
            _atomic_write(self._system_file, data)
            return data
        return _load(self._system_file)

    def _customer(self) -> dict:
        return _load(self._customer_file)

    def _all(self) -> list[dict]:
        out = []
        out.extend(self._system()["templates"])
        out.extend(self._customer()["templates"])
        return out

    @staticmethod
    def _public(t: dict, include_values: bool = True) -> dict:
        d = {
            "template_id": t["template_id"], "name": t["name"],
            "tier": t["tier"], "customer_id": t.get("customer_id"),
            "type_id": t["type_id"], "capability": get_type(t["type_id"])["capability"]
            if get_type(t["type_id"]) else "UNSUPPORTED",
            "version": t.get("version", 1), "enabled": t.get("enabled", True),
            "note": t.get("note", ""),
            "created_at": t.get("created_at"), "updated_at": t.get("updated_at"),
        }
        if include_values:
            d["values"] = deepcopy(t.get("values", {}))
        return d

    # -- read --------------------------------------------------------------
    def list(self, *, customer_id: str | None = None,
             tier: str | None = None, type_id: str | None = None,
             include_disabled: bool = False) -> list[dict]:
        with _LOCK:
            rows = []
            for t in self._all():
                if not include_disabled and not t.get("enabled", True):
                    continue
                if customer_id is not None and t.get("customer_id") != customer_id \
                        and t["tier"] != "system":
                    continue
                if tier is not None and t["tier"] != tier:
                    continue
                if type_id is not None and t["type_id"] != type_id:
                    continue
                rows.append(self._public(t))
            return rows

    def get(self, template_id: str) -> dict | None:
        with _LOCK:
            for t in self._all():
                if t["template_id"] == template_id:
                    return self._public(t)
            return None

    def history(self, template_id: str) -> list[dict]:
        with _LOCK:
            for store_path in (self._system_file, self._customer_file):
                data = _load(store_path)
                versions = data.get("history", {}).get(template_id)
                if versions:
                    return [deepcopy(v) for v in versions]
            return []

    # -- write (customer tier only) ----------------------------------------
    def upsert(self, *, template_id: str | None, name: str, customer_id: str,
               type_id: str, values: dict, note: str = "") -> dict:
        if not get_type(type_id):
            raise ValueError(f"UNKNOWN_CARGO_TYPE: {type_id}")
        check = validate_instance(type_id, values)
        if not check["valid"]:
            raise ValueError("INVALID_TEMPLATE: " + "; ".join(
                e.get("message", "") for e in check["errors"]))
        with _LOCK:
            data = self._customer()
            now = _now()
            tid = template_id or f"cus::{customer_id}::{int(datetime.now().timestamp() * 1000)}"
            existing = next((t for t in data["templates"] if t["template_id"] == tid), None)
            if existing:
                # append-only history: freeze the previous version first
                hist = data.setdefault("history", {}).setdefault(tid, [])
                frozen = deepcopy(existing)
                frozen["frozen_at"] = now
                hist.append(frozen)
                existing.update({
                    "name": name, "type_id": type_id, "values": deepcopy(values),
                    "note": note, "version": int(existing.get("version", 1)) + 1,
                    "updated_at": now,
                })
                row = existing
            else:
                row = {
                    "template_id": tid, "name": name, "tier": "customer",
                    "customer_id": customer_id, "type_id": type_id,
                    "values": deepcopy(values), "note": note, "version": 1,
                    "enabled": True, "created_at": now, "updated_at": now,
                }
                data["templates"].append(row)
            _atomic_write(self._customer_file, data)
            return self._public(row)

    def set_enabled(self, template_id: str, enabled: bool) -> dict | None:
        """Disable (tombstone) a customer template without deleting history."""
        with _LOCK:
            data = self._customer()
            row = next((t for t in data["templates"] if t["template_id"] == template_id), None)
            if not row:
                return None
            row["enabled"] = bool(enabled)
            row["updated_at"] = _now()
            _atomic_write(self._customer_file, data)
            return self._public(row)

    # -- snapshot ----------------------------------------------------------
    @staticmethod
    def snapshot(template: dict) -> dict:
        """Immutable copy to embed into a formal Plan / CargoInstance."""
        return {
            "template_id": template.get("template_id"),
            "template_name": template.get("name"),
            "template_version": template.get("version"),
            "type_id": template.get("type_id"),
            "schema_version": SCHEMA_VERSION,
            "values": deepcopy(template.get("values", {})),
            "capability": template.get("capability"),
            "snapshotted_at": _now(),
        }


_STORE: TemplateStore | None = None


def get_store() -> TemplateStore:
    global _STORE
    if _STORE is None:
        _STORE = TemplateStore()
    return _STORE
