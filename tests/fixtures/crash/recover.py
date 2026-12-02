"""Recovery check: data.txt must hold the old or the new complete payload."""

import sys

text = open("data.txt").read()
if text not in ("version-1 complete payload\n", "version-2 complete payload\n"):
    print("torn or empty data.txt:", repr(text))
    sys.exit(1)
