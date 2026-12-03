#!/usr/bin/env bash
set -euo pipefail
# Local-only diagnostic: send real images to FastAPI Stage-0 without Node login proxy.
# Usage: bash deploy/check_ai_v17.sh /absolute/path/background.jpg /absolute/path/group.jpg 2
if [ "$#" -ne 3 ]; then
  echo 'Usage: bash deploy/check_ai_v17.sh background.jpg group.jpg people_count(1..4)' >&2
  exit 2
fi
BG="$1"; GROUP="$2"; PEOPLE="$3"
[[ -f "$BG" && -f "$GROUP" ]] || { echo 'One or both files do not exist' >&2; exit 2; }
[[ "$PEOPLE" =~ ^[1-4]$ ]] || { echo 'people_count must be 1..4' >&2; exit 2; }
BASE="${AI_HEALTH_URL:-http://127.0.0.1:8001}"
echo '[1/3] AI health + prewarm status'
curl --fail-with-body --silent --show-error "$BASE/api/v1/health" | python3 -m json.tool
echo '[2/3] REAL background content validation'
curl --fail-with-body --silent --show-error -X POST "$BASE/api/v1/validate-upload" \
  -F "image=@${BG}" -F 'kind=background' | python3 -m json.tool
echo '[3/3] REAL group photo content validation'
curl --fail-with-body --silent --show-error -X POST "$BASE/api/v1/validate-upload" \
  -F "image=@${GROUP}" -F 'kind=group' -F "people_count=$PEOPLE" | python3 -m json.tool
