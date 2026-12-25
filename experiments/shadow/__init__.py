"""V4 Phase C — isolated Shadow packing strategies.

Nothing in this package is the production default.  Every strategy produces a
``Candidate`` that is re-verified by the *production* Validator before any
claim is made.  Package identity (package_id), piece counts, XYZ, mass and
orientation remain traceable from input to verified placement.

Strategies implemented here (all SEARCH-ONLY, never mutate production):
  * simple_block + corner_first + downward  (phase 1)
  * generic_block                            (phase 2, strong heterogeneity)
"""
from .blocks import simple_blocks, generic_blocks, Block
from .placer import shadow_pack, ShadowResult, PlacementSpec

__all__ = [
    "simple_blocks", "generic_blocks", "Block",
    "shadow_pack", "ShadowResult", "PlacementSpec",
]
