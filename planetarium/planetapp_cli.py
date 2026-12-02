#!/usr/bin/env python3
"""Convenience launcher so the CLI works under `python3 -I` from this folder."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from planetapp.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
