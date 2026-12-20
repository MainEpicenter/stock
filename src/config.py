from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DB_PATH = Path(os.getenv("DB_PATH", "data/stock.db"))
if not DB_PATH.is_absolute():
    DB_PATH = BASE_DIR / DB_PATH

RAW_DART_DB_PATH = Path(os.getenv("RAW_DART_DB_PATH", "data/raw_dart.db"))
if not RAW_DART_DB_PATH.is_absolute():
    RAW_DART_DB_PATH = BASE_DIR / RAW_DART_DB_PATH

RAW_SEC_DB_PATH = Path(os.getenv("RAW_SEC_DB_PATH", "data/raw_sec.db"))
if not RAW_SEC_DB_PATH.is_absolute():
    RAW_SEC_DB_PATH = BASE_DIR / RAW_SEC_DB_PATH

SEC_USER_AGENT = os.getenv(
    "SEC_USER_AGENT",
    "PersonalStockAnalyzer/1.0 admin@mainepicenter.dev",
).strip()

API_K_DART = os.getenv("API_K_DART", "").strip()
PRICE_BACKFILL_DAYS = int(os.getenv("PRICE_BACKFILL_DAYS", "3650"))
REQUEST_DELAY_SEC = float(os.getenv("REQUEST_DELAY_SEC", "0.15"))

DART_BASE_URL = "https://opendart.fss.or.kr/api"
