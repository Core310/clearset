#!/usr/bin/env python3
"""
CLI entrypoint for ClearSet Deep Research & Academic Literature Discovery (cs-research).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clearset.research import main

if __name__ == "__main__":
    main()
