#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
LOCK_FILE="/tmp/stock_sync.lock"
cd "${PROJECT_DIR}"
mkdir -p logs

LOG_FILE="${PROJECT_DIR}/logs/cron_weekly_$(date +%Y%m%d).log"
CUR_YEAR="$(date +%Y)"
DAY_OF_MONTH="$(date +%d)"

exec 200>"${LOCK_FILE}"
if ! flock -n 200; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] 이미 다른 수집 작업이 실행 중이어서 스킵합니다." >> "${LOG_FILE}"
  exit 0
fi

{
  PREV_YEAR="$((CUR_YEAR - 1))"
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 주간 재무제표 갱신 시작 (${PREV_YEAR}~${CUR_YEAR}) ==="
  .venv/bin/python -m src.collector.cli sync-dart-corps
  .venv/bin/python -m src.collector.cli fetch-dart-raw --start-year "${PREV_YEAR}" --end-year "${CUR_YEAR}" --quarter-year "${CUR_YEAR}" --disc-days 7 --no-resume
  .venv/bin/python -m src.collector.cli parse-dart-raw

  # 매월 첫째 주(1~7일)에는 미국 SEC 재무제표 갱신 + SQLite VACUUM 수행
  if [ "$((10#${DAY_OF_MONTH}))" -le 7 ]; then
    echo "=== 월간 SEC 재무제표 갱신 & VACUUM 수행 ==="
    .venv/bin/python -m src.collector.cli fetch-sec-raw --no-resume
    .venv/bin/python -m src.collector.cli parse-sec-raw
    .venv/bin/python -m src.collector.cli vacuum
  fi

  ./scripts/publish_gh_pages.sh
  ./scripts/backup_gdrive.sh --weekly || true
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 주간 재무제표 갱신 종료 ==="
} >> "${LOG_FILE}" 2>&1
