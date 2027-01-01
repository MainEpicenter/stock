from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
import sys
import time

import FinanceDataReader as fdr
import httpx
import pandas as pd

from src.config import PRICE_BACKFILL_DAYS, REQUEST_DELAY_SEC
from src.db.connection import db_session

FINANCIAL_KEYWORDS = (
    "은행",
    "증권",
    "보험",
    "금융",
    "캐피탈",
    "저축은행",
    "리츠",
    "스팩",
    "SPAC",
    "투자신탁",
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


def _int_to_date(val: int) -> date:
    return date(val // 10000, (val // 100) % 100, val % 100)


def _is_financial_entity(name: str, sector: str | None) -> int:
    text = f"{name} {sector or ''}"
    return 1 if any(kw in text for kw in FINANCIAL_KEYWORDS) else 0


def _to_int(val) -> int | None:
    if pd.isna(val):
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _start_sync_log(job_name: str) -> int:
    with db_session() as conn:
        cur = conn.execute(
            "INSERT INTO sync_logs (job_name, started_at, status) VALUES (?, ?, 'running')",
            (job_name, _now_iso()),
        )
        return int(cur.lastrowid)


def _finish_sync_log(log_id: int, status: str, records_affected: int, message: str) -> None:
    with db_session() as conn:
        conn.execute(
            """
            UPDATE sync_logs
            SET finished_at = ?, status = ?, records_affected = ?, message = ?
            WHERE id = ?
            """,
            (_now_iso(), status, records_affected, message, log_id),
        )


def sync_stock_list(markets: tuple[str, ...] = ("KOSPI", "KOSDAQ")) -> int:
    """Fetch KRX stock listing (KOSPI/KOSDAQ) and upsert into stocks table."""
    log_id = _start_sync_log("sync_stock_list")
    try:
        df = fdr.StockListing("KRX")
        if df is None or df.empty:
            raise RuntimeError("KRX 종목 리스트를 가져오지 못했습니다.")

        sector_map: dict[str, tuple[str | None, str | None]] = {}
        try:
            desc_df = fdr.StockListing("KRX-DESC")
            if desc_df is not None and not desc_df.empty and "Code" in desc_df.columns:
                for _, row in desc_df.iterrows():
                    code = str(row["Code"]).strip().zfill(6)
                    sec = (
                        str(row["Sector"]).strip()
                        if "Sector" in desc_df.columns and pd.notna(row["Sector"])
                        else None
                    )
                    ind = (
                        str(row["Industry"]).strip()
                        if "Industry" in desc_df.columns and pd.notna(row["Industry"])
                        else None
                    )
                    sector_map[code] = (sec, ind)
        except Exception:
            pass

        market_col = "Market" if "Market" in df.columns else None
        code_col = "Code" if "Code" in df.columns else "Symbol"
        name_col = "Name"
        marcap_col = "Marcap" if "Marcap" in df.columns else None
        stocks_col = "Stocks" if "Stocks" in df.columns else None

        now = _now_iso()
        records: list[tuple] = []
        for _, row in df.iterrows():
            market = (
                str(row[market_col]).strip()
                if market_col and pd.notna(row[market_col])
                else "KRX"
            )
            if market.startswith("KOSDAQ"):
                market = "KOSDAQ"
            if markets and market not in markets:
                continue

            code = str(row[code_col]).strip().zfill(6)
            name = str(row[name_col]).strip()
            marcap = _to_int(row[marcap_col]) if marcap_col else None
            shares = _to_int(row[stocks_col]) if stocks_col else None
            sector, industry = sector_map.get(code, (None, None))
            is_fin = _is_financial_entity(name, sector)

            records.append((code, name, market, sector, industry, marcap, shares, is_fin, now))

        with db_session() as conn:
            conn.executemany(
                """
                INSERT INTO stocks (
                    stock_code, name, market, sector, industry,
                    market_cap, shares_outstanding, is_financial, is_active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(stock_code) DO UPDATE SET
                    name = excluded.name,
                    market = excluded.market,
                    sector = COALESCE(excluded.sector, stocks.sector),
                    industry = COALESCE(excluded.industry, stocks.industry),
                    market_cap = COALESCE(excluded.market_cap, stocks.market_cap),
                    shares_outstanding = COALESCE(excluded.shares_outstanding, stocks.shares_outstanding),
                    is_financial = excluded.is_financial,
                    is_active = 1,
                    updated_at = excluded.updated_at
                """,
                records,
            )
            # Safely mark delisted KR stocks inactive only when full KRX listing succeeded
            if markets == ("KOSPI", "KOSDAQ") and len(records) >= 1500:
                conn.execute(
                    "UPDATE stocks SET is_active = 0 WHERE country = 'KR' AND updated_at < ?",
                    (now,),
                )

        _finish_sync_log(log_id, "success", len(records), f"{len(records)}개 종목 동기화 완료")
        return len(records)
    except Exception as exc:
        _finish_sync_log(log_id, "error", 0, str(exc))
        raise


NAVER_FCHART_URL = "https://fchart.stock.naver.com/sise.nhn"
_ITEM_DATA_RE = re.compile(r'data="([^"]+)"')


def _fetch_adjusted_ohlcv(
    stock_id: int, stock_code: str, start_date: str, retries: int = 3
) -> list[tuple]:
    """
    Fetch adjusted daily OHLCV directly from Naver Finance fchart XML API
    (fast, zero-pandas, reliable even when FinanceDataReader Naver reader breaks).
    """
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
    start_int = _date_to_int(start_dt)
    delta_days = max(10, (date.today() - start_dt).days)
    count = min(3000, max(30, int(delta_days * 0.75) + 30))

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    NAVER_FCHART_URL,
                    params={
                        "symbol": stock_code,
                        "timeframe": "day",
                        "count": str(count),
                        "requestType": "0",
                    },
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                resp.raise_for_status()

            text = resp.content.decode("euc-kr", errors="ignore")
            rows: list[tuple] = []
            for raw in _ITEM_DATA_RE.findall(text):
                parts = raw.split("|")
                if len(parts) < 6:
                    continue
                try:
                    trade_date_int = int(parts[0])
                    if trade_date_int < start_int:
                        continue
                    open_p = int(parts[1]) if parts[1] != "null" else None
                    high_p = int(parts[2]) if parts[2] != "null" else None
                    low_p = int(parts[3]) if parts[3] != "null" else None
                    close = int(parts[4]) if parts[4] != "null" else None
                    volume = int(parts[5]) if parts[5] != "null" else 0
                except ValueError:
                    continue
                if close is None or close <= 0:
                    continue
                rows.append((stock_id, trade_date_int, open_p, high_p, low_p, close, volume))

            return rows
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(8.0, 1.5 * (2 ** (attempt - 1))))

    if last_err:
        raise last_err
    return []


def _upsert_price_rows(conn, rows: list[tuple]) -> None:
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


def backfill_prices(
    years: int = 10,
    stock_codes: list[str] | None = None,
    resume: bool = True,
    retries: int = 3,
    delay: float | None = None,
) -> dict[str, int]:
    """
    Backfill N years of adjusted daily prices into compact SQLite WITHOUT ROWID table.
    - Tracks per-stock completion in price_backfill_state so --resume skips completed stocks.
    """
    target_start_dt = date.today() - timedelta(days=years * 365)
    target_start_str = target_start_dt.strftime("%Y-%m-%d")
    target_start_int = _date_to_int(target_start_dt)
    sleep_sec = REQUEST_DELAY_SEC if delay is None else delay
    log_id = _start_sync_log(f"backfill_prices_{years}y")

    with db_session() as conn:
        if stock_codes:
            placeholders = ",".join("?" for _ in stock_codes)
            targets = conn.execute(
                f"SELECT stock_id, stock_code, name FROM stocks "
                f"WHERE stock_code IN ({placeholders}) ORDER BY market_cap DESC",
                stock_codes,
            ).fetchall()
        else:
            targets = conn.execute(
                "SELECT stock_id, stock_code, name FROM stocks "
                "WHERE country = 'KR' AND is_active = 1 ORDER BY market_cap DESC"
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
        f"[START] {years}년 주가 백필 시작 (기준일: {target_start_str} ~ 오늘) | "
        f"전체: {total}, 스킵(완료): {skipped}, 대상: {len(pending)}",
        flush=True,
    )

    total_rows = 0
    succeeded = 0
    failed = 0
    start_ts = time.monotonic()

    try:
        for idx, (stock_id, code, name) in enumerate(pending, start=1):
            try:
                rows = _fetch_adjusted_ohlcv(stock_id, code, target_start_str, retries=retries)
                now = _now_iso()
                with db_session() as conn:
                    if rows:
                        _upsert_price_rows(conn, rows)
                        min_dt = rows[0][1]
                        max_dt = rows[-1][1]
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
                    avg_per_item = elapsed / idx
                    eta = avg_per_item * (len(pending) - idx)
                    print(
                        f"[{idx}/{len(pending)}] {code} {name}: {len(rows)}건 저장 "
                        f"(누적 {total_rows:,}건 | 경과 {_fmt_duration(elapsed)} | ETA {_fmt_duration(eta)})",
                        flush=True,
                    )
            except Exception as exc:
                failed += 1
                print(
                    f"[WARN] [{idx}/{len(pending)}] {code} {name} 수집 실패: {exc}",
                    file=sys.stderr,
                    flush=True,
                )

            if sleep_sec > 0:
                time.sleep(sleep_sec)

        elapsed_total = time.monotonic() - start_ts
        summary = {
            "total_stocks": total,
            "skipped": skipped,
            "succeeded": succeeded,
            "failed": failed,
            "rows_upserted": total_rows,
        }
        msg = (
            f"완료 ({_fmt_duration(elapsed_total)}): "
            f"성공 {succeeded}, 스킵 {skipped}, 실패 {failed}, 총 {total_rows:,}건"
        )
        print(f"[DONE] {msg}", flush=True)
        _finish_sync_log(log_id, "success" if failed == 0 else "partial", total_rows, msg)
        return summary
    except Exception as exc:
        _finish_sync_log(log_id, "error", total_rows, str(exc))
        raise


def sync_prices(
    stock_codes: list[str] | None = None,
    days: int | None = None,
    full_backfill: bool = False,
) -> dict[str, int]:
    """
    Incremental daily adjusted price sync.
    - Fetches from (latest stored date - 5 days) per stock.
    - Auto-detects stock split / rights-issue price adjustments and re-syncs full history.
    """
    backfill_days = days or PRICE_BACKFILL_DAYS
    default_start = (date.today() - timedelta(days=backfill_days)).strftime("%Y-%m-%d")
    log_id = _start_sync_log("sync_prices_incremental")

    with db_session() as conn:
        if stock_codes:
            placeholders = ",".join("?" for _ in stock_codes)
            targets = [
                (int(r["stock_id"]), r["stock_code"])
                for r in conn.execute(
                    f"SELECT stock_id, stock_code FROM stocks WHERE stock_code IN ({placeholders})",
                    stock_codes,
                ).fetchall()
            ]
        else:
            targets = [
                (int(r["stock_id"]), r["stock_code"])
                for r in conn.execute(
                    "SELECT stock_id, stock_code FROM stocks "
                    "WHERE country = 'KR' AND is_active = 1 ORDER BY market_cap DESC"
                ).fetchall()
            ]

        latest_map: dict[int, tuple[int, int]] = {}
        for r in conn.execute(
            """
            SELECT dp.stock_id, dp.trade_date, dp.close
            FROM daily_prices dp
            INNER JOIN (
                SELECT stock_id, MAX(trade_date) AS max_date
                FROM daily_prices
                GROUP BY stock_id
            ) latest
            ON dp.stock_id = latest.stock_id AND dp.trade_date = latest.max_date
            """
        ).fetchall():
            latest_map[int(r["stock_id"])] = (int(r["trade_date"]), int(r["close"]))

    total_rows = 0
    resynced_splits = 0
    failed = 0

    try:
        for idx, (stock_id, code) in enumerate(targets, start=1):
            try:
                existing = latest_map.get(stock_id)
                if full_backfill or not existing:
                    start_str = default_start
                else:
                    last_dt = _int_to_date(existing[0])
                    start_str = (last_dt - timedelta(days=5)).strftime("%Y-%m-%d")

                rows = _fetch_adjusted_ohlcv(stock_id, code, start_str)
                if not rows:
                    time.sleep(REQUEST_DELAY_SEC)
                    continue

                if not full_backfill and existing:
                    last_date_int, last_close = existing
                    overlap = next((r for r in rows if r[1] == last_date_int), None)
                    if overlap and last_close > 0:
                        diff_ratio = abs(overlap[5] - last_close) / last_close
                        if diff_ratio > 0.01:
                            rows = _fetch_adjusted_ohlcv(stock_id, code, default_start)
                            resynced_splits += 1

                with db_session() as conn:
                    _upsert_price_rows(conn, rows)
                total_rows += len(rows)

                if idx % 100 == 0 or idx == len(targets):
                    print(
                        f"[SYNC {idx}/{len(targets)}] 누적 {total_rows:,}건 (분할재동기화: {resynced_splits})",
                        flush=True,
                    )
            except Exception as exc:
                failed += 1
                print(f"[WARN] {code} 시세 수집 실패: {exc}", file=sys.stderr, flush=True)

            time.sleep(REQUEST_DELAY_SEC)

        result = {
            "stocks_processed": len(targets),
            "rows_upserted": total_rows,
            "resynced_splits": resynced_splits,
            "failed": failed,
        }
        _finish_sync_log(log_id, "success" if failed == 0 else "partial", total_rows, str(result))
        return result
    except Exception as exc:
        _finish_sync_log(log_id, "error", total_rows, str(exc))
        raise
