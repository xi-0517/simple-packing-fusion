"""V3.2 unified Benchmark registry (fixed real-order test set).

Input SHA256, customer-rule identity, container codes and search budget are
recorded for every case so all phases compare under identical conditions.
Development and hold-out sets are separated to avoid tuning on a single order.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..manifest import CargoPackage, expand_packages

ROOT = Path(__file__).resolve().parents[5]  # v32→loading→services→app→backend→repo


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "FILE_MISSING"


def _packages_from_json(path: Path) -> list[CargoPackage]:
    from dataclasses import fields
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("packages") if isinstance(payload, dict) else payload
    allowed = {f.name for f in fields(CargoPackage)}
    return expand_packages([CargoPackage(**{k: v for k, v in row.items() if k in allowed})
                            for row in rows])


def _packages_from_xlsx(path: Path, *, profile: dict | None = None) -> list[CargoPackage]:
    from ..cargo_adapter import adapt_packages, parse_document
    customer_id = None
    if profile and "示例" in str(profile.get("customer_name") or profile.get("name") or ""):
        customer_id = "sample"
    shipment = parse_document(path.read_bytes(), path.name, customer_id=customer_id)
    return expand_packages(adapt_packages(shipment))


@dataclass(frozen=True)
class BenchCase:
    case_id: str
    category: str                 # A..G
    name: str
    source_path: Path
    source_sha256: str
    package_count_expected: int
    container_codes: tuple[str, ...]
    profile_path: Path | None
    profile_sha256: str
    set_split: str                # "dev" | "holdout"
    known_reference: str
    loader: str = "json"          # "json" | "xlsx"

    def load(self) -> list[CargoPackage]:
        if self.loader == "json":
            return _packages_from_json(self.source_path)
        profile = json.loads(self.profile_path.read_text(encoding="utf-8")) \
            if self.profile_path and self.profile_path.exists() else None
        return _packages_from_xlsx(self.source_path, profile=profile)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id, "category": self.category, "name": self.name,
            "source_path": str(self.source_path.relative_to(ROOT))
            if self.source_path.is_relative_to(ROOT) else str(self.source_path),
            "source_sha256": self.source_sha256,
            "package_count_expected": self.package_count_expected,
            "container_codes": list(self.container_codes),
            "profile_path": str(self.profile_path.relative_to(ROOT))
            if self.profile_path and self.profile_path.is_relative_to(ROOT)
            else str(self.profile_path),
            "profile_sha256": self.profile_sha256,
            "set_split": self.set_split,
            "known_reference": self.known_reference,
            "loader": self.loader,
        }


def build_registry() -> dict[str, BenchCase]:
    sample_profile = ROOT / "backend/app/resources/sample_customer_profile.json"
    ph = _sha(sample_profile)
    no_profile = Path("N/A")
    cases: list[BenchCase] = [
        BenchCase(
            "DEMO2026001", "A/D/E/F/G", "示例订单 A（80件/3柜，核心回归）",
            ROOT / "samples/demo_order_a.json",
            _sha(ROOT / "samples/demo_order_a.json"), 80,
            ("20GP", "20GP", "20GP"), sample_profile, ph, "dev",
            "Base=79/80; seed20269022=80/80; formal STACK_DATA_MISSING", "json",
        ),
        BenchCase(
            "DEMO_ORDER_B", "D/F/G", "示例订单 B（54件/2柜，严格重物在下）",
            ROOT / "samples/demo_order_b.xlsx",
            _sha(ROOT / "samples/demo_order_b.xlsx"), 54,
            ("20GP", "20GP"), sample_profile, ph, "dev",
            "默认与opt-in均54/54；opt-in触发额外柜位=负向影响", "xlsx",
        ),
        BenchCase(
            "DEMO_ORDER_C", "E/G", "示例订单 C（98件/3柜，多柜分配）",
            ROOT / "samples/demo_order_c.json",
            _sha(ROOT / "samples/demo_order_c.json"), 98,
            ("20GP", "20GP", "20GP"), sample_profile, ph, "holdout",
            "示例订单 C 的历史解析产物（不随仓库分发）", "json",
        ),
        BenchCase(
            "DEMO1113", "B", "DEMO 11.13 箱规（17 件大小异构）",
            ROOT / "samples/demo_1113_v17.json",
            _sha(ROOT / "samples/demo_1113_v17.json"), 17,
            ("20GP",), no_profile, "N/A", "holdout",
            "单柜异构样本", "json",
        ),
        BenchCase(
            "DEMO_BOOKING_A", "A/F", "示例订舱单 A（13件，生产9件→13件）",
            ROOT / "samples/demo_booking_a.xlsx",
            _sha(ROOT / "samples/demo_booking_a.xlsx"), 24,
            ("20GP",), no_profile, "N/A", "dev",
            "V3.0 P3: 9件/10.947m3 → 13件/14.607m3", "xlsx",
        ),
        BenchCase(
            "D1119", "A/F", "示例订舱单 B（15件，生产9件→15件）",
            ROOT / "samples/demo_booking_b.xlsx",
            _sha(ROOT / "samples/demo_booking_b.xlsx"), 29,
            ("20GP",), no_profile, "N/A", "holdout",
            "V3.0 P3: 9件/11.091m3 → 15件/16.847m3", "xlsx",
        ),
        BenchCase(
            "DEMO_BOOKING_C", "B/C", "示例订舱单 C（9件，同尺寸摞放）",
            ROOT / "samples/demo_booking_c.xlsx",
            _sha(ROOT / "samples/demo_booking_c.xlsx"), 9,
            ("20GP",), no_profile, "N/A", "holdout",
            "同尺寸可摞放；非backend内置规则", "xlsx",
        ),
    ]
    return {c.case_id: c for c in cases}


REGISTRY = build_registry()


def load_case(case_id: str) -> tuple[list[CargoPackage], dict[str, Any], BenchCase]:
    case = REGISTRY[case_id]
    pkgs = case.load()
    profile: dict[str, Any] = {}
    if case.profile_path.exists():
        profile = json.loads(case.profile_path.read_text(encoding="utf-8"))
    return pkgs, profile, case
