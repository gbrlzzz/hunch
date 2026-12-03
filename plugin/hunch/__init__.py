import sys

if sys.version_info < (3, 11):
    raise SystemExit("Hunch needs Python 3.11+ (install e.g. `brew install python@3.12`, or set HUNCH_PYTHON to a newer interpreter).")
