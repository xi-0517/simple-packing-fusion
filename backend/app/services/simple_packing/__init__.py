"""Independent simple container loading ("简易智能装箱").

Deliberately separate from the professional ``services.loading`` rule chain: this
package does not import a customer profile, does not touch ``plan_service`` and
never writes to it.  It only reuses the passive, data-only pieces the existing
engine already provides (``CargoPackage``, ``ContainerProfile``, ``Placement``,
the 2D view renderer and the mass vocabulary), so the two entries cannot
disagree about a container's dimensions or a package's mass.

The rules implemented here are the ones the business specified for this module:

* fill first -- maximise the number of physical packages loaded;
* one lower package may carry several upper packages, each fully supported and
  mutually non-overlapping in plan view;
* the total weight of *everything* above a package may exceed that package's own
  weight by at most 25 kg (an absolute difference, not a percentage);
* weight balance is an optimisation target between candidates that load the
  same number of packages, and the numeric offsets are reported without
  inventing a tolerance.

Nothing here claims a package can survive the load: 25 kg is a planning rule
the business set, not a manufacturer's top-load rating, and the result says so.
"""

from .service import (  # noqa: F401
    MODULE_ID,
    RULE_VERSION,
    build_packages,
    solve_packing,
)

__all__ = ["MODULE_ID", "RULE_VERSION", "build_packages", "solve_packing"]
