from __future__ import annotations

import csv
from datetime import date, timedelta
import io
import sys
import time

import FinanceDataReader as fdr
import httpx
import pandas as pd

from src.db.connection import db_session

# Free FRED public CSV endpoints (no API key required)
FRED_SERIES: dict[str, str] = {
    "US_FED_RATE": "DFF",                 # US Federal Funds Effective Rate (Daily)
    "US_10Y": "DGS10",                    # US 10-Year Treasury Yield (Daily)
    "US_2Y": "DGS2",                      # US 2-Year Treasury Yield (Daily)
    "US_10Y_2Y": "T10Y2Y",                # US 10Y-2Y Treasury Spread (Daily)
    "HY_SPREAD": "BAMLH0A0HYM2",          # ICE BofA US High Yield OAS (Daily)
    "KR_BASE_RATE": "IRSTCI01KRM156N",    # Korea Immediate/Policy Rate (Monthly)
    "KR_10Y": "IRLTLT01KRM156N",          # Korea 10-Year Govt Bond Yield (Monthly)
    "US_M2": "M2SL",                      # US M2 Money Supply (Monthly)
}

# Yahoo Finance tickers via FinanceDataReader
MARKET_SERIES: dict[str, str] = {
    "VIX": "^VIX",
    "USD_KRW": "KRW=X",
    "DXY": "DX-Y.NYB",
    "SOX": "^SOX",
    "COPPER": "HG=F",
    "GOLD": "GC=F",
    "WTI": "CL=F",
}


def _upsert_series(series_id: str, points: list[tuple[str, float]]) -> int:
    if not points:
        return 0
    with db_session() as conn:
        conn.executemany(
            """
            INSERT INTO macro_series (series_id, obs_date, value)
            VALUES (?, ?, ?)
            ON CONFLICT(series_id, obs_date) DO UPDATE SET value = excluded.value
            """,
            [(series_id, d, v) for d, v in points],
        )
    return len(points)


def _fetch_fred_csv(fred_code: str, start_str: str) -> list[tuple[str, float]]:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fred_code}&cosd={start_str}"
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()

    points: list[tuple[str, float]] = []
    reader = csv.reader(io.StringIO(resp.text))
    next(reader, None)  # skip header
    for row in reader:
        if len(row) < 2:
            continue
        obs_date = row[0].strip()
        val_str = row[1].strip()
        if not obs_date or val_str in ("", ".", "NA"):
            continue
        try:
            points.append((obs_date, round(float(val_str), 4)))
        except ValueError:
            continue
    return points


def _fetch_market_series(ticker: str, start_str: str) -> list[tuple[str, float]]:
    df = fdr.DataReader(ticker, start_str)
    if df is None or df.empty:
        return []
    col = "Close" if "Close" in df.columns else df.columns[0]
    points: list[tuple[str, float]] = []
    for idx, row in df.iterrows():
        val = row.get(col)
        if pd.isna(val):
            continue
        d_str = pd.Timestamp(idx).strftime("%Y-%m-%d")
        points.append((d_str, round(float(val), 4)))
    return points


def _fetch_cnn_fear_greed() -> list[tuple[str, float]]:
    """Best-effort fetch of CNN Fear & Greed historical index (0..100)."""
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
        "Referer": "https://edition.cnn.com/markets/fear-and-greed",
    }
    try:
        with httpx.Client(timeout=20.0, headers=headers) as client:
            resp = client.get(url)
            resp.raise_for_status()
            data = resp.json()

        points: list[tuple[str, float]] = []
        hist = data.get("fear_and_greed_historical", {}).get("data", [])
        for item in hist:
            ts_ms = item.get("x")
            score = item.get("y")
            if ts_ms is None or score is None:
                continue
            d_str = pd.to_datetime(ts_ms, unit="ms").strftime("%Y-%m-%d")
            points.append((d_str, round(float(score), 2)))

        cur = data.get("fear_and_greed", {})
        if cur.get("score") is not None and cur.get("timestamp"):
            d_str = str(cur["timestamp"])[:10]
            points.append((d_str, round(float(cur["score"]), 2)))

        # Deduplicate by date keeping latest
        dedup = dict(points)
        return sorted(dedup.items())
    except Exception as exc:
        print(f"[WARN] CNN Fear & Greed 조회 실패 (무시하고 계속): {exc}", file=sys.stderr, flush=True)
        return []


def sync_macro_indicators(years: int = 10) -> dict[str, int]:
    """Collect 10y US/KR interest rates, VIX, USD/KRW, DXY, SOX, Copper/Gold, HY Spread, and CNN Fear & Greed."""
    start_str = (date.today() - timedelta(days=years * 365)).strftime("%Y-%m-%d")
    counts: dict[str, int] = {}

    for sid, fred_code in FRED_SERIES.items():
        try:
            pts = _fetch_fred_csv(fred_code, start_str)
            counts[sid] = _upsert_series(sid, pts)
        except Exception as exc:
            print(f"[WARN] FRED {sid} ({fred_code}) 실패: {exc}", file=sys.stderr, flush=True)
            counts[sid] = 0
        time.sleep(0.15)

    market_cache: dict[str, dict[str, float]] = {}
    for sid, ticker in MARKET_SERIES.items():
        try:
            pts = _fetch_market_series(ticker, start_str)
            counts[sid] = _upsert_series(sid, pts)
            market_cache[sid] = dict(pts)
        except Exception as exc:
            print(f"[WARN] Market {sid} ({ticker}) 실패: {exc}", file=sys.stderr, flush=True)
            counts[sid] = 0
        time.sleep(0.15)

    # Derived series: Copper / Gold ratio (x 1000 for readable scale)
    copper = market_cache.get("COPPER", {})
    gold = market_cache.get("GOLD", {})
    cg_pts: list[tuple[str, float]] = []
    for d in sorted(set(copper) & set(gold)):
        if gold[d] > 0:
            cg_pts.append((d, round((copper[d] / gold[d]) * 1000.0, 3)))
    if cg_pts:
        counts["COPPER_GOLD"] = _upsert_series("COPPER_GOLD", cg_pts)

    # CNN Fear & Greed
    fg_pts = _fetch_cnn_fear_greed()
    if fg_pts:
        counts["CNN_FEAR_GREED"] = _upsert_series("CNN_FEAR_GREED", fg_pts)

    print(f"매크로·금리·심리 지표 동기화 완료: {counts}", flush=True)
    return counts
