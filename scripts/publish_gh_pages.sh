#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
cd "${PROJECT_DIR}"

echo "=== [1/3] 지표 계산 (compute-metrics) ==="
.venv/bin/python -m src.collector.cli compute-metrics

echo "=== [2/3] GitHub Pages 정적 JSON 생성 (docs/data/) ==="
.venv/bin/python -m src.collector.cli export-web-data

echo "=== [3/3] gh-pages 브랜치 배포 (orphan 단일 커밋) ==="
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

cp -r docs/. "${TMP_DIR}/"
cd "${TMP_DIR}"
git init -b gh-pages >/dev/null
git config user.name "Stock Bot"
git config user.email "stock-bot@users.noreply.github.com"
git add -A
git commit -m "Publish static dashboard data ($(date '+%Y-%m-%d %H:%M'))" >/dev/null

REMOTE_URL="$(git -C "${PROJECT_DIR}" remote get-url origin)"
git remote add origin "${REMOTE_URL}"
git push -f origin gh-pages

echo "=== GitHub Pages 배포 완료! ==="
