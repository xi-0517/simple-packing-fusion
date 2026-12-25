"""V3.2 Core Engine Evolution — isolated research / shadow search package.

Public entry: ``controller.run_controller``.
No production Base, customer rule, container preset, database, saved plan or
formal export path is modified by this package.
"""

from . import adapter, alns, beam, bench, controller, core, exact, portfolio, space

__all__ = [
    "adapter", "alns", "beam", "bench", "controller", "core", "exact",
    "portfolio", "space",
]
