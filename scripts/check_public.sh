#!/usr/bin/env bash
set -euo pipefail
domain=${1:?Usage: bash scripts/check_public.sh DOMAIN}
base="https://$domain"
curl --fail --silent --show-error "$base/_stcore/health"
echo
for path in /api/v1/jobs /api/v1/scenarios /docs /openapi.json; do
    code=$(curl --silent --show-error -o /dev/null -w '%{http_code}' "$base$path")
    [[ "$code" == 404 ]] || { echo "FAIL: $path returned $code"; exit 1; }
    echo "PASS: $path is not exposed ($code)"
done
code=$(curl --silent --show-error -o /dev/null -w '%{http_code}' -X POST "$base/api/v1/jobs")
[[ "$code" == 404 ]] || { echo "FAIL: POST jobs returned $code"; exit 1; }
location=$(curl --silent --show-error -o /dev/null -w '%{redirect_url}' "http://$domain/")
[[ "$location" == "$base/" ]] || { echo "FAIL: HTTP redirect: $location"; exit 1; }
echo "PASS: TLS, HTTP redirect, and public API denial. Verify UI and WebSocket in browser."
