#!/bin/bash -eu
# Build Clio's Atheris Python fuzz targets for ClusterFuzzLite.
# Each fuzz target exercises pure-stdlib security boundaries (filename
# sanitization, access-tier ceiling governance, prompt-injection detection,
# and deterministic claim-citation verification).

for fuzzer in "$SRC"/clio/fuzz/fuzz_*.py; do
  compile_python_fuzzer "$fuzzer" \
    --paths "$SRC/clio" \
    --hidden-import=sqlite3 \
    --hidden-import=_sqlite3
done
