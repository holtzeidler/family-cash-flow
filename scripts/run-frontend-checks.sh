#!/usr/bin/env bash
# Syntax-check every frontend script and run every frontend unit test (plain `node`, no dependencies).
set -uo pipefail
cd "$(dirname "$0")/.."

failed=0

echo "== node --check frontend/**/*.js =="
while IFS= read -r f; do
  if ! node --check "$f"; then
    echo "::error file=$f::node --check failed"
    failed=1
  fi
done < <(find frontend -name '*.js' -not -path '*/node_modules/*' | sort)

echo "== frontend unit tests =="
count=0
while IFS= read -r f; do
  count=$((count + 1))
  echo "-- node $f"
  if ! node "$f"; then
    echo "::error file=$f::unit test failed"
    failed=1
  fi
done < <(find frontend -name '*.test.js' -not -path '*/node_modules/*' | sort)
echo "Ran $count frontend unit test files."

exit "$failed"
