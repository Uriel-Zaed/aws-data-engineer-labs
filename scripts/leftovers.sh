#!/usr/bin/env bash
# List AWS resources that still carry this repo's Project tag.
# Exit code 1 means something other than the permanent bootstrap was found.
set -euo pipefail
export AWS_PAGER=""
REGION="${AWS_REGION:-us-east-1}"

found="$(aws resourcegroupstaggingapi get-resources --region "$REGION" \
  --tag-filters Key=Project,Values=aws-data-engineer-labs \
  --query "ResourceTagMappingList[?!(Tags[?Key=='Lab' && Value=='00-bootstrap'])].ResourceARN" \
  --output text)"

if [[ -z "$found" || "$found" == "None" ]]; then
  echo "No leftovers in $REGION."
  exit 0
fi
echo "Still tagged in $REGION:"
tr '\t' '\n' <<<"$found" | sed 's/^/  /'
echo "AWS can list a resource for a while after it is deleted, and KMS keys stay until their"
echo "deletion window ends. For anything else, run: make down P=<number>"
exit 1
