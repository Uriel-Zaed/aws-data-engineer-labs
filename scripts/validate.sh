#!/usr/bin/env bash
# Validate every project's Terraform without AWS credentials or remote state.
set -euo pipefail
cd "$(dirname "$0")/.."
# One shared copy of the 700 MB AWS provider instead of one per project
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"
for dir in projects/*/terraform; do
  echo "validate $dir"
  terraform -chdir="$dir" init -backend=false -input=false >/dev/null
  terraform -chdir="$dir" validate
done
