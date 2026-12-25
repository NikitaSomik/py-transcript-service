#!/usr/bin/env bash
# Drives Transcript as Meet and a member would: two users of the monolith and a workspace,
# a recording handed over as Meet does, the transcript read by a member, and refused to the
# other user and to a wrong service token. Prints each step; exits 1 at the first unexpected
# status.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
MONOLITH=${MONOLITH:-http://localhost}
TRANSCRIPT=${TRANSCRIPT:-http://localhost:${TRANSCRIPT_HOST_PORT:-8082}}
RECORDINGS_TOKEN=$(docker compose exec -T api printenv RECORDINGS_TOKEN)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

expect() {
  local want=$1 step=$2
  shift 2
  local got
  got=$(curl -s -o "$WORK/body" -w '%{http_code}' -H 'Content-Type: application/json' "$@")
  echo "$step: $got"
  if [ "$got" != "$want" ]; then
    echo "expected $want, got: $(head -c 500 "$WORK/body")" >&2
    exit 1
  fi
}
id_of_body() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["data"]["id"])' "$WORK/body"; }

# The monolith lets an address register ten users an hour, so each run logs in the same two
# users and registers them only when they do not exist yet.
for who in member stranger; do
  credentials="{\"name\":\"Smoke $who\",\"email\":\"smoke-$who@example.com\",\"password\":\"correct-horse-battery-staple\"}"
  status=$(curl -s -o /dev/null -w '%{http_code}' -c "$WORK/$who" -H 'Content-Type: application/json' -d "$credentials" "$MONOLITH/api/v1/auth/login")
  if [ "$status" != 204 ]; then
    expect 201 "register $who in the monolith" -d "$credentials" "$MONOLITH/api/v1/auth/register"
    expect 204 "log in $who" -c "$WORK/$who" -d "$credentials" "$MONOLITH/api/v1/auth/login"
  else
    echo "log in $who: 204"
  fi
done
expect 201 "create a workspace" -H "Origin: $MONOLITH" -b "$WORK/member" -d '{"name":"Ærøskøbing"}' "$MONOLITH/api/v1/workspaces"
workspace=$(id_of_body)

meeting=$(python3 -c 'import uuid; print(uuid.uuid4())')
recording="{\"meeting_id\":\"$meeting\",\"workspace_id\":\"$workspace\",\"tracks\":[],\"lost_user_ids\":[1]}"
expect 401 "hand over with a wrong token" -H 'Authorization: Bearer not-the-token' -d "$recording" "$TRANSCRIPT/internal/v1/recordings"
expect 202 "hand over the recording as Meet" -H "Authorization: Bearer $RECORDINGS_TOKEN" -d "$recording" "$TRANSCRIPT/internal/v1/recordings"
expect 200 "the member reads the transcript" -b "$WORK/member" "$TRANSCRIPT/api/v1/meetings/$meeting/transcript"
expect 404 "the stranger reads the transcript" -b "$WORK/stranger" "$TRANSCRIPT/api/v1/meetings/$meeting/transcript"
echo "workspace $workspace, meeting $meeting"
