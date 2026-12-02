#!/usr/bin/env bash
# End-to-end HTTP smoke test against a running planetarium service.
set -euo pipefail
BASE=${BASE:-http://127.0.0.1:8099}
jget() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(\"d$1\"))"; }

# Correction: move the zone onto locked M3 AND supply a safe replacement
# candidate that becomes usable only after M3's validation is released.
python3 - <<'PY'
import json
patch = json.load(open('samples/patch_zone_conflict.json'))
patch['update_machines'] = [{
    "machine_id": "M3", "locked": False, "locked_candidate_id": None,
    "candidates": [
        {"candidate_id": "M3-lock", "a": 1, "b": 0, "c": 0, "d": 1, "e": 2, "f": 0},
        {"candidate_id": "M3-safe", "a": 1, "b": 0, "c": 0, "d": 1, "e": 2, "f": 3},
    ]}]
json.dump(patch, open('/tmp/patch_full.json', 'w'))
PY

echo "== calibrate =="
RESP=$(curl -s -w '\n%{http_code}' -X POST "$BASE/calibrate" \
  -H 'Content-Type: application/json' --data @samples/sample_problem.json)
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | sed '$d')
echo "http=$CODE feasible=$(echo "$BODY" | jget "['feasible']")"
SID=$(echo "$BODY" | jget "['session_id']")

echo "== validate M2 and M3 =="
for M in M2 M3; do
  curl -s -X POST "$BASE/sessions/$SID/validations" -H 'Content-Type: application/json' \
    -d "{\"machine_id\":\"$M\"}" | jget "['candidate_id']"
done

echo "== correction blocked: only M3 must be released =="
RESP=$(curl -s -w '\n%{http_code}' -X POST "$BASE/sessions/$SID/corrections" \
  -H 'Content-Type: application/json' --data @/tmp/patch_full.json)
echo "http=$(echo "$RESP" | tail -1)"
echo "$RESP" | sed '$d' | jget "['error']['required_releases']"

echo "== stale If-Match rejected without mutation =="
curl -s -w '\nhttp=%{http_code}\n' -X POST "$BASE/sessions/$SID/corrections" \
  -H 'Content-Type: application/json' -H 'If-Match: 99' \
  --data @/tmp/patch_full.json

echo "== release M3, resubmit identical correction =="
curl -s -X DELETE "$BASE/sessions/$SID/validations/M3" | jget "['remaining_validations']"
RESP=$(curl -s -w '\n%{http_code}' -X POST "$BASE/sessions/$SID/corrections" \
  -H 'Content-Type: application/json' -H 'If-Match: 1' \
  --data @/tmp/patch_full.json)
echo "http=$(echo "$RESP" | tail -1)"
echo "$RESP" | sed '$d' | jget "['validated_machines_preserved']"

echo "== confirm, publish, read layout =="
curl -s -X POST "$BASE/sessions/$SID/confirm" | jget "['published']"
curl -s "$BASE/sessions/$SID/layout" | jget "['published']"

echo "== second concurrent-safe correction with correct If-Match =="
RESP=$(curl -s -w '\n%{http_code}' -X POST "$BASE/sessions/$SID/corrections" \
  -H 'Content-Type: application/json' -H 'If-Match: 2' \
  -d '{"update_zones":[{"zone_id":"Z1","polygon":[[10,10],[11,10],[11,11],[10,11]]}]}')
echo "http=$(echo "$RESP" | tail -1)"
echo "$RESP" | sed '$d' | jget "['version']"

echo "== history versions =="
curl -s "$BASE/sessions/$SID/history" | jget "['history']"
