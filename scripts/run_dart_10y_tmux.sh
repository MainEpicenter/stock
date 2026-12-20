#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
SESSION_NAME="dart_backfill"

cd "${PROJECT_DIR}"
mkdir -p logs

if ! command -v tmux >/dev/null 2>&1; then
  echo "[ERROR] tmux가 설치되어 있지 않습니다."
  exit 1
fi

if tmux has-session -t "${SESSION_NAME}" 2>/dev/null; then
  echo "이미 실행 중인 tmux 세션('${SESSION_NAME}')이 있습니다."
  echo "접속하려면: tmux attach -t ${SESSION_NAME}"
  exit 0
fi

LOG_FILE="${PROJECT_DIR}/logs/dart_10y_$(date +%Y%m%d_%H%M%S).log"

CMD="cd ${PROJECT_DIR} && \
.venv/bin/python -m src.collector.cli sync-dart-corps 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli fetch-dart-raw --start-year 2016 --end-year 2025 --quarter-year 2026 --disc-days 365 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli parse-dart-raw 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli status 2>&1 | tee -a ${LOG_FILE}; \
echo '=== DART 10년 수집/파싱 종료 (창을 닫으려면 exit 입력) ==='; exec bash"

tmux new-session -d -s "${SESSION_NAME}" "${CMD}"

echo "=== DART tmux 세션 시작 완료 ==="
echo "- 세션 이름: ${SESSION_NAME}"
echo "- 로그 파일: ${LOG_FILE}"
echo "- 실시간 화면 보기: tmux attach -t ${SESSION_NAME}"
