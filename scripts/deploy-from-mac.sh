#!/usr/bin/env bash
# Run on the Mac: push to GitHub (the server pulls from there), then run deploy.sh on the server.
set -euo pipefail
cd "$(dirname "$0")/.."
git push -q
ssh -o BatchMode=yes postline-oracle 'sudo bash -s' < deploy.sh
