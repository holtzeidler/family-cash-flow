#!/usr/bin/env bash
# Fail when a tracked source file still contains unresolved git merge conflict markers.
# No dependencies beyond bash, git and awk.
#
# Usage:
#   scripts/check-merge-conflict-markers.sh            check every tracked source file
#   scripts/check-merge-conflict-markers.sh FILE...    check only these files (used by the unit test)
#
# What counts as a conflict marker (at the very start of a line, as git writes them):
#   <<<<<<<            or  <<<<<<< label       start of "ours"
#   |||||||            or  ||||||| label       diff3 common ancestor (only inside an open block)
#   =======                                    divider (only inside an open block)
#   >>>>>>>            or  >>>>>>> label       end of "theirs"
# A bare ======= line only counts after a start marker, so separator comments such as
# "/* ======= */", "# =======", Markdown underlines and indented fixtures never trigger it.
# Markdown and docs are not checked; they may legitimately show conflict examples.
set -uo pipefail
cd "$(dirname "$0")/.."

EXTENSIONS=(css js mjs cjs html htm py sh sql yml yaml json toml)

if [ "$#" -gt 0 ]; then
  files=("$@")
else
  pathspecs=()
  for ext in "${EXTENSIONS[@]}"; do pathspecs+=("*.$ext"); done
  files=()
  while IFS= read -r -d '' f; do files+=("$f"); done < <(git ls-files -z -- "${pathspecs[@]}" ':!:docs/**')
fi

if [ "${#files[@]}" -eq 0 ]; then
  echo "No source files to check."
  exit 0
fi

awk '
  FNR == 1 { open = 0 }
  { line = $0; sub(/\r$/, "", line) }
  line ~ /^<<<<<<<( |$)/ { report("start marker (<<<<<<<)"); open = 1; next }
  line ~ /^>>>>>>>( |$)/ { report("end marker (>>>>>>>)"); open = 0; next }
  open && line ~ /^\|\|\|\|\|\|\|( |$)/ { report("common-ancestor marker (|||||||)"); next }
  open && line == "=======" { report("divider (=======)"); next }
  function report(what) {
    printf "::error file=%s,line=%d::Unresolved merge conflict %s\n", FILENAME, FNR, what
    printf "%s:%d: unresolved merge conflict %s\n", FILENAME, FNR, what > "/dev/stderr"
    found = 1
  }
  END { exit found ? 1 : 0 }
' "${files[@]}"
status=$?

if [ "$status" -ne 0 ]; then
  echo "Merge conflict markers found. Resolve them before merging or deploying." >&2
  exit 1
fi
echo "No merge conflict markers in ${#files[@]} source files."
