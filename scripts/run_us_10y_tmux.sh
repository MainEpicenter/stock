#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
SESSION_NAME="us_backfill"
UNIVERSE="${1:-sp500_ndx100}"
YEARS="${2:-10}"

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

LOG_FILE="${PROJECT_DIR}/logs/us_${UNIVERSE}_${YEARS}y_$(date +%Y%m%d_%H%M%S).log"

CMD="cd ${PROJECT_DIR} && \
.venv/bin/python -m src.collector.cli sync-us-stocks --universe ${UNIVERSE} 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli backfill-us-prices --years ${YEARS} 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli fetch-sec-raw 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli parse-sec-raw 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli compute-metrics 2>&1 | tee -a ${LOG_FILE} && \
.venv/bin/python -m src.collector.cli status 2>&1 | tee -a ${LOG_FILE}; \
echo '=== 미국 주식 10년 수집/파싱/지표계산 종료 (창을 닫으려면 exit 입력) ==='; exec bash"

tmux new-session -d -s "${SESSION_NAME}" "${CMD}"

echo "=== 미국 주식 tmux 세션 시작 완료 ==="
echo "- 세션 이름: ${SESSION_NAME}"
echo "- 대상 범위: ${UNIVERSE} (${YEARS}년)"
echo "- 로그 파일: ${LOG_FILE}"
echo "- 실시간 화면 보기: tmux attach -t ${SESSION_NAME}"
