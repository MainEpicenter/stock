#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
DEPLOY_KEY="${HOME}/.secrets/stock_deploy_key"
COUNTRY_ARG="${1:-}"
cd "${PROJECT_DIR}"

echo "=== [1/3] 지표 계산 (compute-metrics) ==="
.venv/bin/python -m src.collector.cli compute-metrics

METRICS_CNT="$(.venv/bin/python -c "from src.db.connection import db_session
with db_session() as c:
    print(c.execute('SELECT COUNT(*) FROM daily_metrics').fetchone()[0])")"
if [ "${METRICS_CNT}" -lt 2000 ]; then
  echo "[ABORT] daily_metrics 종목 수(${METRICS_CNT})가 2,000 미만이어서 gh-pages 덮어쓰기를 중단합니다."
  exit 1
fi

echo "=== [2/3] GitHub Pages 정적 JSON 생성 (docs/data/, country=${COUNTRY_ARG:-ALL}) ==="
if [ -n "${COUNTRY_ARG}" ]; then
  .venv/bin/python -m src.collector.cli export-web-data --country "${COUNTRY_ARG}"
else
  .venv/bin/python -m src.collector.cli export-web-data
fi

echo "=== [3/3] gh-pages 브랜치 배포 (orphan 단일 커밋) ==="
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

cp -r docs/. "${TMP_DIR}/"
cd "${TMP_DIR}"
git init -b gh-pages >/dev/null
git config user.name "Stock Bot"
git config user.email "stock-bot@users.noreply.github.com"
git add -A
git commit -m "Auto-publish dashboard data ($(date '+%Y-%m-%d %H:%M KST'))" >/dev/null

REMOTE_URL="$(git -C "${PROJECT_DIR}" remote get-url origin)"
git remote add origin "${REMOTE_URL}"

if [ -f "${DEPLOY_KEY}" ]; then
  GIT_SSH_COMMAND="ssh -i ${DEPLOY_KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
    git push -f origin gh-pages
else
  git push -f origin gh-pages
fi

echo "=== GitHub Pages 배포 완료! ==="
