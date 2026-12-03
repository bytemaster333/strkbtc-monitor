#!/usr/bin/env bash
# One-time setup: installs the workflow file that remote tools cannot write.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .github/workflows && cp setup/collect.yml.in .github/workflows/collect.yml
[ -d .git ] || git init -q -b main
echo "ok: workflow installed. Next: python3 collector/collect.py"
