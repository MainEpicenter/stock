from __future__ import annotations

from datetime import date, timedelta
import sys
import time

import FinanceDataReader as fdr
import httpx
import pandas as pd

from src.db.connection import db_session

# All free, zero-API-key daily series via FinanceDataReader
MARKET_SERIES: dict[str, list[str]] = {
    "KOSPI": ["^KS11", "KS11"],          # KOSPI Index
    "KOSDAQ": ["^KQ11", "KQ11"],         # KOSDAQ Index
    "SP500": ["^GSPC"],                  # S&P 500 Index
    "NASDAQ": ["^IXIC"],                 # NASDAQ Composite Index
    "DOW": ["^DJI"],                     # Dow Jones Industrial Average
    "US_10Y": ["^TNX", "US10YT=RR"],     # US 10-Year Treasury Yield (%, 10y full history)
    "US_2Y": ["US2YT=RR", "^FVX"],       # US 2-Year Treasury Yield (%)
    "US_FED_RATE": ["^IRX"],             # US 13-Week T-Bill (tracks Fed Funds Rate)
    "KR_10Y": ["KR10YT=RR"],             # Korea 10-Year Govt Bond Yield (%)
    "KR_BASE_RATE": ["KR3YT=RR"],        # Korea 3-Year Govt Bond Yield (%)
    "VIX": ["^VIX"],                     # CBOE Volatility Index
    "USD_KRW": ["KRW=X", "USD/KRW"],     # USD/KRW FX
    "DXY": ["DX-Y.NYB"],                 # US Dollar Index
    "SOX": ["^SOX"],                     # Philadelphia Semiconductor Index
    "COPPER": ["HG=F"],                  # Copper Futures
    "GOLD": ["GC=F"],                    # Gold Futures
    "WTI": ["CL=F"],                     # WTI Crude Oil
    "HYG": ["HYG"],                      # High Yield Corporate Bond ETF (credit proxy)
    "IEF": ["IEF"],                      # 7-10Y Treasury Bond ETF (credit proxy)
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


def _fetch_market_series(tickers: list[str], start_str: str) -> list[tuple[str, float]]:
    for ticker in tickers:
        try:
            df = fdr.DataReader(ticker, start_str)
            if df is None or df.empty:
                continue
            col = "Close" if "Close" in df.columns else df.columns[0]
            points: list[tuple[str, float]] = []
            for idx, row in df.iterrows():
                val = row.get(col)
                if pd.isna(val):
                    continue
                d_str = pd.Timestamp(idx).strftime("%Y-%m-%d")
                points.append((d_str, round(float(val), 4)))
            if points:
                return points
        except Exception as exc:
            print(f"[WARN] {ticker} 조회 실패: {exc}", file=sys.stderr, flush=True)
    return []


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

        return sorted(dict(points).items())
    except Exception as exc:
        print(f"[WARN] CNN Fear & Greed 조회 실패 (무시하고 계속): {exc}", file=sys.stderr, flush=True)
        return []


def sync_macro_indicators(years: int = 10) -> dict[str, int]:
    """Collect 10y US/KR interest rates, VIX, USD/KRW, DXY, SOX, Copper/Gold, Credit Ratio, and CNN Fear & Greed."""
    start_str = (date.today() - timedelta(days=years * 365)).strftime("%Y-%m-%d")
    counts: dict[str, int] = {}
    cache: dict[str, dict[str, float]] = {}

    for sid, tickers in MARKET_SERIES.items():
        pts = _fetch_market_series(tickers, start_str)
        counts[sid] = _upsert_series(sid, pts)
        cache[sid] = dict(pts)
        time.sleep(0.1)

    # Derived: US 10Y - 2Y Treasury Spread
    us10 = cache.get("US_10Y", {})
    us2 = cache.get("US_2Y", {})
    sp102 = [(d, round(us10[d] - us2[d], 3)) for d in sorted(set(us10) & set(us2))]
    if sp102:
        counts["US_10Y_2Y"] = _upsert_series("US_10Y_2Y", sp102)

    # Derived: KR 10Y - US 10Y Yield Spread
    kr10 = cache.get("KR_10Y", {})
    kr_us = [(d, round(kr10[d] - us10[d], 3)) for d in sorted(set(kr10) & set(us10))]
    if kr_us:
        counts["KR_US_SPREAD"] = _upsert_series("KR_US_SPREAD", kr_us)

    # Derived: Copper / Gold ratio (x 1000)
    copper = cache.get("COPPER", {})
    gold = cache.get("GOLD", {})
    cg_pts = [
        (d, round((copper[d] / gold[d]) * 1000.0, 3))
        for d in sorted(set(copper) & set(gold))
        if gold[d] > 0
    ]
    if cg_pts:
        counts["COPPER_GOLD"] = _upsert_series("COPPER_GOLD", cg_pts)

    # Derived: Credit Stress Proxy (IEF / HYG ratio — rises during credit stress)
    hyg = cache.get("HYG", {})
    ief = cache.get("IEF", {})
    cr_pts = [
        (d, round((ief[d] / hyg[d]) * 100.0, 2))
        for d in sorted(set(hyg) & set(ief))
        if hyg[d] > 0
    ]
    if cr_pts:
        counts["HY_SPREAD"] = _upsert_series("HY_SPREAD", cr_pts)

    # CNN Fear & Greed
    fg_pts = _fetch_cnn_fear_greed()
    if fg_pts:
        counts["CNN_FEAR_GREED"] = _upsert_series("CNN_FEAR_GREED", fg_pts)

    print(f"매크로·금리·심리 지표 동기화 완료: {counts}", flush=True)
    return counts
