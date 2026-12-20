from pathlib import Path
from src.db.connection import db_session

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stocks (
    stock_id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_code TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL DEFAULT 'KR',
    currency TEXT NOT NULL DEFAULT 'KRW',
    corp_code TEXT,
    cik TEXT,
    name TEXT NOT NULL,
    market TEXT NOT NULL,
    sector TEXT,
    industry TEXT,
    market_cap INTEGER,
    shares_outstanding INTEGER,
    is_financial INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stocks_corp_code ON stocks(corp_code);
CREATE INDEX IF NOT EXISTS idx_stocks_market ON stocks(market);

CREATE TABLE IF NOT EXISTS daily_prices (
    stock_id INTEGER NOT NULL,
    trade_date INTEGER NOT NULL,
    open INTEGER,
    high INTEGER,
    low INTEGER,
    close INTEGER NOT NULL,
    volume INTEGER,
    PRIMARY KEY (stock_id, trade_date),
    FOREIGN KEY (stock_id) REFERENCES stocks(stock_id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS financials (
    stock_code TEXT NOT NULL,
    bsns_year INTEGER NOT NULL,
    reprt_code TEXT NOT NULL,
    fs_div TEXT NOT NULL,
    revenue INTEGER,
    operating_profit INTEGER,
    net_income INTEGER,
    total_assets INTEGER,
    total_liabilities INTEGER,
    total_equity INTEGER,
    current_assets INTEGER,
    current_liabilities INTEGER,
    capital_stock INTEGER,
    retained_earnings INTEGER,
    operating_cash_flow INTEGER,
    roe REAL,
    roa REAL,
    operating_margin REAL,
    debt_ratio REAL,
    current_ratio REAL,
    capital_impaired INTEGER NOT NULL DEFAULT 0,
    revenue_yoy REAL,
    op_yoy REAL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (stock_code, bsns_year, reprt_code, fs_div),
    FOREIGN KEY (stock_code) REFERENCES stocks(stock_code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_financials_year ON financials(bsns_year, reprt_code);

CREATE TABLE IF NOT EXISTS disclosures (
    rcept_no TEXT PRIMARY KEY,
    corp_code TEXT NOT NULL,
    stock_code TEXT,
    corp_name TEXT,
    report_nm TEXT NOT NULL,
    rcept_dt TEXT NOT NULL,
    flr_nm TEXT,
    tag TEXT NOT NULL DEFAULT 'normal',
    tag_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_disclosures_stock_date ON disclosures(stock_code, rcept_dt);
CREATE INDEX IF NOT EXISTS idx_disclosures_tag_date ON disclosures(tag, rcept_dt);

CREATE TABLE IF NOT EXISTS daily_metrics (
    stock_code TEXT PRIMARY KEY,
    as_of_date INTEGER NOT NULL,
    close INTEGER,
    market_cap INTEGER,
    ret_1d REAL,
    ret_1w REAL,
    ret_1m REAL,
    ret_3m REAL,
    ret_1y REAL,
    mdd_52w REAL,
    mdd_3y REAL,
    ma20 REAL,
    ma60 REAL,
    ma120 REAL,
    ma240 REAL,
    disp_20 REAL,
    disp_60 REAL,
    disp_120 REAL,
    rsi_14 REAL,
    vol_ratio_20d REAL,
    latest_bsns_year INTEGER,
    latest_roe REAL,
    latest_roa REAL,
    latest_op_margin REAL,
    latest_debt_ratio REAL,
    latest_current_ratio REAL,
    latest_rev_yoy REAL,
    latest_op_yoy REAL,
    capital_impaired INTEGER NOT NULL DEFAULT 0,
    retained_earnings_ratio REAL,
    roe_3y_avg REAL,
    roe_5y_avg REAL,
    rev_cagr_3y REAL,
    op_cagr_3y REAL,
    rev_cagr_5y REAL,
    op_margin_chg_3y REAL,
    consec_profit_years INTEGER NOT NULL DEFAULT 0,
    consec_rev_growth_years INTEGER NOT NULL DEFAULT 0,
    per REAL,
    pbr REAL,
    psr REAL,
    peg REAL,
    pbr_10y_pct REAL,
    per_10y_pct REAL,
    rs_rating REAL,
    bb_pct_b REAL,
    sector_per_discount REAL,
    risk_disclosure_30d INTEGER NOT NULL DEFAULT 0,
    risk_disclosure_90d INTEGER NOT NULL DEFAULT 0,
    positive_disclosure_30d INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (stock_code) REFERENCES stocks(stock_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sync_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    records_affected INTEGER DEFAULT 0,
    message TEXT
);

CREATE TABLE IF NOT EXISTS price_backfill_state (
    stock_id INTEGER PRIMARY KEY,
    target_start_date INTEGER NOT NULL,
    min_trade_date INTEGER,
    max_trade_date INTEGER,
    rows_count INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT NOT NULL,
    FOREIGN KEY (stock_id) REFERENCES stocks(stock_id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS macro_series (
    series_id TEXT NOT NULL,
    obs_date TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (series_id, obs_date)
) WITHOUT ROWID;
"""


STOCKS_MIGRATION_COLUMNS = [
    ("country", "TEXT NOT NULL DEFAULT 'KR'"),
    ("currency", "TEXT NOT NULL DEFAULT 'KRW'"),
    ("cik", "TEXT"),
]

FINANCIALS_MIGRATION_COLUMNS = [
    ("current_assets", "INTEGER"),
    ("current_liabilities", "INTEGER"),
    ("capital_stock", "INTEGER"),
    ("retained_earnings", "INTEGER"),
    ("operating_cash_flow", "INTEGER"),
    ("roa", "REAL"),
    ("current_ratio", "REAL"),
    ("capital_impaired", "INTEGER NOT NULL DEFAULT 0"),
]


DAILY_METRICS_MIGRATION_COLUMNS = [
    ("ret_1y", "REAL"),
    ("mdd_3y", "REAL"),
    ("ma240", "REAL"),
    ("disp_120", "REAL"),
    ("rsi_14", "REAL"),
    ("latest_bsns_year", "INTEGER"),
    ("latest_roa", "REAL"),
    ("latest_current_ratio", "REAL"),
    ("capital_impaired", "INTEGER NOT NULL DEFAULT 0"),
    ("retained_earnings_ratio", "REAL"),
    ("roe_3y_avg", "REAL"),
    ("roe_5y_avg", "REAL"),
    ("rev_cagr_3y", "REAL"),
    ("op_cagr_3y", "REAL"),
    ("rev_cagr_5y", "REAL"),
    ("op_margin_chg_3y", "REAL"),
    ("consec_profit_years", "INTEGER NOT NULL DEFAULT 0"),
    ("consec_rev_growth_years", "INTEGER NOT NULL DEFAULT 0"),
    ("psr", "REAL"),
    ("peg", "REAL"),
    ("pbr_10y_pct", "REAL"),
    ("per_10y_pct", "REAL"),
    ("rs_rating", "REAL"),
    ("bb_pct_b", "REAL"),
    ("sector_per_discount", "REAL"),
    ("risk_disclosure_90d", "INTEGER NOT NULL DEFAULT 0"),
    ("positive_disclosure_30d", "INTEGER NOT NULL DEFAULT 0"),
]


def _migrate_columns(conn, table: str, cols: list[tuple[str, str]]) -> None:
    existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name, col_def in cols:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def init_db(db_path: Path | None = None) -> None:
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_columns(conn, "stocks", STOCKS_MIGRATION_COLUMNS)
        _migrate_columns(conn, "financials", FINANCIALS_MIGRATION_COLUMNS)
        _migrate_columns(conn, "daily_metrics", DAILY_METRICS_MIGRATION_COLUMNS)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stocks_cik ON stocks(cik)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stocks_country ON stocks(country)")
