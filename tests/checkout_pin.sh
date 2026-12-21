#!/bin/bash
# Require every checkout in this workflow to use the reviewed v7.0.1 commit.

set -euo pipefail

main() {
  cd "$(dirname "${BASH_SOURCE[0]}")/.."
  grep -F 'args: [--write, -i, "2", -ci, -bn, -sr]' \
    .pre-commit-config.yaml >/dev/null
  local pin='actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1'
  awk -v pin="$pin" '
    $1 == "-" && $2 == "uses:" && $3 ~ /^actions\/checkout@/ {
      count++
      if ($3 != pin) {
        print "Unexpected checkout revision at line " NR > "/dev/stderr"
        bad = 1
      }
    }
    END {exit (!count || bad)}
  ' .github/workflows/ci.yml
}

main "$@"
