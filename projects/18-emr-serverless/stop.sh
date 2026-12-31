#!/usr/bin/env bash
# Cancel all jobs of an EMR Serverless application and stop it. Usage: stop.sh <application id>
set -euo pipefail
export AWS_DEFAULT_REGION=us-east-1 AWS_PAGER=""

state() { aws emr-serverless get-application --application-id "$1" --query application.state --output text; }

jobs="$(aws emr-serverless list-job-runs --application-id "$1" \
  --states SUBMITTED PENDING SCHEDULED RUNNING QUEUED --query 'jobRuns[].id' --output text)"
for job in $jobs; do
  [[ "$job" == None ]] || aws emr-serverless cancel-job-run --application-id "$1" --job-run-id "$job" >/dev/null
done

for _ in $(seq 60); do
  case "$(state "$1")" in
    CREATED | STOPPED | TERMINATED) exit 0 ;;
    STARTED) aws emr-serverless stop-application --application-id "$1" >/dev/null || true ;; # a job may still be ending
  esac
  sleep 5
done
echo "application $1 does not stop" >&2
exit 1
