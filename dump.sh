#!/usr/bin/env bash
# Dump everything the recommendation logic sees and says, for review.
# Run on marshall-home from ~/fantasy-assist:  bash dump.sh [START] [DAYS]
# Read-only: GETs only, no /refresh, no /token. Output: ~/fa-dump-<ts>.tgz
set -u
START=${1:-$(date +%F)}; DAYS=${2:-21}
API=http://localhost:8420/api/inseason
OUT=~/fa-dump-$(date +%Y%m%d-%H%M); mkdir -p "$OUT"/api
Q="start=$START&days=$DAYS"

# 1. app version + config the models run on
git -C ~/fantasy-assist log -5 --oneline > "$OUT/git.txt"
git -C ~/fantasy-assist status --short >> "$OUT/git.txt"
docker inspect -f '{{.Created}} {{.Image}}' fantasy-assist >> "$OUT/git.txt"
cp -r ~/fantasy-assist/config "$OUT/config"

# 2. every recommendation endpoint, exactly what the UI renders
for ep in settings leagues standings league build plan moves free-agents streams \
          matchup recap schedule lists alerts audit fallout goalie-grid returning \
          takes trade-options partner-trades live; do
  curl -sS -m 300 "$API/$ep?$Q" -o "$OUT/api/$ep.json" -w "$ep %{http_code} %{time_total}s\n"
done | tee "$OUT/api/_status.txt"

# 3. raw inputs (league/roster/FA pulls; NOT the db, NOT tokens)
find ~/fantasy-assist/data -maxdepth 3 -type f \( -name '*.json' -o -name '*.txt' \
  -o -name '*.yaml' \) ! -iname '*token*' ! -iname '*oauth*' ! -iname '*secret*' \
  -exec cp --parents {} "$OUT/" \;
ls -laR ~/fantasy-assist/data > "$OUT/data_listing.txt"

# 4. db freshness: tables, row counts, latest dates
docker exec -w /app fantasy-assist python -c "
import sqlite3; from src.paths import DB_PATH
c=sqlite3.connect(f'file:{DB_PATH}?mode=ro',uri=True)
for (t,) in c.execute(\"select name from sqlite_master where type='table'\"):
    cols=[r[1] for r in c.execute(f'pragma table_info({t})')]
    dc=[x for x in cols if 'date' in x.lower()]
    print(t, c.execute(f'select count(*) from {t}').fetchone()[0],
          *(f'{x}: {c.execute(f\"select min({x}),max({x}) from {t}\").fetchone()}' for x in dc[:2]))
" > "$OUT/db_summary.txt" 2>&1

# 5. roster-build night-by-night replay
cp ~/fantasy-assist/diag_build.py ~/fantasy-assist/data/diag_build.py
docker exec -w /app fantasy-assist python data/diag_build.py "$START" "$DAYS" \
  > "$OUT/diag_build.txt" 2>&1

# 6. tests (not in the image: mount them read-only) + logs
docker run --rm --entrypoint python -v ~/fantasy-assist/tests:/app/tests:ro \
  -v ~/fantasy-assist/data:/app/data:ro -v ~/fantasy-assist/config:/app/config:ro \
  fantasy-assist:latest -m pytest -q --no-header -p no:cacheprovider tests \
  > "$OUT/pytest.txt" 2>&1 || true
docker logs --tail 500 fantasy-assist > "$OUT/container.log" 2>&1

tar czf "$OUT.tgz" -C "$(dirname "$OUT")" "$(basename "$OUT")"
du -h "$OUT.tgz"; tail -3 "$OUT/diag_build.txt"
