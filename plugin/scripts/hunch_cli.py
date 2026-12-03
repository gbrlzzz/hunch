#!/usr/bin/env python3
"""Entry point of the `hunch` command (started by pyrun.sh with Python 3.11+)."""
import pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from hunch.cli import main  # noqa: E402

main()
