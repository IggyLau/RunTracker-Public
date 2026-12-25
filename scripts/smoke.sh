#!/usr/bin/env bash
# Smoke test a running copy of the app: a container, or your own server after an update.
#
#   read -rs -p 'RunTracker password: ' SMOKE_PASSWORD; printf '\n'
#   SMOKE_PASSWORD="$SMOKE_PASSWORD" scripts/smoke.sh http://127.0.0.1:8000
#   unset SMOKE_PASSWORD
#
# The password comes from the environment, never the command line (it would show up
# in `ps` and shell history). Runs every check, then exits non-zero if any failed.
set -euo pipefail
BASE="${1:?usage: SMOKE_PASSWORD=... $0 BASE_URL}"
BASE="${BASE%/}"
: "${SMOKE_PASSWORD:?set SMOKE_PASSWORD}"
CFG=$(mktemp); chmod 600 "$CFG"; trap 'rm -f "$CFG"' EXIT
printf 'user = "smoke:%s"\n' "$SMOKE_PASSWORD" > "$CFG"   # private file, deleted on exit
AUTH=(--config "$CFG")
fail=0

check() {  # name, expected, actual
  if [[ "$2" == "$3" ]]; then printf '  ok    %s\n' "$1"; else printf '  FAIL  %s (expected %s, got %s)\n' "$1" "$2" "$3"; fail=1; fi
}
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

echo "Smoke test: $BASE"
check "healthz answers" 200 "$(code "$BASE/healthz")"
check "dashboard needs a password" 401 "$(code "$BASE/running/")"
check "wrong password refused" 401 "$(code -u smoke:wrong-password "$BASE/running/")"

for p in /running/ /running/calendar /running/week /running/progress /health/ /lab/ /running/api/weeks /lab/data.json; do
  check "page $p" 200 "$(code "${AUTH[@]}" "$BASE$p")"
done

headers=$(curl -s -D - -o /dev/null "${AUTH[@]}" "$BASE/lab/" | tr 'A-Z' 'a-z')
for h in content-security-policy x-frame-options x-content-type-options referrer-policy; do
  check "header $h" yes "$(grep -q "^$h:" <<<"$headers" && echo yes || echo no)"
done

keys=$(curl -s "${AUTH[@]}" "$BASE/lab/data.json" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(",".join(k for k in ("runs","minutes","days","meta") if k in d))')
check "lab data has runs, minutes, days, meta" "runs,minutes,days,meta" "$keys"

check "cross-site POST refused" 403 "$(code -X POST -H 'Sec-Fetch-Site: cross-site' "${AUTH[@]}" "$BASE/lab/warm")"
warm=$(curl -s -X POST -H 'Sec-Fetch-Site: same-origin' "${AUTH[@]}" "$BASE/lab/warm")
check "model warm-up endpoint answers" yes "$(grep -q '"enabled"' <<<"$warm" && echo yes || echo no)"
echo "  info  warm-up: $warm"
ask=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Sec-Fetch-Site: same-origin' -H 'Content-Type: application/json' \
  --data '{"question":"x"}' "${AUTH[@]}" "$BASE/lab/ask")
check "ask endpoint validates input" 400 "$ask"

exit $fail
