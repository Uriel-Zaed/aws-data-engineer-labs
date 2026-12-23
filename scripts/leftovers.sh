#!/usr/bin/env bash
# List AWS resources that still carry this repo's Project tag.
# Exit code 1 means something other than the permanent bootstrap was found.
set -euo pipefail
export AWS_PAGER=""
REGION="${AWS_REGION:-us-east-1}"

arns="$(aws resourcegroupstaggingapi get-resources --region "$REGION" \
  --tag-filters Key=Project,Values=aws-data-engineer-labs \
  --query "ResourceTagMappingList[?!(Tags[?Key=='Lab' && Value=='00-bootstrap'])].ResourceARN" \
  --output text)"

found=()
for arn in $arns; do
  [[ "$arn" != "None" ]] || continue
  if [[ "$arn" == arn:aws:kms:*:key/* ]]; then
    # AWS makes every deleted key wait at least 7 days. It costs nothing in that state.
    state="$(aws kms describe-key --region "$REGION" --key-id "$arn" \
      --query KeyMetadata.KeyState --output text)"
    [[ "$state" != "PendingDeletion" ]] || continue
  fi
  found+=("$arn")
done

if [[ ${#found[@]} -eq 0 ]]; then
  echo "No leftovers in $REGION."
  exit 0
fi
echo "Still tagged in $REGION:"
printf '  %s\n' "${found[@]}"
echo "AWS can list a resource for a while after it is deleted."
echo "If something is really still there, run: make down P=<number>"
exit 1
