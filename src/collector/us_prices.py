from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import sys
import time

from bs4 import BeautifulSoup
import FinanceDataReader as fdr
import httpx
import pandas as pd

from src.config import PRICE_BACKFILL_DAYS, REQUEST_DELAY_SEC, SEC_USER_AGENT
from src.db.connection import db_session

US_FINANCIAL_KEYWORDS = (
    "Financials",
    "Bank",
    "Insurance",
    "Capital Markets",
    "REIT",
    "Real Estate Investment",
    "Asset Management",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fmt_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h{m:02d}m{s:02d}s"
    return f"{m}m{s:02d}s"


def _date_to_int(d: date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def _is_us_financial(sector: str | None, industry: str | None) -> int:
    text = f"{sector or ''} {industry or ''}"
    return 1 if any(kw.lower() in text.lower() for kw in US_FINANCIAL_KEYWORDS) else 0


def _to_cents(val) -> int | None:
    if pd.isna(val):
        return None
    try:
        return int(round(float(val) * 100.0))
    except (TypeError, ValueError):
        return None


def _to_int(val) -> int | None:
    if pd.isna(val):
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _fetch_sec_cik_map() -> dict[str, str]:
    """Download official SEC ticker -> 10-digit CIK mapping."""
    url = "https://www.sec.gov/files/company_tickers.json"
    with httpx.Client(timeout=30.0, headers={"User-Agent": SEC_USER_AGENT}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.json()

    mapping: dict[str, str] = {}
    for entry in data.values():
        ticker = str(entry.get("ticker", "")).strip().upper()
        cik = str(entry.get("cik_str", "")).strip().zfill(10)
        if ticker and cik:
            mapping[ticker] = cik
            # Also map BRK-B <-> BRK.B variants
            if "-" in ticker:
                mapping[ticker.replace("-", ".")] = cik
            if "." in ticker:
                mapping[ticker.replace(".", "-")] = cik
    return mapping


def _fetch_nasdaq100_list() -> list[tuple[str, str, str | None, str | None]]:
    """Best-effort fetch of NASDAQ-100 constituents from Wikipedia."""
    url = "https://en.wikipedia.org/wiki/Nasdaq-100"
    try:
        with httpx.Client(
            timeout=20.0,
            headers={"User-Agent": SEC_USER_AGENT},
            follow_redirects=True,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "lxml")
        table = soup.find("table", {"id": "constituents"})
        if not table:
            return []

        results: list[tuple[str, str, str | None, str | None]] = []
        headers = [th.get_text(strip=True) for th in table.find_all("th")]
        sym_idx = next((i for i, h in enumerate(headers) if "Ticker" in h or "Symbol" in h), 0)
        name_idx = next((i for i, h in enumerate(headers) if "Company" in h), 1)
        sec_idx = next((i for i, h in enumerate(headers) if "Sector" in h or "ICB" in h), None)
        ind_idx = next((i for i, h in enumerate(headers) if "Subsector" in h or "Industry" in h), None)

        for tr in table.find_all("tr")[1:]:
            tds = [td.get_text(strip=True) for td in tr.find_all("td")]
            if len(tds) <= max(sym_idx, name_idx):
                continue
            sym = tds[sym_idx].strip().upper()
            name = tds[name_idx].strip()
            sec = tds[sec_idx].strip() if sec_idx is not None and sec_idx < len(tds) else None
            ind = tds[ind_idx].strip() if ind_idx is not None and ind_idx < len(tds) else None
            if sym and name:
                results.append((sym, name, sec, ind))
        return results
    except Exception as exc:
        print(f"[WARN] NASDAQ-100 목록 조회 실패(S&P500만 진행): {exc}", file=sys.stderr, flush=True)
        return []


def sync_us_stock_list(universe: str = "sp500_ndx100") -> int:
    """
    Sync US stocks into unified stocks table with SEC 10-digit CIK mapping.
    - universe='sp500_ndx100' (default): S&P 500 + NASDAQ 100 (~520-550 stocks)
    - universe='all': NYSE + NASDAQ all listed stocks (~5,000+ stocks)
    """
    cik_map = _fetch_sec_cik_map()
    by_symbol: dict[str, tuple[str, str, str, str | None, str | None]] = {}

    if universe == "sp500_ndx100":
        sp_df = fdr.StockListing("S&P500")
        if sp_df is not None and not sp_df.empty:
            for _, row in sp_df.iterrows():
                sym = str(row["Symbol"]).strip().upper().replace(".", "-")
                name = str(row["Name"]).strip()
                sec = str(row["Sector"]).strip() if "Sector" in sp_df.columns and pd.notna(row["Sector"]) else None
                ind = str(row["Industry"]).strip() if "Industry" in sp_df.columns and pd.notna(row["Industry"]) else None
                by_symbol[sym] = (sym, name, "SP500", sec, ind)

        for sym, name, sec, ind in _fetch_nasdaq100_list():
            norm_sym = sym.replace(".", "-")
            if norm_sym not in by_symbol:
                by_symbol[norm_sym] = (norm_sym, name, "NASDAQ100", sec, ind)
    elif universe == "all":
        for market_name in ("NASDAQ", "NYSE"):
            df = fdr.StockListing(market_name)
            if df is None or df.empty:
                continue
            for _, row in df.iterrows():
                sym = str(row.get("Symbol", "")).strip().upper().replace(".", "-")
                name = str(row.get("Name", "")).strip()
                if not sym or not name or "^" in sym or "/" in sym:
                    continue
                sec = str(row["Industry"]).strip() if "Industry" in df.columns and pd.notna(row["Industry"]) else None
                if sym not in by_symbol:
                    by_symbol[sym] = (sym, name, market_name, sec, None)
    else:
        raise ValueError(f"지원하지 않는 universe: {universe}")

    now = _now_iso()
    records: list[tuple] = []
    for sym, name, market, sec, ind in by_symbol.values():
        cik = cik_map.get(sym) or cik_map.get(sym.replace("-", "."))
        is_fin = _is_us_financial(sec, ind)
        records.append((sym, "US", "USD", cik, name, market, sec, ind, is_fin, now))

    with db_session() as conn:
        conn.executemany(
            """
            INSERT INTO stocks (
                stock_code, country, currency, cik, name, market,
                sector, industry, is_financial, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(stock_code) DO UPDATE SET
                country = 'US',
                currency = 'USD',
                cik = COALESCE(excluded.cik, stocks.cik),
                name = excluded.name,
                market = excluded.market,
                sector = COALESCE(excluded.sector, stocks.sector),
                industry = COALESCE(excluded.industry, stocks.industry),
                is_financial = excluded.is_financial,
                is_active = 1,
                updated_at = excluded.updated_at
            """,
            records,
        )
        # Safely mark delisted US stocks inactive when full NYSE+NASDAQ sync succeeded
        if universe == "all" and len(records) >= 3000:
            conn.execute(
                "UPDATE stocks SET is_active = 0 WHERE country = 'US' AND updated_at < ?",
                (now,),
            )

    matched_cik = sum(1 for r in records if r[3] is not None)
    print(f"미국 종목 마스터 동기화 완료 ({universe}): {len(records)}개 종목 (SEC CIK 매핑: {matched_cik}개)", flush=True)
    return len(records)


def _fetch_us_adjusted_ohlcv(
    stock_id: int, ticker: str, start_date: str, retries: int = 3
) -> list[tuple]:
    """Fetch Yahoo Finance adjusted OHLCV via FinanceDataReader and store prices in integer cents."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            df = fdr.DataReader(ticker, start_date)
            if df is None or df.empty:
                return []

            has_adj = "Adj Close" in df.columns
            rows: list[tuple] = []
            for idx, row in df.iterrows():
                ts = pd.Timestamp(idx)
                trade_date_int = ts.year * 10000 + ts.month * 100 + ts.day
                raw_close = row.get("Close")
                adj_close = row.get("Adj Close") if has_adj else raw_close
                if pd.isna(adj_close) or float(adj_close) <= 0:
                    continue

                ratio = 1.0
                if pd.notna(raw_close) and float(raw_close) > 0:
                    ratio = float(adj_close) / float(raw_close)

                open_p = _to_cents(float(row["Open"]) * ratio) if pd.notna(row.get("Open")) else None
                high_p = _to_cents(float(row["High"]) * ratio) if pd.notna(row.get("High")) else None
                low_p = _to_cents(float(row["Low"]) * ratio) if pd.notna(row.get("Low")) else None
                close_p = _to_cents(adj_close)
                volume = _to_int(row.get("Volume"))
                if close_p is None or close_p <= 0:
                    continue
                rows.append((stock_id, trade_date_int, open_p, high_p, low_p, close_p, volume))

            return rows
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(8.0, 1.5 * (2 ** (attempt - 1))))

    if last_err:
        raise last_err
    return []


def _int_to_date(val: int) -> date:
    return date(val // 10000, (val // 100) % 100, val % 100)


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def sync_us_prices(
    tickers: list[str] | None = None,
    days: int | None = None,
    full_backfill: bool = False,
    batch_size: int = 150,
) -> dict[str, int]:
    """
    Fast incremental daily adjusted price sync for US stocks using yfinance batch download.
    - Downloads recent 7 days in batches of 150 tickers (~4-6 min for all 6,695 US stocks).
    - Auto-detects stock splits (>1% overlap price mismatch) and re-fetches full 10y history for that ticker.
    """
    import yfinance as yf

    backfill_days = days or PRICE_BACKFILL_DAYS
    default_start = (date.today() - timedelta(days=backfill_days)).strftime("%Y-%m-%d")

    with db_session() as conn:
        if tickers:
            norm = [t.strip().upper().replace(".", "-") for t in tickers]
            placeholders = ",".join("?" for _ in norm)
            targets = [
                (int(r["stock_id"]), r["stock_code"])
                for r in conn.execute(
                    f"SELECT stock_id, stock_code FROM stocks "
                    f"WHERE country = 'US' AND stock_code IN ({placeholders})",
                    norm,
                ).fetchall()
            ]
        else:
            # Only incrementally sync US stocks that have active history (skip dead/404 SPAC units)
            targets = [
                (int(r["stock_id"]), r["stock_code"])
                for r in conn.execute(
                    """
                    SELECT s.stock_id, s.stock_code
                    FROM stocks s
                    JOIN price_backfill_state p ON p.stock_id = s.stock_id
                    WHERE s.country = 'US' AND s.is_active = 1 AND p.rows_count > 0
                    ORDER BY s.stock_code
                    """
                ).fetchall()
            ]

        latest_map: dict[int, tuple[int, int]] = {}
        for r in conn.execute(
            """
            SELECT dp.stock_id, dp.trade_date, dp.close
            FROM daily_prices dp
            INNER JOIN (
                SELECT dp2.stock_id, MAX(dp2.trade_date) AS max_date
                FROM daily_prices dp2
                JOIN stocks s ON s.stock_id = dp2.stock_id
                WHERE s.country = 'US'
                GROUP BY dp2.stock_id
            ) latest
            ON dp.stock_id = latest.stock_id AND dp.trade_date = latest.max_date
            """
        ).fetchall():
            latest_map[int(r["stock_id"])] = (int(r["trade_date"]), int(r["close"]))

    if full_backfill:
        return backfill_us_prices(
            years=max(1, backfill_days // 365),
            tickers=[t for _, t in targets],
            resume=False,
        )

    total_rows = 0
    resynced_splits = 0
    failed_batches = 0
    batches = list(_chunks(targets, batch_size))
    start_ts = time.monotonic()

    print(
        f"[US BATCH SYNC] 대상 {len(targets):,}개 종목 ({len(batches)}개 배치, 배치당 {batch_size}개)",
        flush=True,
    )

    for b_idx, batch in enumerate(batches, start=1):
        sym_list = [t for _, t in batch]
        id_by_sym = {t: sid for sid, t in batch}
        try:
            df = yf.download(
                tickers=sym_list,
                period="14d",
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
            )
            if df is None or df.empty:
                continue

            upsert_rows: list[tuple] = []
            split_targets: list[tuple[int, str]] = []
            multi = isinstance(df.columns, pd.MultiIndex)

            for sym in sym_list:
                sid = id_by_sym[sym]
                try:
                    sub = df[sym] if multi else df
                except KeyError:
                    continue
                if sub is None or sub.empty:
                    continue

                sym_rows: list[tuple] = []
                for idx_dt, row in sub.iterrows():
                    close_c = _to_cents(row.get("Close"))
                    if close_c is None or close_c <= 0:
                        continue
                    ts = pd.Timestamp(idx_dt)
                    dt_int = ts.year * 10000 + ts.month * 100 + ts.day
                    sym_rows.append(
                        (
                            sid,
                            dt_int,
                            _to_cents(row.get("Open")),
                            _to_cents(row.get("High")),
                            _to_cents(row.get("Low")),
                            close_c,
                            _to_int(row.get("Volume")),
                        )
                    )

                if not sym_rows:
                    continue

                existing = latest_map.get(sid)
                if existing:
                    last_dt_int, last_close = existing
                    overlap = next((r for r in sym_rows if r[1] == last_dt_int), None)
                    if overlap and last_close > 0 and abs(overlap[5] - last_close) / last_close > 0.01:
                        split_targets.append((sid, sym))
                        continue

                upsert_rows.extend(sym_rows)

            # Re-fetch full 10y history for split-adjusted tickers only
            for sid, sym in split_targets:
                try:
                    full_rows = _fetch_us_adjusted_ohlcv(sid, sym, default_start)
                    upsert_rows.extend(full_rows)
                    resynced_splits += 1
                except Exception as exc:
                    print(f"[WARN] US {sym} 분할 재동기화 실패: {exc}", file=sys.stderr, flush=True)

            if upsert_rows:
                with db_session() as conn:
                    conn.executemany(
                        """
                        INSERT INTO daily_prices (
                            stock_id, trade_date, open, high, low, close, volume
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(stock_id, trade_date) DO UPDATE SET
                            open = excluded.open,
                            high = excluded.high,
                            low = excluded.low,
                            close = excluded.close,
                            volume = excluded.volume
                        """,
                        upsert_rows,
                    )
                total_rows += len(upsert_rows)

            if b_idx == 1 or b_idx % 5 == 0 or b_idx == len(batches):
                elapsed = time.monotonic() - start_ts
                print(
                    f"[US BATCH {b_idx}/{len(batches)}] 누적 {total_rows:,}건 "
                    f"(분할재동기화: {resynced_splits} | 경과 {_fmt_duration(elapsed)})",
                    flush=True,
                )
        except Exception as exc:
            failed_batches += 1
            print(f"[WARN] US 배치 {b_idx} 실패: {exc}", file=sys.stderr, flush=True)

        time.sleep(0.5)

    return {
        "stocks_processed": len(targets),
        "rows_upserted": total_rows,
        "resynced_splits": resynced_splits,
        "failed_batches": failed_batches,
    }


def backfill_us_prices(
    years: int = 10,
    tickers: list[str] | None = None,
    resume: bool = True,
    retries: int = 3,
    delay: float | None = None,
) -> dict[str, int]:
    """Resumable N-year adjusted daily price backfill for US stocks (stored in integer cents)."""
    target_start_dt = date.today() - timedelta(days=years * 365)
    target_start_str = target_start_dt.strftime("%Y-%m-%d")
    target_start_int = _date_to_int(target_start_dt)
    sleep_sec = REQUEST_DELAY_SEC if delay is None else delay

    with db_session() as conn:
        if tickers:
            norm = [t.strip().upper().replace(".", "-") for t in tickers]
            placeholders = ",".join("?" for _ in norm)
            targets = conn.execute(
                f"SELECT stock_id, stock_code, name FROM stocks "
                f"WHERE country = 'US' AND stock_code IN ({placeholders}) ORDER BY stock_code",
                norm,
            ).fetchall()
        else:
            targets = conn.execute(
                "SELECT stock_id, stock_code, name FROM stocks "
                "WHERE country = 'US' AND is_active = 1 ORDER BY stock_code"
            ).fetchall()

        done_ids: set[int] = set()
        if resume:
            for r in conn.execute(
                "SELECT stock_id, target_start_date FROM price_backfill_state"
            ).fetchall():
                if int(r["target_start_date"]) <= target_start_int:
                    done_ids.add(int(r["stock_id"]))

    total = len(targets)
    pending = [
        (int(r["stock_id"]), r["stock_code"], r["name"])
        for r in targets
        if int(r["stock_id"]) not in done_ids
    ]
    skipped = total - len(pending)

    print(
        f"[US START] 미국 {years}년 주가 백필 시작 ({target_start_str} ~ 오늘) | "
        f"전체: {total}, 스킵: {skipped}, 대상: {len(pending)}",
        flush=True,
    )

    total_rows = 0
    succeeded = 0
    failed = 0
    start_ts = time.monotonic()

    for idx, (stock_id, ticker, name) in enumerate(pending, start=1):
        try:
            rows = _fetch_us_adjusted_ohlcv(stock_id, ticker, target_start_str, retries=retries)
            now = _now_iso()
            with db_session() as conn:
                if rows:
                    conn.executemany(
                        """
                        INSERT INTO daily_prices (
                            stock_id, trade_date, open, high, low, close, volume
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(stock_id, trade_date) DO UPDATE SET
                            open = excluded.open,
                            high = excluded.high,
                            low = excluded.low,
                            close = excluded.close,
                            volume = excluded.volume
                        """,
                        rows,
                    )
                    min_dt = rows[0][1]
                    max_dt = rows[-1][1]
                else:
                    min_dt = None
                    max_dt = None

                conn.execute(
                    """
                    INSERT INTO price_backfill_state (
                        stock_id, target_start_date, min_trade_date, max_trade_date,
                        rows_count, completed_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(stock_id) DO UPDATE SET
                        target_start_date = excluded.target_start_date,
                        min_trade_date = excluded.min_trade_date,
                        max_trade_date = excluded.max_trade_date,
                        rows_count = excluded.rows_count,
                        completed_at = excluded.completed_at
                    """,
                    (stock_id, target_start_int, min_dt, max_dt, len(rows), now),
                )

            total_rows += len(rows)
            succeeded += 1

            if idx == 1 or idx % 20 == 0 or idx == len(pending):
                elapsed = time.monotonic() - start_ts
                eta = (elapsed / idx) * (len(pending) - idx)
                print(
                    f"[US {idx}/{len(pending)}] {ticker} {name}: {len(rows)}건 저장 "
                    f"(누적 {total_rows:,}건 | 경과 {_fmt_duration(elapsed)} | ETA {_fmt_duration(eta)})",
                    flush=True,
                )
        except Exception as exc:
            failed += 1
            print(f"[WARN] [US {idx}/{len(pending)}] {ticker} 수집 실패: {exc}", file=sys.stderr, flush=True)

        if sleep_sec > 0:
            time.sleep(sleep_sec)

    summary = {
        "total_stocks": total,
        "skipped": skipped,
        "succeeded": succeeded,
        "failed": failed,
        "rows_upserted": total_rows,
    }
    print(f"[US DONE] {summary}", flush=True)
    return summary
