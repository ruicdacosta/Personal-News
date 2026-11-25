"""Entry point for ``python -m daily_intelligence``."""

from __future__ import annotations

import sys

from daily_intelligence.cli import main

if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main())
