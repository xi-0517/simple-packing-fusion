"""Read-only three-dimensional residual-space analysis.

Gate 2A adds geometry accounting only.  Nothing in this package creates,
moves, rotates or validates a cargo placement; it consumes an already decided
``placements`` list and reports where the empty space actually is.
"""

from .analyzer import analyze_residual_space, deduplicate_candidate_envelopes
from .matching import MatchBudget, match_cargo_to_envelopes
from .models import CandidateEnvelope, EnvelopeSearchBudget, ResidualBudget
from .residual_fill import FillOptions, apply_residual_fill
from .orientation import (
    Orientation,
    OrientationPolicy,
    enumerate_orientations,
    orientation_report,
    resolve_orientation_policy,
)
from .search import EnvelopeSearchStats, search_maximal_empty_boxes

__all__ = [
    "analyze_residual_space",
    "deduplicate_candidate_envelopes",
    "search_maximal_empty_boxes",
    "CandidateEnvelope",
    "ResidualBudget",
    "EnvelopeSearchBudget",
    "EnvelopeSearchStats",
    # Gate 2B-2 (additive, geometry only -- no placement, no safety verdict)
    "Orientation",
    "OrientationPolicy",
    "enumerate_orientations",
    "orientation_report",
    "resolve_orientation_policy",
    "MatchBudget",
    "match_cargo_to_envelopes",
    # Gate 2B-3 (experimental, default off -- baseline result untouched)
    "FillOptions",
    "apply_residual_fill",
]
