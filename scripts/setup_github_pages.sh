#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
REPO_NAME="${1:-giordano-watchlist}"

if ! gh auth status >/dev/null 2>&1; then
  echo "Signing into GitHub CLI..."
  gh auth login --hostname github.com --git-protocol https --web
fi

GH_USER="$(gh api user -q .login)"

if ! git remote get-url origin >/dev/null 2>&1; then
  echo "Creating public GitHub repository ${GH_USER}/${REPO_NAME} (required for free GitHub Pages)..."
  gh repo create "${REPO_NAME}" --public --source=. --remote=origin --push
else
  git push -u origin main
fi

echo "Enabling GitHub Pages via GitHub Actions workflow..."
gh api -X POST "repos/${GH_USER}/${REPO_NAME}/pages" -f build_type=workflow >/dev/null 2>&1 || \
gh api -X PUT "repos/${GH_USER}/${REPO_NAME}/pages" -f build_type=workflow >/dev/null 2>&1 || true

echo ""
echo "Setup complete!"
echo "Fixed Public URL: https://${GH_USER}.github.io/${REPO_NAME}/"
echo "Dashboard Password: Giordano"
echo "Every future 'git push' automatically updates the live link in ~20 seconds."
