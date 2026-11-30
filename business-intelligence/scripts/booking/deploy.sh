#!/usr/bin/env bash
#
# Deploy the goji-booking service — the website's direct-to-Plato booking backend
# at https://booking.gojiphysio.com. Own Cloud Run service (like goji-links),
# holds the Plato key server-side, writes appointments + funnel events.
#
# Runs as dashboard-sa (BigQuery dataEditor on marts.booking_funnel_events — add
# it to deploy_admin.sh's grant loop first). Secrets from Secret Manager:
#   plato-api-key        (required)  bearer token for Plato
#   gmail-app-password   (optional)  hello@ Google Workspace app password for the
#                                    admin notification email; skipped if absent
#   turnstile-secret                 Cloudflare Turnstile secret (bot check)
#   stripe-live-key                  Stripe live restricted key for the shop
#                                    checkout (/api/shop/*)
#   stripe-webhook-secret            signing secret of the live Stripe webhook
#                                    to /api/stripe/webhook (we_1UhMQH...)
#   wa-agent-internal-token          shared secret with goji-wa-agent: guards
#                                    /internal/book and signs the booking-confirmed
#                                    callback. mounted only when WA_AGENT_URL is
#                                    set; create it before setting that.
# Env: WA_AGENT_URL (optional) — goji-wa-agent's base URL; empty = no callback.
#
# PRIMARY PATH: pushes to `main` that touch scripts/booking/** auto-deploy via
# .github/workflows/deploy-booking.yml (tests gate it; WIF auth, no key). This
# script is the manual fallback (or first-time standup) — run from Cloud Shell:
#   bash business-intelligence/scripts/booking/deploy.sh
# Keep the two in sync: the workflow mirrors the gcloud args below.
#
# Re-runnable. --max-instances=1 keeps the per-clinician in-process lock
# authoritative (do NOT raise it without moving the lock to a shared store).

set -euo pipefail

PROJECT="${PROJECT:-goji-bi}"
REGION="${REGION:-asia-southeast1}"
SERVICE="${SERVICE:-goji-booking}"
DOMAIN="${DOMAIN:-booking.gojiphysio.com}"
CORS_ORIGIN="${CORS_ORIGIN:-https://www.gojiphysio.com}"
WA_AGENT_URL="${WA_AGENT_URL:-}"
# Confirmation email (confirmations.py): off | test | live, the creation cutoff
# (YYYY-MM-DDTHH:MM, clinic time) and the test inbox. Keep in step with the
# repo variables deploy-booking.yml reads, or the next CI deploy undoes these.
CONFIRMATIONS_MODE="${CONFIRMATIONS_MODE:-off}"
CONFIRMATIONS_SINCE="${CONFIRMATIONS_SINCE:-}"
CONFIRMATIONS_TEST_TO="${CONFIRMATIONS_TEST_TO:-}"
# Shop: "1" = paid orders are logged, not invoiced into Plato (shop.py). Set 0
# to write invoices. Keep in step with the SHOP_PLATO_DRY_RUN repo variable.
SHOP_PLATO_DRY_RUN="${SHOP_PLATO_DRY_RUN:-1}"
SA="dashboard-sa@${PROJECT}.iam.gserviceaccount.com"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

gcloud config set project "${PROJECT}" >/dev/null

# Both secrets are mounted unconditionally — plato-api-key (Plato) and
# gmail-app-password (confirmation/admin emails). Both exist in Secret Manager;
# the runtime SA (dashboard-sa) has secretAccessor. Do NOT gate the gmail mount on
# `gcloud secrets describe`: under CI the deploy SA can't read Secret Manager, so
# that check dropped the mount and disabled emails. Keep this matching the CI
# workflow (.github/workflows/deploy-booking.yml).
SECRETS="PLATO_API_KEY=plato-api-key:latest,GMAIL_APP_PASSWORD=gmail-app-password:latest,TURNSTILE_SECRET=turnstile-secret:latest"
SECRETS+=",STRIPE_API_KEY=stripe-live-key:latest,STRIPE_WEBHOOK_SECRET=stripe-webhook-secret:latest"
# The assistant's shared token, only once it's live (WA_AGENT_URL set): a
# missing secret fails the deploy. Matches the CI workflow.
if [[ -n "${WA_AGENT_URL}" ]]; then SECRETS+=",INTERNAL_TOKEN=wa-agent-internal-token:latest"; fi

echo "==> Deploying ${SERVICE}"
gcloud run deploy "${SERVICE}" \
  --project="${PROJECT}" --region="${REGION}" --source="${HERE}" \
  --service-account="${SA}" \
  --set-env-vars=GCP_PROJECT=${PROJECT},PLATO_DB=gojihealth,CORS_ORIGIN=${CORS_ORIGIN},SHOP_PLATO_DOCTOR=SHP,SHOP_PLATO_DRY_RUN=${SHOP_PLATO_DRY_RUN},WA_AGENT_URL=${WA_AGENT_URL},CONFIRMATIONS_MODE=${CONFIRMATIONS_MODE},CONFIRMATIONS_SINCE=${CONFIRMATIONS_SINCE},CONFIRMATIONS_TEST_TO=${CONFIRMATIONS_TEST_TO} \
  --set-secrets="${SECRETS}" \
  --max-instances=1 --min-instances=0 \
  --allow-unauthenticated \
  --quiet

echo "==> Mapping ${DOMAIN} -> ${SERVICE}"
gcloud components install beta --quiet || true
if gcloud beta run domain-mappings describe --domain="${DOMAIN}" \
     --platform=managed --region="${REGION}" --project="${PROJECT}" --quiet >/dev/null 2>&1; then
  echo "    domain mapping already exists"
else
  gcloud beta run domain-mappings create --service="${SERVICE}" \
    --domain="${DOMAIN}" --platform=managed --region="${REGION}" --project="${PROJECT}" --quiet
  echo "    >> Add DNS on gojiphysio.com:  booking  CNAME  ghs.googlehosted.com."
fi

echo "Done — booking API at https://${DOMAIN}/api/availability (+ /api/book, /api/track)"
