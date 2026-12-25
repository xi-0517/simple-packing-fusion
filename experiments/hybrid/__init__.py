"""V4.7 Hybrid Solver additive package (Rule Center -> 2D Seed -> 3D D&R -> Pareto)."""
from .orchestrator import STRATEGIES, run_benchmark, solve_hybrid

__all__ = ["STRATEGIES", "solve_hybrid", "run_benchmark"]
