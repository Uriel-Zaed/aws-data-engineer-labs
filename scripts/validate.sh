#!/usr/bin/env bash
# Validate every project's Terraform without AWS credentials or remote state.
set -euo pipefail
cd "$(dirname "$0")/.."
for dir in projects/*/terraform; do
  echo "validate $dir"
  terraform -chdir="$dir" init -backend=false -input=false >/dev/null
  terraform -chdir="$dir" validate
done
