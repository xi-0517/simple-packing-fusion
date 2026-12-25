#!/usr/bin/env python3
"""Start an isolated local development backend for Simple Packing Fusion.

Safety rules built into this launcher (it is a developer helper, NOT an
installer):

* Refuses to bind port 8000 — the protected production baseline port. Use the
  dedicated verification port (default 8012) or pass another free port.
* Refuses to run with ``SPF_APP_ENV=production``.
* Requires an explicit ``SPF_DATA_DIR`` or ``--data-dir`` so verification never
  writes into a shared production storage directory; defaults to
  ``<repo>/local-data`` if neither is set.
* Experimental solver routes stay off unless ``--experimental`` is passed
  (and are still gated server-side by app env + SPF_ENABLE_EXPERIMENTAL_SOLVER_API).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND = REPO_ROOT / "backend"
PROTECTED_PORT = 8000


def main() -> int:
    parser = argparse.ArgumentParser(description="Run isolated Fusion backend (default port 8012)")
    parser.add_argument("--port", type=int, default=8012)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data-dir", default=None, help="Isolated data root (sets SPF_DATA_DIR)")
    parser.add_argument("--experimental", action="store_true", help="Enable experimental solver API")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    if args.port == PROTECTED_PORT:
        print(f"Refusing to bind protected port {PROTECTED_PORT}; use 8012 or another free port.", file=sys.stderr)
        return 2
    if os.getenv("SPF_APP_ENV", "").strip().lower() == "production":
        print("Refusing to start: SPF_APP_ENV=production is not allowed for a dev launcher.", file=sys.stderr)
        return 2

    data_dir = Path(args.data_dir or os.getenv("SPF_DATA_DIR") or (REPO_ROOT / "local-data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("SPF_APP_ENV", "development")
    os.environ["SPF_DATA_DIR"] = str(data_dir)
    if args.experimental:
        os.environ["SPF_ENABLE_EXPERIMENTAL_SOLVER_API"] = "true"

    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
    import uvicorn  # noqa: E402

    print(f"[fusion] starting on http://{args.host}:{args.port}  data={data_dir}  experimental={args.experimental}")
    uvicorn.run("app.main:app", host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
