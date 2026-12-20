from __future__ import annotations

from datetime import datetime, timezone
import json
import sys
import time
import zlib
from typing import Any

import httpx

from src.config import REQUEST_DELAY_SEC, SEC_USER_AGENT
from src.db.connection import db_session
from src.db.raw_sec import init_raw_sec_db, raw_sec_session

REVENUE_TAGS = [
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueGoodsNet",
    "InterestAndDividendIncomeOperating",
]
OP_TAGS = ["OperatingIncomeLoss"]
NI_TAGS = ["NetIncomeLoss", "ProfitLoss"]
ASSETS_TAGS = ["Assets"]
LIAB_TAGS = ["Liabilities"]
EQUITY_TAGS = [
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
]
CUR_ASSETS_TAGS = ["AssetsCurrent"]
CUR_LIAB_TAGS = ["LiabilitiesCurrent"]
RETAINED_TAGS = ["RetainedEarningsAccumulatedDeficit"]
OCF_TAGS = [
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
]
SHARES_TAGS = [
    ("dei", "EntityCommonStockSharesOutstanding"),
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch_sec_raw(
    tickers: list[str] | None = None,
    resume: bool = True,
    delay: float | None = None,
) -> dict[str, int]:
    """
    Stage 1 (Raw): Download SEC EDGAR companyfacts JSON (1 call = full 10y+ history per company)
    and store zlib-compressed BLOBs in raw_sec.db.
    """
    init_raw_sec_db()
    sleep_sec = max(0.12, REQUEST_DELAY_SEC if delay is None else delay)

    with db_session() as conn:
        if tickers:
            norm = [t.strip().upper().replace(".", "-") for t in tickers]
            placeholders = ",".join("?" for _ in norm)
            rows = conn.execute(
                f"SELECT stock_code, cik FROM stocks "
                f"WHERE country = 'US' AND cik IS NOT NULL AND stock_code IN ({placeholders}) "
                f"ORDER BY stock_code",
                norm,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT stock_code, cik FROM stocks "
                "WHERE country = 'US' AND is_active = 1 AND cik IS NOT NULL "
                "ORDER BY stock_code"
            ).fetchall()

    existing_ciks: set[str] = set()
    if resume:
        with raw_sec_session() as rconn:
            existing_ciks = {
                r["cik"] for r in rconn.execute("SELECT cik FROM raw_sec_companyfacts").fetchall()
            }

    pending = [(r["stock_code"], r["cik"]) for r in rows if r["cik"] not in existing_ciks]
    skipped = len(rows) - len(pending)
    print(
        f"[RAW SEC] SEC companyfacts 원본 수집 시작 | 전체: {len(rows)}, 스킵: {skipped}, 대상: {len(pending)}",
        flush=True,
    )

    fetched = 0
    failed = 0
    with httpx.Client(timeout=30.0, headers={"User-Agent": SEC_USER_AGENT}) as client:
        for idx, (ticker, cik) in enumerate(pending, start=1):
            url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
            try:
                resp = client.get(url)
                if resp.status_code == 404:
                    failed += 1
                    continue
                resp.raise_for_status()
                compressed = zlib.compress(resp.content, level=6)
                with raw_sec_session() as rconn:
                    rconn.execute(
                        """
                        INSERT INTO raw_sec_companyfacts (cik, ticker, payload_zlib, fetched_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(cik) DO UPDATE SET
                            ticker = excluded.ticker,
                            payload_zlib = excluded.payload_zlib,
                            fetched_at = excluded.fetched_at
                        """,
                        (cik, ticker, compressed, _now_iso()),
                    )
                fetched += 1
                if idx == 1 or idx % 25 == 0 or idx == len(pending):
                    print(f"[RAW SEC {idx}/{len(pending)}] {ticker} (CIK {cik}) 저장 완료", flush=True)
            except Exception as exc:
                failed += 1
                print(f"[WARN] [RAW SEC] {ticker} ({cik}) 실패: {exc}", file=sys.stderr, flush=True)

            time.sleep(sleep_sec)

    summary = {"total": len(rows), "skipped": skipped, "fetched": fetched, "failed": failed}
    print(f"[RAW SEC DONE] {summary}", flush=True)
    return summary


def _extract_annual_tag_series(
    us_gaap: dict[str, Any],
    tags: list[str],
    min_year: int = 2015,
    is_duration: bool = True,
) -> dict[int, int]:
    """Extract {fiscal_year: int_value_usd} from SEC XBRL facts, preferring 10-K/20-F annual entries."""
    by_year: dict[int, tuple[str, int]] = {}  # year -> (filed_date, val)

    for tag in tags:
        node = us_gaap.get(tag)
        if not node:
            continue
        units = node.get("units", {})
        entries = units.get("USD") or next(iter(units.values()), [])
        for item in entries:
            form = item.get("form", "")
            if form not in ("10-K", "10-K/A", "20-F", "20-F/A"):
                continue
            val = item.get("val")
            end_str = item.get("end", "")
            filed = item.get("filed", "")
            if val is None or len(end_str) < 4:
                continue

            if is_duration:
                start_str = item.get("start", "")
                if len(start_str) == 10 and len(end_str) == 10:
                    try:
                        d1 = datetime.strptime(start_str, "%Y-%m-%d").date()
                        d2 = datetime.strptime(end_str, "%Y-%m-%d").date()
                        # Keep full-year (~330..380 days) filings only
                        if not (320 <= (d2 - d1).days <= 390):
                            continue
                    except ValueError:
                        continue

            try:
                year = int(end_str[:4])
            except ValueError:
                continue
            if year < min_year:
                continue

            prev = by_year.get(year)
            if prev is None or filed > prev[0]:
                by_year[year] = (filed, int(round(float(val))))

    return {y: v for y, (_, v) in by_year.items()}


def _extract_latest_shares(facts: dict[str, Any]) -> int | None:
    best_end = ""
    best_val: int | None = None
    for ns, tag in SHARES_TAGS:
        node = facts.get(ns, {}).get(tag)
        if not node:
            continue
        units = node.get("units", {})
        entries = units.get("shares") or next(iter(units.values()), [])
        for item in entries:
            end_str = item.get("end", "")
            val = item.get("val")
            if val and float(val) > 0 and end_str >= best_end:
                best_end = end_str
                best_val = int(round(float(val)))
        if best_val:
            break
    return best_val


def parse_sec_raw(min_year: int = 2016) -> dict[str, int]:
    """
    Stage 2 (Parse): Parse compressed SEC companyfacts from raw_sec.db (0 API calls!)
    into unified stock.db (financials + stocks.shares_outstanding).
    """
    init_raw_sec_db()

    with db_session() as conn:
        cik_to_code = {
            r["cik"]: r["stock_code"]
            for r in conn.execute(
                "SELECT cik, stock_code FROM stocks WHERE country = 'US' AND cik IS NOT NULL"
            ).fetchall()
        }

    with raw_sec_session() as rconn:
        raw_rows = rconn.execute(
            "SELECT cik, ticker, payload_zlib FROM raw_sec_companyfacts"
        ).fetchall()

    now = _now_iso()
    fin_records: list[tuple] = []
    share_updates: list[tuple[int, str, str]] = []

    for row in raw_rows:
        cik = row["cik"]
        stock_code = cik_to_code.get(cik) or row["ticker"]
        payload = json.loads(zlib.decompress(row["payload_zlib"]).decode("utf-8"))
        facts = payload.get("facts", {})
        us_gaap = facts.get("us-gaap", {}) or facts.get("ifrs-full", {})
        if not us_gaap:
            continue

        shares = _extract_latest_shares(facts)
        if shares and shares > 0:
            share_updates.append((shares, now, stock_code))

        rev_map = _extract_annual_tag_series(us_gaap, REVENUE_TAGS, min_year=min_year - 1, is_duration=True)
        op_map = _extract_annual_tag_series(us_gaap, OP_TAGS, min_year=min_year - 1, is_duration=True)
        ni_map = _extract_annual_tag_series(us_gaap, NI_TAGS, min_year=min_year - 1, is_duration=True)
        assets_map = _extract_annual_tag_series(us_gaap, ASSETS_TAGS, min_year=min_year, is_duration=False)
        liab_map = _extract_annual_tag_series(us_gaap, LIAB_TAGS, min_year=min_year, is_duration=False)
        eq_map = _extract_annual_tag_series(us_gaap, EQUITY_TAGS, min_year=min_year, is_duration=False)
        ca_map = _extract_annual_tag_series(us_gaap, CUR_ASSETS_TAGS, min_year=min_year, is_duration=False)
        cl_map = _extract_annual_tag_series(us_gaap, CUR_LIAB_TAGS, min_year=min_year, is_duration=False)
        ret_map = _extract_annual_tag_series(us_gaap, RETAINED_TAGS, min_year=min_year, is_duration=False)
        ocf_map = _extract_annual_tag_series(us_gaap, OCF_TAGS, min_year=min_year, is_duration=True)

        years = sorted(
            y
            for y in (set(rev_map) | set(ni_map) | set(assets_map) | set(eq_map))
            if y >= min_year
        )
        for y in years:
            rev = rev_map.get(y)
            prev_rev = rev_map.get(y - 1)
            op = op_map.get(y)
            prev_op = op_map.get(y - 1)
            ni = ni_map.get(y)
            assets = assets_map.get(y)
            eq = eq_map.get(y)
            liab = liab_map.get(y)
            if liab is None and assets is not None and eq is not None:
                liab = assets - eq
            cur_assets = ca_map.get(y)
            cur_liab = cl_map.get(y)
            ret_earn = ret_map.get(y)
            ocf = ocf_map.get(y)

            roe = round((ni / eq) * 100.0, 2) if (ni is not None and eq and eq > 0) else None
            roa = round((ni / assets) * 100.0, 2) if (ni is not None and assets and assets > 0) else None
            op_margin = round((op / rev) * 100.0, 2) if (op is not None and rev and rev > 0) else None
            debt_ratio = round((liab / eq) * 100.0, 2) if (liab is not None and eq and eq > 0) else None
            current_ratio = (
                round((cur_assets / cur_liab) * 100.0, 2)
                if (cur_assets is not None and cur_liab and cur_liab > 0)
                else None
            )
            rev_yoy = (
                round(((rev - prev_rev) / abs(prev_rev)) * 100.0, 2)
                if (rev is not None and prev_rev and prev_rev != 0)
                else None
            )
            op_yoy = (
                round(((op - prev_op) / abs(prev_op)) * 100.0, 2)
                if (op is not None and prev_op and prev_op != 0)
                else None
            )

            fin_records.append(
                (
                    stock_code,
                    y,
                    "11011",
                    "CFS",
                    rev,
                    op,
                    ni,
                    assets,
                    liab,
                    eq,
                    cur_assets,
                    cur_liab,
                    None,
                    ret_earn,
                    ocf,
                    roe,
                    roa,
                    op_margin,
                    debt_ratio,
                    current_ratio,
                    0,
                    rev_yoy,
                    op_yoy,
                    now,
                )
            )

    with db_session() as conn:
        if share_updates:
            conn.executemany(
                "UPDATE stocks SET shares_outstanding = ?, updated_at = ? WHERE stock_code = ?",
                share_updates,
            )
        if fin_records:
            conn.executemany(
                """
                INSERT INTO financials (
                    stock_code, bsns_year, reprt_code, fs_div,
                    revenue, operating_profit, net_income,
                    total_assets, total_liabilities, total_equity,
                    current_assets, current_liabilities, capital_stock, retained_earnings,
                    operating_cash_flow,
                    roe, roa, operating_margin, debt_ratio, current_ratio, capital_impaired,
                    revenue_yoy, op_yoy, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(stock_code, bsns_year, reprt_code, fs_div) DO UPDATE SET
                    revenue = excluded.revenue,
                    operating_profit = excluded.operating_profit,
                    net_income = excluded.net_income,
                    total_assets = excluded.total_assets,
                    total_liabilities = excluded.total_liabilities,
                    total_equity = excluded.total_equity,
                    current_assets = excluded.current_assets,
                    current_liabilities = excluded.current_liabilities,
                    retained_earnings = excluded.retained_earnings,
                    operating_cash_flow = excluded.operating_cash_flow,
                    roe = excluded.roe,
                    roa = excluded.roa,
                    operating_margin = excluded.operating_margin,
                    debt_ratio = excluded.debt_ratio,
                    current_ratio = excluded.current_ratio,
                    revenue_yoy = excluded.revenue_yoy,
                    op_yoy = excluded.op_yoy,
                    updated_at = excluded.updated_at
                """,
                fin_records,
            )

    return {"companies_parsed": len(raw_rows), "financials_upserted": len(fin_records)}
