#!/usr/bin/env bash
# Brings Transcript up beside the monolith in a Claude Code cloud session. Docker is
# installed there but not started, Docker Hub limits the session's address, GitHub's
# container registry serves its layers from a host the session cannot reach, and a build
# reaches the network only through the session's proxy, whose certificate the images do not
# trust. So images come through mirror.gcr.io, uv's image is made from the uv on this host
# (the version the Dockerfile names), and Transcript's image is built from its own
# Dockerfile with the proxy and its certificate added in front. Needs the monolith's stack
# running, from ../php-workspace-service. Idempotent: run it again at any time.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if [ "${CLAUDE_CODE_REMOTE:-}" != true ]; then
  echo "Only for a Claude Code cloud session: it rewrites .env.local and Docker's settings. Locally, start it as SKILL.md says." >&2
  exit 1
fi
MONOLITH=../php-workspace-service
CA_DIR=/root/.ccr
PROXY=${HTTPS_PROXY:-${https_proxy:-}}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

mkdir -p /etc/docker
[ -f /etc/docker/daemon.json ] || echo '{"registry-mirrors":["https://mirror.gcr.io"]}' > /etc/docker/daemon.json
if ! docker info >/dev/null 2>&1; then
  (dockerd > /var/log/dockerd.log 2>&1 &)
  for _ in $(seq 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
fi

if [ ! -f "$MONOLITH/config/jwt/public.pem" ] || ! docker network inspect workspace-network >/dev/null 2>&1; then
  echo "Start the monolith first: $MONOLITH/.claude/skills/run-workspace/cloud-up.sh" >&2
  exit 1
fi

uv_image=$(sed -n 's#^COPY --from=\(ghcr.io/astral-sh/uv:[^ ]*\) .*#\1#p' Dockerfile)
if ! docker image inspect "$uv_image" >/dev/null 2>&1; then
  if [ "uv:${uv_image##*:}" != "$(uv --version | awk '{print "uv:" $2}')" ]; then
    echo "The Dockerfile wants $uv_image; this host has $(uv --version)." >&2
    exit 1
  fi
  mkdir "$WORK/uv"
  cp "$(command -v uv)" "$WORK/uv/uv"
  printf 'FROM scratch\nCOPY uv /uv\n' > "$WORK/uv/Dockerfile"
  docker build -q -t "$uv_image" "$WORK/uv" >/dev/null
fi

sed "2a COPY --from=ccr ca-bundle.crt /etc/ssl/certs/ccr-ca-bundle.crt\nENV SSL_CERT_FILE=/etc/ssl/certs/ccr-ca-bundle.crt UV_NATIVE_TLS=1 HTTPS_PROXY=$PROXY" \
  Dockerfile > "$WORK/Dockerfile"
docker build -q --network host --build-context ccr="$CA_DIR" -f "$WORK/Dockerfile" -t py-transcript-service-api . >/dev/null
docker tag py-transcript-service-api py-transcript-service-worker
docker tag py-transcript-service-api py-transcript-service-migrate

if ! grep -q '^RECORDINGS_TOKEN=' .env.local 2>/dev/null; then
  echo "RECORDINGS_TOKEN=$(openssl rand -hex 32)" > .env.local
fi
recordings_token=$(grep '^RECORDINGS_TOKEN=' .env.local)
{
  echo "$recordings_token"
  echo "ACCESS_TOKEN_PUBLIC_KEY=\"$(cat "$MONOLITH/config/jwt/public.pem")\""
  echo "TRANSCRIPT_SERVICE_TOKEN=$(grep '^TRANSCRIPT_SERVICE_TOKEN=' "$MONOLITH/.env.local" | cut -d= -f2-)"
  echo "MONOLITH_URL=http://nginx:8080"
  echo "RABBITMQ_URL=amqp://guest:guest@rabbitmq:5672/%2F"
  echo "S3_ACCESS_KEY_ID=transcript"
  echo "S3_SECRET_ACCESS_KEY=transcript-secret"
} > "$WORK/env"
cp "$WORK/env" .env.local
export WHISPER_MODEL=${WHISPER_MODEL:-tiny}
export WHISPER_MODEL_REVISION=${WHISPER_MODEL_REVISION:-d90ca5fe260221311c53c58e660288d3deb8d356}
docker compose -f compose.yaml -f compose.monolith.yaml up -d --wait --no-build --force-recreate api worker
docker compose up -d --wait rustfs
