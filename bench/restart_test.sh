#!/usr/bin/env bash
# Exactly-once coverage / crash-recovery test for the detector sidecar.
# 1. Full run populates `anomalies`.
# 2. Simulate a crash that lost recent writes: delete the tail (ts > cutoff).
# 3. Restart the detector: it resumes from its last (ts, stock) and refills.
# 4. Verify final coverage == features, no duplicate PK, no gap.
#
# Usage: NET=stockstream_ss bash bench/restart_test.sh
set -uo pipefail
NET="${NET:-stockstream_ss}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PSQL="docker run --rm --network $NET ss_bench psql -h risingwave -p 4566 -U root -d dev -tA"
SVC="docker run --rm --network $NET -v $REPO:/repo -w /repo -e PYTHONPATH=/repo -e REPO=/repo -e RW_HOST=risingwave ss_bench timeout 45 python detector/service.py"

cnt() { $PSQL -c "SELECT count(*) FROM anomalies WHERE stock<>'PROBE';" | tr -d '[:space:]'; }
wait_for() {  # wait until non-PROBE count equals $1
  for _ in $(seq 1 20); do [ "$(cnt)" = "$1" ] && return 0; sleep 1; done
}

echo "== reset =="
$PSQL -c "DELETE FROM anomalies;" >/dev/null; wait_for 0; echo "anomalies non-PROBE = $(cnt)"

echo "== full run =="
{ $SVC 2>&1 || true; } | tail -1; wait_for 11700
FULL=$(cnt); echo "full rows (non-PROBE): $FULL"

echo "== simulate crash: drop tail after 2024-03-07 =="
$PSQL -c "DELETE FROM anomalies WHERE ts > '2024-03-07 00:00:00+00';" >/dev/null
sleep 3; REMAIN=$(cnt); echo "deleted tail rows: $((FULL - REMAIN)) ; remaining: $REMAIN"

echo "== restart detector (resume from last (ts,stock)) =="
{ $SVC 2>&1 || true; } | tail -2; wait_for 11700

echo "== verify (rows | distinct_keys | feature_rows | gap) =="
$PSQL -F' | ' -c "
SELECT (SELECT count(*) FROM anomalies WHERE stock<>'PROBE') AS rows,
       (SELECT count(*) FROM (SELECT DISTINCT stock,ts FROM anomalies WHERE stock<>'PROBE') d) AS distinct_keys,
       (SELECT count(*) FROM features WHERE stock<>'PROBE') AS feature_rows,
       (SELECT count(*) FROM features f WHERE f.stock<>'PROBE' AND NOT EXISTS
           (SELECT 1 FROM anomalies a WHERE a.stock=f.stock AND a.ts=f.ts)) AS gap;"
