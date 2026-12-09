#!/usr/bin/env python3
"""Run GPS: General Problem Solver."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend"))

from main import main

if __name__ == "__main__":
    main()
