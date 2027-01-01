#!/usr/bin/env bash
set -euo pipefail

# Google Drive SQLite Online Backup Script (/mnt/gdrive/backup/stock)
# Usage:
#   ./scripts/backup_gdrive.sh --daily    # stock.db -> stock_latest.db.gz
#   ./scripts/backup_gdrive.sh --weekly   # stock.db (+ 4-week rotation) + raw_dart.db + raw_sec.db
#
# Restore example:
#   gunzip -c /mnt/gdrive/backup/stock/stock_latest.db.gz > ~/work/stock/data/stock.db
#   cp /mnt/gdrive/backup/stock/raw_dart.db ~/work/stock/data/
#   cp /mnt/gdrive/backup/stock/raw_sec.db  ~/work/stock/data/

MODE="${1:---daily}"
PROJECT_DIR="${HOME}/work/stock"
GDRIVE_MOUNT="/mnt/gdrive"
BACKUP_DIR="${GDRIVE_MOUNT}/backup/stock"
TMP_DIR="$(mktemp -d /tmp/stock_backup_XXXXXX)"
trap 'rm -rf "${TMP_DIR}"' EXIT

cd "${PROJECT_DIR}"

if ! mountpoint -q "${GDRIVE_MOUNT}"; then
  echo "[WARN] ${GDRIVE_MOUNT} 마운트가 비활성 상태여서 백업을 건너뜁니다."
  exit 0
fi

mkdir -p "${BACKUP_DIR}"

# Guard: never overwrite a healthy cloud backup with an empty/incomplete stock.db
PRICE_CNT="$(.venv/bin/python -c "from src.db.connection import db_session
with db_session() as c:
    print(c.execute('SELECT COUNT(*) FROM daily_prices').fetchone()[0])")"

if [ "${PRICE_CNT}" -lt 1000000 ]; then
  echo "[WARN] daily_prices(${PRICE_CNT}건)가 100만 건 미만이라 stock.db 백업을 중단합니다."
  exit 0
fi

sqlite_online_backup() {
  local src="$1"
  local dst="$2"
  .venv/bin/python - "$src" "$dst" << 'PY'
import sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=60.0)
dst = sqlite3.connect(dst_path)
try:
    with dst:
        src.backup(dst, pages=200, sleep=0.05)
finally:
    dst.close()
    src.close()
PY
}

echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] Google Drive 백업 시작 (${MODE}) ==="

# 1. stock.db online backup + gzip
sqlite_online_backup "${PROJECT_DIR}/data/stock.db" "${TMP_DIR}/stock.db"
gzip -c "${TMP_DIR}/stock.db" > "${TMP_DIR}/stock_latest.db.gz"
cp -f "${TMP_DIR}/stock_latest.db.gz" "${BACKUP_DIR}/stock_latest.db.gz"
echo "- stock_latest.db.gz 업로드 완료 ($(du -h "${TMP_DIR}/stock_latest.db.gz" | cut -f1))"

if [ "${MODE}" = "--weekly" ]; then
  TODAY_TAG="$(date +%Y%m%d)"
  cp -f "${TMP_DIR}/stock_latest.db.gz" "${BACKUP_DIR}/stock_${TODAY_TAG}.db.gz"
  # Keep latest 4 weekly snapshots
  ls -1t "${BACKUP_DIR}"/stock_20*.db.gz 2>/dev/null | tail -n +5 | xargs -r rm -f
  echo "- 주간 스냅샷 stock_${TODAY_TAG}.db.gz 보관 완료 (최근 4주 유지)"

  # 2. Raw archive DBs (already zlib-compressed internally, copy without extra gzip)
  for raw_db in raw_dart.db raw_sec.db; do
    if [ -f "${PROJECT_DIR}/data/${raw_db}" ]; then
      sqlite_online_backup "${PROJECT_DIR}/data/${raw_db}" "${TMP_DIR}/${raw_db}"
      cp -f "${TMP_DIR}/${raw_db}" "${BACKUP_DIR}/${raw_db}"
      echo "- ${raw_db} 업로드 완료 ($(du -h "${TMP_DIR}/${raw_db}" | cut -f1))"
    fi
  done
fi

echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] Google Drive 백업 종료 ==="
