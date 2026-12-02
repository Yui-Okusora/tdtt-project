#!/usr/bin/env bash
set -euo pipefail
BASE="${1:-http://127.0.0.1:5500}"
echo "Checking ${BASE} ..."
curl --fail --silent --show-error "${BASE}/healthz"
echo
curl --fail --silent --show-error "${BASE}/readyz"
echo
LOGIN_CODE="$(curl -sS -o /dev/null -w '%{http_code}' "${BASE}/api/auth/login?password=never")"
if [[ "${LOGIN_CODE}" != "400" && "${LOGIN_CODE}" != "405" ]]; then
  echo "SECURITY CHECK FAILED: GET login returned HTTP ${LOGIN_CODE}"
  exit 1
fi
echo "PASS: GET login rejected with HTTP ${LOGIN_CODE}"
HTTP_CODE="$(curl -sS -o /dev/null -w '%{http_code}' -X GET "${BASE}/api/v1/preview")"
if [[ "${HTTP_CODE}" != "405" ]]; then echo "Unexpected GET preview result: ${HTTP_CODE}"; exit 1; fi
echo "PASS: GET preview rejected with HTTP ${HTTP_CODE}"
