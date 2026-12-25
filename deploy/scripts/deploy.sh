#!/usr/bin/env bash
set -euo pipefail

# Controlled deployment script with pre-flight secret check, readiness probe gate,
# and automatic rollback to the previous running image tag if readiness fails.

COMPOSE_FILE="${COMPOSE_FILE:-compose.prod.yaml}"
SERVICE="${SERVICE:-app}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-45}"
ROLLBACK_TAG="${ROLLBACK_TAG:-blue-quire:rollback-prev}"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

if [[ "${POSTGRES_PASSWORD:-}" == "change-me-before-production" || -z "${POSTGRES_PASSWORD:-}" ]]; then
  echo "ERROR: POSTGRES_PASSWORD must be customized in .env before production deployment." >&2
  exit 1
fi

PREV_IMAGE_ID="$(docker compose -f "$COMPOSE_FILE" images -q "$SERVICE" | head -n 1 || true)"
if [[ -n "$PREV_IMAGE_ID" ]]; then
  docker tag "$PREV_IMAGE_ID" "$ROLLBACK_TAG"
  echo "Tagged current image $PREV_IMAGE_ID as rollback target $ROLLBACK_TAG"
fi

echo "Building candidate image..."
docker compose -f "$COMPOSE_FILE" build --pull "$SERVICE" worker

echo "Validating compose configuration..."
docker compose -f "$COMPOSE_FILE" config -q

echo "Rolling out updated containers..."
docker compose -f "$COMPOSE_FILE" up -d --no-deps --remove-orphans "$SERVICE" worker

deadline=$(( $(date +%s) + HEALTH_TIMEOUT_SECONDS ))
ready=false
while (( $(date +%s) < deadline )); do
  if docker compose -f "$COMPOSE_FILE" exec -T "$SERVICE" python -c \
      'from urllib.request import urlopen; import json; r=urlopen("http://127.0.0.1:8080/api/health/ready", timeout=3); assert r.status==200 and json.load(r).get("ready") is True'; then
    ready=true
    break
  fi
  sleep 2
done

if [[ "$ready" != true ]]; then
  echo "ERROR: Candidate failed readiness gate within ${HEALTH_TIMEOUT_SECONDS}s." >&2
  if [[ -n "$PREV_IMAGE_ID" ]]; then
    echo "Rolling back $SERVICE and worker to previous image $PREV_IMAGE_ID..." >&2
    docker tag "$ROLLBACK_TAG" "$PREV_IMAGE_ID" || true
    docker compose -f "$COMPOSE_FILE" up -d --no-deps --no-build "$SERVICE" worker || true
  fi
  exit 1
fi

echo "Deployment verified healthy against /api/health/ready."
