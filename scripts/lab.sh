#!/usr/bin/env bash
# Deploy, run and destroy a single project.
# Usage: scripts/lab.sh <plan|up|run|down|demo> <project number>
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export AWS_REGION="${AWS_REGION:-us-east-1}"
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_PAGER=""
# One shared copy of the 700 MB AWS provider instead of one per project
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

die() { echo "error: $*" >&2; exit 1; }

action="${1:-}"
number="${2:-}"
[[ "$number" =~ ^[0-9]{2}$ ]] || die "pass a two-digit project number, for example: make demo P=01"

matches=("$ROOT"/projects/"$number"-*)
[[ -d "${matches[0]}" ]] || die "no project numbered $number"
PROJECT="${matches[0]}"
NAME="$(basename "$PROJECT")"
TF_DIR="$PROJECT/terraform"

has_terraform() { [[ -d "$TF_DIR" ]]; }

# Sets ACCOUNT_ID, and refuses to work as the root user.
require_aws() {
  local arn
  arn="$(aws sts get-caller-identity --query Arn --output text)" \
    || die "no working AWS session; sign in with 'aws login'"
  [[ "$arn" != *":root" ]] || die "signed in as the root user; use an IAM user or role instead"
  ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
}

tf_init() {
  if [[ "$number" == "00" ]]; then
    # Bootstrap creates the state bucket, so its own state has to be local.
    terraform -chdir="$TF_DIR" init -input=false >/dev/null
  else
    terraform -chdir="$TF_DIR" init -input=false -reconfigure \
      -backend-config="bucket=de-labs-tfstate-$ACCOUNT_ID" \
      -backend-config="key=$NAME/terraform.tfstate" \
      -backend-config="region=$AWS_REGION" \
      -backend-config="use_lockfile=true" >/dev/null
  fi
}

# Terraform links to the provider in the shared cache. If another 'terraform init' rewrites that file
# during a deployment, the provider is killed and resources can be left behind. So copy it first.
# On a Mac the copy is instant and takes no extra space, because APFS shares the blocks.
own_provider() {
  local link source
  [[ -d "$TF_DIR/.terraform/providers" ]] || return 0
  while IFS= read -r link; do
    source="$(cd "$link" && pwd -P)"
    rm -rf "$link.copy"
    cp -cR "$source" "$link.copy" 2>/dev/null || { rm -rf "$link.copy"; cp -R "$source" "$link.copy"; }
    rm "$link"
    mv "$link.copy" "$link"
  done < <(find "$TF_DIR/.terraform/providers" -type l)
}

# A project with a package.py builds something first, such as the code it uploads.
package() {
  [[ ! -f "$PROJECT/package.py" ]] || "$ROOT/.venv/bin/python" "$PROJECT/package.py"
}

plan() {
  has_terraform || { echo "$NAME runs locally; nothing to deploy"; return; }
  require_aws
  package
  tf_init
  terraform -chdir="$TF_DIR" plan -input=false
}

up() {
  has_terraform || { echo "$NAME runs locally; nothing to deploy"; return; }
  require_aws
  package
  tf_init
  own_provider
  if [[ "$number" == "00" ]]; then
    terraform -chdir="$TF_DIR" apply -input=false # shows the plan and asks first
  else
    terraform -chdir="$TF_DIR" apply -input=false -auto-approve
  fi
}

run() {
  [[ -f "$PROJECT/demo.py" ]] || die "$NAME has no demo to run"
  "$ROOT/.venv/bin/python" "$PROJECT/demo.py"
}

down() {
  has_terraform || return 0
  [[ "$number" != "00" ]] || die "00 holds the Terraform state of every project; see its README to remove it"
  require_aws
  tf_init
  own_provider
  terraform -chdir="$TF_DIR" destroy -input=false -auto-approve
}

teardown_on_exit() {
  local status=$?
  trap - EXIT
  trap '' INT TERM # a second Ctrl-C must not interrupt the destroy
  echo "--- destroying $NAME"
  # A separate process, so that 'set -e' still applies and every failure is reported here.
  if ! "$ROOT/scripts/lab.sh" down "$number"; then
    echo "!!! DESTROY FAILED: $NAME may still cost money. Run: make down P=$number" >&2
    exit 1
  fi
  exit "$status"
}

demo() {
  [[ "$number" != "00" ]] || die "00 is permanent; use: make up P=00"
  if has_terraform; then
    require_aws
    trap teardown_on_exit EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
  fi
  up
  run
}

case "$action" in
  plan | up | run | down | demo) "$action" ;;
  *) die "unknown action '$action'; use plan, up, run, down or demo" ;;
esac
