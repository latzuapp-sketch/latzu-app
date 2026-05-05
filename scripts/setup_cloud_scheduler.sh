#!/usr/bin/env bash
#
# setup_cloud_scheduler.sh — provision Cloud Scheduler for Latzu.
#
# Two delivery modes:
#
#   MODE=job   (default, recommended)
#     • Builds a Cloud Run Job from the same image as the API
#     • Schedules a job execution every minute (tick) + nightly (reflection)
#     • Job runs `python -m apps.cron.main <command>`, talks to Neo4j directly,
#       sends WhatsApp/email, exits. The API container can scale to ZERO.
#
#   MODE=http
#     • Schedules HTTP POST to the running API container's /api/cron/* endpoints
#     • Useful only if the API is always up. Cheaper to set up but requires
#       the API to be running 24/7.
#
# Either way:
#   • CRON_SECRET (HTTP mode) authenticates Cloud Scheduler against the API
#   • Job mode uses Cloud Run IAM (no shared secret needed)
#
# Required env (both modes):
#   PROJECT_ID, REGION
#
# Required env (HTTP mode):
#   API_BASE_URL, CRON_SECRET
#
# Required env (Job mode):
#   IMAGE                  — full image path, e.g. gcr.io/$PROJECT_ID/latzu-api:latest
#   NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD     — for the cron job
#   GEMINI_API_KEY          — needed by the nightly reflection (LLM call)
#   WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID       — optional (whatsapp channel)
#   SMTP_HOST / SMTP_USER / SMTP_PASSWORD / SMTP_FROM — optional (email channel)
#
# Examples:
#
#   # Mode 1: Cloud Run Jobs (recommended — API can scale to zero)
#   PROJECT_ID=latzu-prod \
#   REGION=us-central1 \
#   IMAGE=gcr.io/latzu-prod/latzu-api:latest \
#   $(cat .env | xargs) \
#   bash scripts/setup_cloud_scheduler.sh
#
#   # Mode 2: HTTP endpoints
#   MODE=http \
#   PROJECT_ID=latzu-prod \
#   REGION=us-central1 \
#   API_BASE_URL=https://latzu-api-xyz.us-central1.run.app \
#   CRON_SECRET=$(grep ^CRON_SECRET= .env | cut -d= -f2) \
#   bash scripts/setup_cloud_scheduler.sh

set -euo pipefail

MODE="${MODE:-job}"
PROJECT_ID="${PROJECT_ID:-calm-photon-475200-b4}"
REGION="${REGION:-us-central1}"

if [[ -z "$PROJECT_ID" ]]; then
  echo "Missing PROJECT_ID." >&2
  exit 1
fi

echo "→ Project: $PROJECT_ID"
echo "→ Region:  $REGION"
echo "→ Mode:    $MODE"
echo

gcloud services enable cloudscheduler.googleapis.com --project="$PROJECT_ID"
gcloud services enable run.googleapis.com --project="$PROJECT_ID"

