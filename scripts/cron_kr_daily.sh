#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
LOCK_FILE="/tmp/stock_sync.lock"
cd "${PROJECT_DIR}"
mkdir -p logs

LOG_FILE="${PROJECT_DIR}/logs/cron_kr_$(date +%Y%m%d).log"

exec 200>"${LOCK_FILE}"
if ! flock -n 200; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] 이미 다른 수집 작업이 실행 중이어서 스킵합니다." >> "${LOG_FILE}"
  exit 0
fi

{
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 한국 장 마감 자동 업데이트 시작 ==="
  .venv/bin/python -m src.collector.cli sync-stocks
  .venv/bin/python -m src.collector.cli sync-prices
  .venv/bin/python -m src.collector.cli sync-disclosures --days 3
  .venv/bin/python -m src.collector.cli sync-macro --years 10
  ./scripts/publish_gh_pages.sh KR
  ./scripts/backup_gdrive.sh --daily || true
  find "${PROJECT_DIR}/logs" -name "*.log" -mtime +30 -delete 2>/dev/null || true
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 한국 장 마감 자동 업데이트 종료 ==="
} >> "${LOG_FILE}" 2>&1
