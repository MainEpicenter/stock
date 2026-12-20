#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
cd "${PROJECT_DIR}"
mkdir -p logs

LOG_FILE="${PROJECT_DIR}/logs/daily_sync_$(date +%Y%m%d).log"

{
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 일일 증분 수집 시작 ==="
  .venv/bin/python -m src.collector.cli sync-stocks
  .venv/bin/python -m src.collector.cli sync-prices
  .venv/bin/python -m src.collector.cli sync-us-prices
  .venv/bin/python -m src.collector.cli sync-disclosures --days 3
  .venv/bin/python -m src.collector.cli sync-macro --years 10
  .venv/bin/python -m src.collector.cli compute-metrics
  .venv/bin/python -m src.collector.cli status
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] 일일 증분 수집 종료 ==="
} >> "${LOG_FILE}" 2>&1