# ============================================================================
#  MODE = job — Cloud Run Job + Scheduler (recommended)
# ============================================================================
if [[ "$MODE" == "job" ]]; then
  IMAGE="${IMAGE:-}"
  if [[ -z "$IMAGE" ]]; then
    echo "Missing IMAGE for job mode." >&2
    exit 1
  fi

  # Build env-var assignments for the Cloud Run Job. Optional vars are skipped
  # when not present, so empty strings don't pollute the job config.
  JOB_ENVS=(
    "NEO4J_URI=${NEO4J_URI:?required for job mode}"
    "NEO4J_USERNAME=${NEO4J_USERNAME:?required for job mode}"
    "NEO4J_PASSWORD=${NEO4J_PASSWORD:?required for job mode}"
  )
  [[ -n "${GEMINI_API_KEY:-}" ]]            && JOB_ENVS+=("GEMINI_API_KEY=$GEMINI_API_KEY")
  [[ -n "${VERTEX_AI_PROJECT:-}" ]]         && JOB_ENVS+=("VERTEX_AI_PROJECT=$VERTEX_AI_PROJECT")
  # Model selection — without these the job falls back to the in-code default
  # (gemini-2.0-flash) which Google has deprecated for new users.
  [[ -n "${AI_PROVIDER:-}" ]]               && JOB_ENVS+=("AI_PROVIDER=$AI_PROVIDER")
  [[ -n "${AI_MODEL_NAME:-}" ]]             && JOB_ENVS+=("AI_MODEL_NAME=$AI_MODEL_NAME")
  [[ -n "${AGENT_MODEL_NAME:-}" ]]          && JOB_ENVS+=("AGENT_MODEL_NAME=$AGENT_MODEL_NAME")
  [[ -n "${CONTENT_MODEL_NAME:-}" ]]        && JOB_ENVS+=("CONTENT_MODEL_NAME=$CONTENT_MODEL_NAME")
  [[ -n "${EMBEDDING_MODEL:-}" ]]           && JOB_ENVS+=("EMBEDDING_MODEL=$EMBEDDING_MODEL")
  [[ -n "${WHATSAPP_TOKEN:-}" ]]            && JOB_ENVS+=("WHATSAPP_TOKEN=$WHATSAPP_TOKEN")
  [[ -n "${WHATSAPP_PHONE_NUMBER_ID:-}" ]]  && JOB_ENVS+=("WHATSAPP_PHONE_NUMBER_ID=$WHATSAPP_PHONE_NUMBER_ID")
  [[ -n "${SMTP_HOST:-}" ]]                 && JOB_ENVS+=("SMTP_HOST=$SMTP_HOST")
  [[ -n "${SMTP_PORT:-}" ]]                 && JOB_ENVS+=("SMTP_PORT=$SMTP_PORT")
  [[ -n "${SMTP_USER:-}" ]]                 && JOB_ENVS+=("SMTP_USER=$SMTP_USER")
  [[ -n "${SMTP_PASSWORD:-}" ]]             && JOB_ENVS+=("SMTP_PASSWORD=$SMTP_PASSWORD")
  [[ -n "${SMTP_FROM:-}" ]]                 && JOB_ENVS+=("SMTP_FROM=$SMTP_FROM")

  ENVS_FLAG=$(IFS=','; echo "${JOB_ENVS[*]}")

  # ── Job 1: latzu-cron-tick ────────────────────────────────────────────────
  JOB_TICK="latzu-cron-tick"
  if gcloud run jobs describe "$JOB_TICK" --project="$PROJECT_ID" --region="$REGION" >/dev/null 2>&1; then
    echo "→ Updating existing $JOB_TICK"
    gcloud run jobs update "$JOB_TICK" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,tick" \
      --task-timeout=300s --memory=512Mi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  else
    echo "→ Creating $JOB_TICK"
    gcloud run jobs create "$JOB_TICK" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,tick" \
      --task-timeout=300s --memory=512Mi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  fi

  # ── Job 2: latzu-cron-nightly ─────────────────────────────────────────────
  JOB_NIGHT="latzu-cron-nightly"
  if gcloud run jobs describe "$JOB_NIGHT" --project="$PROJECT_ID" --region="$REGION" >/dev/null 2>&1; then
    echo "→ Updating existing $JOB_NIGHT"
    gcloud run jobs update "$JOB_NIGHT" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,nightly-reflection" \
      --task-timeout=900s --memory=2Gi --cpu=2 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  else
    echo "→ Creating $JOB_NIGHT"
    gcloud run jobs create "$JOB_NIGHT" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,nightly-reflection" \
      --task-timeout=900s --memory=2Gi --cpu=2 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  fi

  # ── Job 3: latzu-cron-classify (auto-tag KnowledgeNodes for /brain chips) ─
  JOB_CLASSIFY="latzu-cron-classify"
  if gcloud run jobs describe "$JOB_CLASSIFY" --project="$PROJECT_ID" --region="$REGION" >/dev/null 2>&1; then
    echo "→ Updating existing $JOB_CLASSIFY"
    gcloud run jobs update "$JOB_CLASSIFY" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,classify-nodes" \
      --task-timeout=600s --memory=1Gi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  else
    echo "→ Creating $JOB_CLASSIFY"
    gcloud run jobs create "$JOB_CLASSIFY" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,classify-nodes" \
      --task-timeout=600s --memory=1Gi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  fi

  # ── Job 4: latzu-cron-mentor-pulse (proactive nudges per stale goal) ──────
  JOB_PULSE="latzu-cron-mentor-pulse"
  if gcloud run jobs describe "$JOB_PULSE" --project="$PROJECT_ID" --region="$REGION" >/dev/null 2>&1; then
    echo "→ Updating existing $JOB_PULSE"
    gcloud run jobs update "$JOB_PULSE" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,mentor-pulse" \
      --task-timeout=900s --memory=1Gi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  else
    echo "→ Creating $JOB_PULSE"
    gcloud run jobs create "$JOB_PULSE" \
      --project="$PROJECT_ID" --region="$REGION" \
      --image="$IMAGE" \
      --command="python" \
      --args="-m,apps.cron.main,mentor-pulse" \
      --task-timeout=900s --memory=1Gi --cpu=1 --max-retries=1 \
      --set-env-vars="$ENVS_FLAG"
  fi

  # ── Service account that Cloud Scheduler uses to invoke the jobs ──────────
  SA_EMAIL="latzu-scheduler@${PROJECT_ID}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "$SA_EMAIL" --project="$PROJECT_ID" >/dev/null 2>&1; then
    echo "→ Creating service account latzu-scheduler"
    gcloud iam service-accounts create latzu-scheduler \
      --project="$PROJECT_ID" \
      --display-name="Latzu Cloud Scheduler invoker"
  fi
  # Grant invoker on each job
  for JOB in "$JOB_TICK" "$JOB_NIGHT" "$JOB_CLASSIFY" "$JOB_PULSE"; do
    gcloud run jobs add-iam-policy-binding "$JOB" \
      --project="$PROJECT_ID" --region="$REGION" \
      --member="serviceAccount:$SA_EMAIL" \
      --role="roles/run.invoker" >/dev/null
  done

  # Cloud Scheduler API URL pattern for invoking a Cloud Run Job
  JOB_URL_TEMPLATE="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs"

  # ── Schedule 1: tick every minute ─────────────────────────────────────────
  SCHED_TICK="latzu-tick"
  TICK_URL="${JOB_URL_TEMPLATE}/${JOB_TICK}:run"
  if gcloud scheduler jobs describe "$SCHED_TICK" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
    echo "→ Updating scheduler $SCHED_TICK"
    gcloud scheduler jobs update http "$SCHED_TICK" \
      --project="$PROJECT_ID" --location="$REGION" \
      --schedule="* * * * *" --time-zone="UTC" \
      --uri="$TICK_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  else
    echo "→ Creating scheduler $SCHED_TICK"
    gcloud scheduler jobs create http "$SCHED_TICK" \
      --project="$PROJECT_ID" --location="$REGION" \
      --description="Latzu — drain due notifications via Cloud Run Job" \
      --schedule="* * * * *" --time-zone="UTC" \
      --uri="$TICK_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  fi

  # ── Schedule 2: nightly reflection at 03:00 UTC ───────────────────────────
  SCHED_NIGHT="latzu-nightly-reflection"
  NIGHT_URL="${JOB_URL_TEMPLATE}/${JOB_NIGHT}:run"
  if gcloud scheduler jobs describe "$SCHED_NIGHT" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
    echo "→ Updating scheduler $SCHED_NIGHT"
    gcloud scheduler jobs update http "$SCHED_NIGHT" \
      --project="$PROJECT_ID" --location="$REGION" \
      --schedule="0 3 * * *" --time-zone="UTC" \
      --uri="$NIGHT_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  else
    echo "→ Creating scheduler $SCHED_NIGHT"
    gcloud scheduler jobs create http "$SCHED_NIGHT" \
      --project="$PROJECT_ID" --location="$REGION" \
      --description="Latzu — nightly deep reflection per active user" \
      --schedule="0 3 * * *" --time-zone="UTC" \
      --uri="$NIGHT_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  fi

  # ── Schedule 3: classify-nodes every 30 min ───────────────────────────────
  # Bounded to ≤80 nodes per tick (see classify_nodes(limit=80) in dispatcher).
  SCHED_CLASSIFY="latzu-classify-nodes"
  CLASSIFY_URL="${JOB_URL_TEMPLATE}/${JOB_CLASSIFY}:run"
  if gcloud scheduler jobs describe "$SCHED_CLASSIFY" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
    echo "→ Updating scheduler $SCHED_CLASSIFY"
    gcloud scheduler jobs update http "$SCHED_CLASSIFY" \
      --project="$PROJECT_ID" --location="$REGION" \
      --schedule="*/30 * * * *" --time-zone="UTC" \
      --uri="$CLASSIFY_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  else
    echo "→ Creating scheduler $SCHED_CLASSIFY"
    gcloud scheduler jobs create http "$SCHED_CLASSIFY" \
      --project="$PROJECT_ID" --location="$REGION" \
      --description="Latzu — auto-classify KnowledgeNodes (chips on /brain)" \
      --schedule="*/30 * * * *" --time-zone="UTC" \
      --uri="$CLASSIFY_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  fi

  # ── Schedule 4: mentor-pulse every 6h ─────────────────────────────────────
  # Generates a contextual nudge per goal that's gone stale ≥48h with no
  # pending response from the user. One signal per stale goal per pulse.
  SCHED_PULSE="latzu-mentor-pulse"
  PULSE_URL="${JOB_URL_TEMPLATE}/${JOB_PULSE}:run"
  if gcloud scheduler jobs describe "$SCHED_PULSE" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
    echo "→ Updating scheduler $SCHED_PULSE"
    gcloud scheduler jobs update http "$SCHED_PULSE" \
      --project="$PROJECT_ID" --location="$REGION" \
      --schedule="0 */6 * * *" --time-zone="UTC" \
      --uri="$PULSE_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  else
    echo "→ Creating scheduler $SCHED_PULSE"
    gcloud scheduler jobs create http "$SCHED_PULSE" \
      --project="$PROJECT_ID" --location="$REGION" \
      --description="Latzu — proactive mentor nudges per stale goal" \
      --schedule="0 */6 * * *" --time-zone="UTC" \
      --uri="$PULSE_URL" --http-method=POST \
      --oauth-service-account-email="$SA_EMAIL"
  fi

  echo
  echo "✓ Cloud Run Jobs + Scheduler ready."
  echo "  • API container can scale to zero — the cron jobs run independently."
  echo
  echo "  Force a one-off tick:"
  echo "    gcloud run jobs execute $JOB_TICK     --project=$PROJECT_ID --region=$REGION --wait"
  echo "    gcloud run jobs execute $JOB_CLASSIFY --project=$PROJECT_ID --region=$REGION --wait"
  echo "    gcloud run jobs execute $JOB_PULSE    --project=$PROJECT_ID --region=$REGION --wait"
  exit 0
