from __future__ import annotations

import argparse
from datetime import date, timedelta

from src.collector.dart_client import (
    sync_dart_corp_codes,
    sync_disclosures,
    sync_financials,
)
from src.collector.krx_prices import backfill_prices, sync_prices, sync_stock_list
from src.config import DB_PATH
from src.db.connection import db_session, vacuum_db
from src.db.schema import init_db


def _fmt_date_int(val: int | None) -> str:
    if not val:
        return "-"
    s = str(val)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else s


def _print_db_status() -> None:
    with db_session() as conn:
        stock_cnt = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        price_cnt = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
        done_cnt = conn.execute("SELECT COUNT(*) FROM price_backfill_state").fetchone()[0]
        date_range = conn.execute(
            "SELECT MIN(trade_date) AS min_dt, MAX(trade_date) AS max_dt FROM daily_prices"
        ).fetchone()
        fin_cnt = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
        disc_cnt = conn.execute("SELECT COUNT(*) FROM disclosures").fetchone()[0]

    size_mb = (DB_PATH.stat().st_size / (1024 * 1024)) if DB_PATH.exists() else 0.0
    print("=== SQLite DB 현황 ===")
    print(f"- DB 파일 크기: {size_mb:.2f} MB ({DB_PATH})")
    print(f"- 종목 마스터(stocks): {stock_cnt:,}개")
    print(f"- 10년 백필 완료 종목(price_backfill_state): {done_cnt:,} / {stock_cnt:,}개")
    print(
        f"- 일별 시세(daily_prices): {price_cnt:,}건 "
        f"({_fmt_date_int(date_range['min_dt'])} ~ {_fmt_date_int(date_range['max_dt'])})"
    )
    print(f"- 재무제표(financials): {fin_cnt:,}건")
    print(f"- 공시(disclosures): {disc_cnt:,}건")


def main() -> None:
    parser = argparse.ArgumentParser(description="Korean Stock & DART Data Collector")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Initialize SQLite database schema")
    sub.add_parser("status", help="Show current SQLite database statistics")
    sub.add_parser("vacuum", help="Compact SQLite DB with WAL checkpoint + VACUUM")
    sub.add_parser("sync-stocks", help="Sync KRX KOSPI/KOSDAQ stock master list")

    p_backfill = sub.add_parser(
        "backfill-prices",
        help="Resumable multi-year (default 10y) adjusted daily price backfill",
    )
    p_backfill.add_argument("--years", type=int, default=10, help="Years to backfill (default: 10)")
    p_backfill.add_argument(
        "--codes",
        nargs="+",
        help="Optional list of 6-digit stock codes (e.g. 005930 000660)",
    )
    p_backfill.add_argument(
        "--no-resume",
        action="store_true",
        help="Force re-fetch even for stocks already marked completed",
    )
    p_backfill.add_argument("--delay", type=float, default=None, help="Delay seconds between requests")

    p_prices = sub.add_parser("sync-prices", help="Incremental daily adjusted price sync")
    p_prices.add_argument(
        "--codes",
        nargs="+",
        help="Optional list of 6-digit stock codes (e.g. 005930 000660)",
    )
    p_prices.add_argument("--days", type=int, default=None, help="Backfill lookback days")
    p_prices.add_argument("--full", action="store_true", help="Force full backfill")

    sub.add_parser("sync-dart-corps", help="Sync DART corp_code mapping (requires API_K_DART)")

    p_fin = sub.add_parser("sync-financials", help="Sync DART financials (requires API_K_DART)")
    p_fin.add_argument("--year", type=int, required=True, help="Business year (e.g. 2025)")
    p_fin.add_argument(
        "--reprt",
        default="11011",
        choices=["11011", "11012", "11013", "11014"],
        help="11011=사업, 11012=반기, 11013=1분기, 11014=3분기",
    )
    p_fin.add_argument("--codes", nargs="+", help="Optional list of 6-digit stock codes")

    p_disc = sub.add_parser("sync-disclosures", help="Sync DART disclosures (requires API_K_DART)")
    p_disc.add_argument("--days", type=int, default=7, help="Lookback days (default: 7)")

    args = parser.parse_args()

    if args.command == "init-db":
        init_db()
        print("SQLite DB 초기화 완료.")
    elif args.command == "status":
        init_db()
        _print_db_status()
    elif args.command == "vacuum":
        before, after = vacuum_db()
        print(
            f"VACUUM 완료: {before / (1024 * 1024):.2f} MB -> {after / (1024 * 1024):.2f} MB"
        )
    elif args.command == "sync-stocks":
        init_db()
        count = sync_stock_list()
        print(f"종목 마스터 동기화 완료: {count}개 종목")
    elif args.command == "backfill-prices":
        init_db()
        result = backfill_prices(
            years=args.years,
            stock_codes=args.codes,
            resume=not args.no_resume,
            delay=args.delay,
        )
        print(f"백필 결과: {result}")
    elif args.command == "sync-prices":
        init_db()
        result = sync_prices(stock_codes=args.codes, days=args.days, full_backfill=args.full)
        print(f"시세 동기화 완료: {result}")
    elif args.command == "sync-dart-corps":
        init_db()
        matched = sync_dart_corp_codes()
        print(f"DART corp_code 매핑 완료: {matched}개 종목 매칭")
    elif args.command == "sync-financials":
        init_db()
        count = sync_financials(bsns_year=args.year, reprt_code=args.reprt, stock_codes=args.codes)
        print(f"DART 재무제표 동기화 완료 ({args.year}/{args.reprt}): {count}건")
    elif args.command == "sync-disclosures":
        init_db()
        end_de = date.today().strftime("%Y%m%d")
        bgn_de = (date.today() - timedelta(days=args.days)).strftime("%Y%m%d")
        count = sync_disclosures(bgn_de=bgn_de, end_de=end_de)
        print(f"DART 공시 동기화 완료 ({bgn_de}~{end_de}): {count}건")


if __name__ == "__main__":
    main()
