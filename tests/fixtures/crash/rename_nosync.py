"""Write a temp file and rename it over the target, without fsync."""

import os

with open("data.tmp", "w") as f:
    f.write("version-2 complete payload\n")
os.replace("data.tmp", "data.txt")
