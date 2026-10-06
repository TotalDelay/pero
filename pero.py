#!/usr/bin/env python3
"""Pero - a paged .docx editor."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pero.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
