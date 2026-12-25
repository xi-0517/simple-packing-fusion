"""ONE_SIDE_COMPACT packing strategy.

The solver convention is x = front->door, y = left wall->right wall, z = floor->up.
This module only defines the customer's cross-container bands and validation;
all coordinates still come from the normal floor/stack solver.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .solver import Placement


STRATEGY_CODE = "ONE_SIDE_COMPACT"
ALGORITHM_VERSION = "1.0"


@dataclass(frozen=True)
class OneSideCompactConfig:
    target_side: str = "LEFT"
    target_width_ratio: float = 0.50
    buffer_ratio: float = 0.30
    minimum_reserved_ratio: float = 0.20
    allow_expansion: bool = False

    def validate(self) -> None:
        values = {
            "target_width_ratio": self.target_width_ratio,
            "buffer_ratio": self.buffer_ratio,
            "minimum_reserved_ratio": self.minimum_reserved_ratio,
        }
        for name, value in values.items():
            if not (0 <= value <= 1):
                raise ValueError(f"INVALID_RATIO:{name}")
        total = self.target_width_ratio + self.buffer_ratio + self.minimum_reserved_ratio
        if abs(total - 1.0) > 1e-9:
            raise ValueError("RATIO_SUM_MUST_EQUAL_1")
        if self.target_side.upper() != "LEFT":
            raise ValueError("ONLY_LEFT_TARGET_SUPPORTED")

    def bounds(self, internal_width_mm: float) -> dict:
        self.validate()
        width = float(internal_width_mm)
        target_end = width * self.target_width_ratio
        buffer_end = width * (self.target_width_ratio + self.buffer_ratio)
        allowed_end = buffer_end if self.allow_expansion else target_end
        return {
            "width_mm": width,
            "target_end_mm": target_end,
            "buffer_start_mm": target_end,
            "buffer_end_mm": buffer_end,
            "reserve_start_mm": buffer_end,
            "allowed_end_mm": allowed_end,
            "actual_expansion_width_mm": allowed_end - target_end,
            "target_ratio": self.target_width_ratio,
            "buffer_ratio": self.buffer_ratio,
            "minimum_reserved_ratio": self.minimum_reserved_ratio,
            "allow_expansion": self.allow_expansion,
        }

    def to_dict(self) -> dict:
        return asdict(self)


def config_from_options(options: dict | None) -> OneSideCompactConfig | None:
    if not options:
        return None
    code = str(options.get("strategy_code") or options.get("code") or "").upper()
    if code and code != STRATEGY_CODE:
        raise ValueError("UNKNOWN_STRATEGY")
    config = OneSideCompactConfig(
        target_side=str(options.get("target_side") or "LEFT").upper(),
        target_width_ratio=float(options.get("target_width_ratio", 0.50)),
        buffer_ratio=float(options.get("buffer_ratio", 0.30)),
        minimum_reserved_ratio=float(options.get("minimum_reserved_ratio", 0.20)),
        allow_expansion=bool(options.get("allow_expansion", False)),
    )
    config.validate()
    return config


def strategy_block(config: OneSideCompactConfig, internal_width_mm: float) -> dict:
    bounds = config.bounds(internal_width_mm)
    return {
        "strategy_code": STRATEGY_CODE,
        "algorithm_version": ALGORITHM_VERSION,
        "target_side": config.target_side,
        "target_width_ratio": config.target_width_ratio,
        "buffer_ratio": config.buffer_ratio,
        "minimum_reserved_ratio": config.minimum_reserved_ratio,
        "allow_expansion": config.allow_expansion,
        "width_mm": bounds["width_mm"],
        "target_end_mm": bounds["target_end_mm"],
        "buffer_start_mm": bounds["buffer_start_mm"],
        "buffer_end_mm": bounds["buffer_end_mm"],
        "reserve_start_mm": bounds["reserve_start_mm"],
        "allowed_end_mm": bounds["allowed_end_mm"],
        "actual_expansion_width_mm": bounds["actual_expansion_width_mm"],
        "regions": {
            "left_main": {"start_mm": 0.0, "end_mm": bounds["target_end_mm"], "ratio": config.target_width_ratio, "color": "blue"},
            "buffer": {"start_mm": bounds["buffer_start_mm"], "end_mm": bounds["buffer_end_mm"], "ratio": config.buffer_ratio, "color": "orange"},
            "right_reserved": {"start_mm": bounds["reserve_start_mm"], "end_mm": bounds["width_mm"], "ratio": config.minimum_reserved_ratio, "color": "gray"},
        },
    }


def validate_placements(placements: list[Placement], config: OneSideCompactConfig,
                        internal_width_mm: float) -> list[dict]:
    bounds = config.bounds(internal_width_mm)
    findings: list[dict] = []
    for p in placements:
        right = p.y + p.width_mm
        if p.y < -1e-3 or right > bounds["allowed_end_mm"] + 1e-3:
            findings.append({
                "code": "ONE_SIDE_BOUNDARY", "severity": "error",
                "message": f"{p.cargo_id} 超出允许的左/扩展装载边界",
                "cargo_ids": [p.cargo_id],
            })
        elif not config.allow_expansion and right > bounds["target_end_mm"] + 1e-3:
            findings.append({
                "code": "BUFFER_LOCKED", "severity": "error",
                "message": f"{p.cargo_id} 进入中间缓冲区，但 allow_expansion=false",
                "cargo_ids": [p.cargo_id],
            })
        if right > bounds["reserve_start_mm"] + 1e-3:
            findings.append({
                "code": "RESERVE_VIOLATION", "severity": "error",
                "message": f"{p.cargo_id} 侵入右侧 20% 强制预留区",
                "cargo_ids": [p.cargo_id],
            })
    return findings
