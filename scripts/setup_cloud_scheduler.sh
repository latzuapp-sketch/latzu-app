#!/usr/bin/env bash
#
# setup_cloud_scheduler.sh — provision the two Cloud Scheduler cron jobs that
# pulse the Latzu backend.
#
#   • latzu-tick                 → POST /api/cron/tick                 every minute
#   • latzu-nightly-reflection   → POST /api/cron/nightly-reflection   daily at 03:00 UTC
#
# Both jobs send the X-Cron-Secret header with $CRON_SECRET so the backend can
# refuse unauthenticated calls.
#
# Prereqs:
#   1. Google Cloud SDK installed and authenticated (gcloud auth login).
#   2. The Cloud Scheduler API enabled in the project:
#        gcloud services enable cloudscheduler.googleapis.com
#   3. The backend deployed somewhere with a public HTTPS URL (Cloud Run).
#   4. CRON_SECRET set in the backend's env (settings.cron_secret) AND exported
#      in this shell so we can pass it to the job.
#
# Usage:
#   PROJECT_ID=latzu-prod \
#   REGION=us-central1 \
#   API_BASE_URL=https://latzu-api-XXXX.us-central1.run.app \
#   CRON_SECRET=$(cat .env | grep ^CRON_SECRET= | cut -d= -f2) \
#   bash scripts/setup_cloud_scheduler.sh
#
# To remove later:
#   gcloud scheduler jobs delete latzu-tick               --location=$REGION
#   gcloud scheduler jobs delete latzu-nightly-reflection --location=$REGION

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-}"
REGION="${REGION:-us-central1}"
API_BASE_URL="${API_BASE_URL:-}"
CRON_SECRET="${CRON_SECRET:-}"

if [[ -z "$PROJECT_ID" || -z "$API_BASE_URL" || -z "$CRON_SECRET" ]]; then
  echo "Missing required env vars. Need PROJECT_ID, API_BASE_URL, CRON_SECRET." >&2
  exit 1
fi

echo "→ Project: $PROJECT_ID"
echo "→ Region:  $REGION"
echo "→ API:     $API_BASE_URL"
echo

# Ensure the API is enabled (no-op if already on).
gcloud services enable cloudscheduler.googleapis.com --project="$PROJECT_ID"

# ─── Job 1: latzu-tick (every minute) ──────────────────────────────────────────
JOB_NAME_TICK="latzu-tick"
TICK_URL="${API_BASE_URL%/}/api/cron/tick"

if gcloud scheduler jobs describe "$JOB_NAME_TICK" \
      --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
  echo "→ Updating existing $JOB_NAME_TICK"
  gcloud scheduler jobs update http "$JOB_NAME_TICK" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --schedule="* * * * *" \
    --time-zone="UTC" \
    --uri="$TICK_URL" \
    --http-method=POST \
    --update-headers="X-Cron-Secret=${CRON_SECRET}" \
    --attempt-deadline=30s
else
  echo "→ Creating $JOB_NAME_TICK"
  gcloud scheduler jobs create http "$JOB_NAME_TICK" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --description="Latzu — drain due notifications every minute" \
    --schedule="* * * * *" \
    --time-zone="UTC" \
    --uri="$TICK_URL" \
    --http-method=POST \
    --headers="X-Cron-Secret=${CRON_SECRET}" \
    --attempt-deadline=30s
fi

# ─── Job 2: latzu-nightly-reflection (daily at 03:00 UTC) ─────────────────────
JOB_NAME_REFL="latzu-nightly-reflection"
REFL_URL="${API_BASE_URL%/}/api/cron/nightly-reflection"

if gcloud scheduler jobs describe "$JOB_NAME_REFL" \
      --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
  echo "→ Updating existing $JOB_NAME_REFL"
  gcloud scheduler jobs update http "$JOB_NAME_REFL" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --schedule="0 3 * * *" \
    --time-zone="UTC" \
    --uri="$REFL_URL" \
    --http-method=POST \
    --update-headers="X-Cron-Secret=${CRON_SECRET}" \
    --attempt-deadline=540s
else
  echo "→ Creating $JOB_NAME_REFL"
  gcloud scheduler jobs create http "$JOB_NAME_REFL" \
    --project="$PROJECT_ID" \
    --location="$REGION" \
    --description="Latzu — nightly deep reflection per active user" \
    --schedule="0 3 * * *" \
    --time-zone="UTC" \
    --uri="$REFL_URL" \
    --http-method=POST \
    --headers="X-Cron-Secret=${CRON_SECRET}" \
    --attempt-deadline=540s
fi

echo
echo "✓ Cloud Scheduler jobs are live. Verify with:"
echo "    gcloud scheduler jobs list --project=$PROJECT_ID --location=$REGION"
echo
echo "Force a one-off run:"
echo "    gcloud scheduler jobs run $JOB_NAME_TICK --project=$PROJECT_ID --location=$REGION"
