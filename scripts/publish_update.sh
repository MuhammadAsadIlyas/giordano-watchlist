#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
MSG="${1:-Update Giordano Watchlist ($(date +%Y-%m-%d))}"

python3 scripts/rebuild_manifest.py
git add -A
if git diff --cached --quiet; then
  echo "No changes to publish."
  exit 0
fi
git commit -m "$MSG"
git push origin main
echo "Pushed update — GitHub Pages auto-deploying now."
