"""Independent 3D solver prototype (V4.3).

Public entry points:
  solve_3d(packages, profile, config=...)
  SearchConfig
  box_from_package
  to_canonical_payload
"""
from .models import Box3D, CandidateSolution, Orientation, Placement3D, SearchConfig, Space3D
from .constraints import box_from_package, check_placement
from .space import EMSPool, ExtremePointPool
from .solver import SOLVER3D_VERSION, STRATEGIES, solve_3d
from .adapter import (
    ADAPTER_VERSION, attach_validation, candidate_metrics,
    package_objects, placement_objects, to_canonical_payload,
    validate_candidate,
)

__all__ = [
    "Box3D", "CandidateSolution", "Orientation", "Placement3D", "SearchConfig",
    "Space3D", "box_from_package", "check_placement", "EMSPool", "ExtremePointPool",
    "solve_3d", "SOLVER3D_VERSION", "STRATEGIES",
    "ADAPTER_VERSION", "attach_validation", "candidate_metrics",
    "package_objects", "placement_objects", "to_canonical_payload",
    "validate_candidate",
]
