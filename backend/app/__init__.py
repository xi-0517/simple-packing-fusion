"""Simple Packing Fusion backend package.

The repository root is added to ``sys.path`` so the isolated ``experiments``
package (research solver / harnesses) can be imported from the optional
experiment HTTP surface without installing it.
"""
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
