# Releasing invariex

The version lives in exactly one place: `__version__` in `invariex/__init__.py`.
The wheel, sdist, `invariex --version`, the MCP server info and SARIF reports
all read it from there (the build uses hatch's dynamic version).

Users see the version they run with `invariex --version` or `pip show invariex`.

## Cutting a release

1. Bump the version (the script refuses to keep the current one):

   ```
   python3 scripts/bump_version.py patch   # or minor, major, or an explicit 0.3.0
   ```

2. Commit the bump and merge it to main.

3. Tag and push:

   ```
   git tag v0.3.0
   git push origin v0.3.0
   ```

4. The release workflow checks the tag matches `__version__` (a mismatch fails
   loudly, so a release can never ship an unbumped or mismatched version),
   builds and smoke-tests the wheel, and publishes to PyPI with trusted
   publishing. No token is stored anywhere.

PyPI also refuses a version that already exists, so a forgotten bump fails at
two independent gates.
