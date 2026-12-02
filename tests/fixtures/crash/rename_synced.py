"""Write a temp file, fsync it, rename it, fsync the directory."""

import os

with open("data.tmp", "w") as f:
    f.write("version-2 complete payload\n")
    f.flush()
    os.fsync(f.fileno())
os.replace("data.tmp", "data.txt")
fd = os.open(".", os.O_RDONLY)
os.fsync(fd)
os.close(fd)
