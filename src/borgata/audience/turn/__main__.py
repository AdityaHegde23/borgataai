"""`python -m borgata.audience.turn <hit-id>`."""

from __future__ import annotations

import sys

from borgata.audience.turn.runner import main

if __name__ == "__main__":
    sys.exit(main())