fi

# ============================================================================
#  MODE = http — schedule HTTP POSTs to /api/cron/* (legacy)
# ============================================================================
if [[ "$MODE" == "http" ]]; then
  API_BASE_URL="${API_BASE_URL:?required for http mode}"
  CRON_SECRET="${CRON_SECRET:?required for http mode}"

  TICK_URL="${API_BASE_URL%/}/api/cron/tick"
  REFL_URL="${API_BASE_URL%/}/api/cron/nightly-reflection"

  for ENTRY in "latzu-tick:* * * * *:30s:$TICK_URL" "latzu-nightly-reflection:0 3 * * *:540s:$REFL_URL"; do
    NAME="${ENTRY%%:*}"; REST="${ENTRY#*:}"
    SCHED="${REST%%:*}"; REST="${REST#*:}"
    DEADLINE="${REST%%:*}"; URL="${REST#*:}"

    if gcloud scheduler jobs describe "$NAME" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1; then
      echo "→ Updating $NAME"
      gcloud scheduler jobs update http "$NAME" \
        --project="$PROJECT_ID" --location="$REGION" \
        --schedule="$SCHED" --time-zone="UTC" \
        --uri="$URL" --http-method=POST \
        --update-headers="X-Cron-Secret=${CRON_SECRET}" \
        --attempt-deadline="$DEADLINE"
    else
      echo "→ Creating $NAME"
      gcloud scheduler jobs create http "$NAME" \
        --project="$PROJECT_ID" --location="$REGION" \
        --description="Latzu — $NAME (HTTP)" \
        --schedule="$SCHED" --time-zone="UTC" \
        --uri="$URL" --http-method=POST \
        --headers="X-Cron-Secret=${CRON_SECRET}" \
        --attempt-deadline="$DEADLINE"
    fi
  done

  echo
  echo "✓ HTTP-mode scheduler ready. API container must stay up."
  exit 0
fi

echo "Unknown MODE=$MODE. Use 'job' or 'http'." >&2
exit 1
