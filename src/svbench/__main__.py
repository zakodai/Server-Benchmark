"""Entry point for ``python -m svbench``."""

from __future__ import annotations

import sys

from svbench.cli import main

if __name__ == "__main__":
    sys.exit(main())
