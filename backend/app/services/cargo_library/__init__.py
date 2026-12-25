"""Cargo Geometry Library -- cargo type taxonomy and reusable templates.

This package is an ADDITIVE layer.  It never replaces ``CargoPackage``, never
changes the production solver base, and never writes a formal ``LoadingPlan``.
Its job is to describe *what a cargo is* (shape, constraints, handling) so a
later Geometry Adapter can feed a conservative envelope into the existing
solver without pretending an approximate model is an exact one.

Module contract:
- ``schema``  : the six cargo types, four-layer model declarations, capability
               states (EXACT / CONSERVATIVE_APPROX / UNSUPPORTED).
- ``templates``: three-tier template store (system / customer / ephemeral),
               append-only versions and immutable snapshots.
- ``adapter`` : turn a typed instance into a conservative AABB envelope for the
               existing solver, always stamping the approximation level.

Everything is data-driven and JSON-serialisable.  No safety bearing number is
invented: unknown capacity stays unknown.
"""

from .schema import (  # noqa: F401
    CARGO_TYPES,
    GEOMETRY_CAPABILITIES,
    SCHEMA_VERSION,
    get_type,
    list_types,
    capability_of,
    validate_instance,
)
from .templates import (  # noqa: F401
    TemplateStore,
    get_store,
)
from .geometry import (  # noqa: F401
    Box, Cylinder, Composite, overlap, collision_scan,
    box_support_area, allowed_orientations,
)
from .rules import (  # noqa: F401
    Item, Finding, IsolationMatrix, validate_support_chain, summarize,
)
from .space_query import (  # noqa: F401
    PlacementBox, EmptyBox, query_point, classify_point_batch,
)
from .solver_adapter import (  # noqa: F401
    prepare_typed_packages, solve_typed_shadow, unplaced_reasons,
)

__all__ = [
    "CARGO_TYPES", "GEOMETRY_CAPABILITIES", "SCHEMA_VERSION",
    "get_type", "list_types", "capability_of", "validate_instance",
    "TemplateStore", "get_store",
    "Box", "Cylinder", "Composite", "overlap", "collision_scan",
    "box_support_area", "allowed_orientations",
    "Item", "Finding", "IsolationMatrix", "validate_support_chain", "summarize",
]
