#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${HOME}/work/stock"
cd "${PROJECT_DIR}"

echo "=== [1/4] 필수 시스템 패키지 확인 (python3-venv, tmux, libxml2/libxslt) ==="
if command -v apt-get >/dev/null 2>&1; then
  MISSING=()
  command -v tmux >/dev/null 2>&1 || MISSING+=(tmux)
  dpkg -s python3-venv >/dev/null 2>&1 || MISSING+=(python3-venv)
  if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "설치 필요 패키지: ${MISSING[*]}"
    sudo apt-get update && sudo apt-get install -y "${MISSING[@]}"
  fi
fi

echo "=== [2/4] Python 가상환경(.venv) 및 패키지 설치 ==="
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "=== [3/4] 디렉토리 및 .env 준비 ==="
mkdir -p data logs
SECRET_ENV="${HOME}/.secrets/stock.env"
if [ -f "${SECRET_ENV}" ]; then
  ln -sfn "${SECRET_ENV}" .env
  echo ".env 심볼릭 링크 연결 완료 -> ${SECRET_ENV}"
elif [ ! -f ".env" ]; then
  cp .env.example .env
  echo ".env 파일 생성 완료 (추후 API_K_DART 키 입력 가능)"
fi

echo "=== [4/4] SQLite DB 초기화 ==="
.venv/bin/python -m src.collector.cli init-db

echo "=== 설정 완료! 이제 ./scripts/run_backfill_10y_tmux.sh 로 10년 백필을 실행할 수 있습니다. ==="
