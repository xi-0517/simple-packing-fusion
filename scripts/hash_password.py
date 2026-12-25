#!/usr/bin/env python3
"""Generate a PBKDF2-HMAC-SHA256 hash accepted by accounts.json.

Usage:
    python scripts/hash_password.py "your-password"
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services.auth.service import hash_password  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1]:
        print(__doc__.strip())
        return 2
    print(hash_password(sys.argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
