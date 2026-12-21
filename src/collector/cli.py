from __future__ import annotations

import argparse
from datetime import date, timedelta

from src.analytics.metrics import compute_all_metrics, screen_stocks
from src.collector.dart_client import (
    fetch_dart_disclosures_raw,
    fetch_dart_financials_raw,
    parse_dart_raw,
    sync_dart_corp_codes,
    sync_disclosures,
    sync_financials,
)
from src.collector.krx_prices import backfill_prices, sync_prices, sync_stock_list
from src.collector.macro import sync_macro_indicators
from src.collector.sec_client import fetch_sec_raw, parse_sec_raw
from src.collector.us_prices import backfill_us_prices, sync_us_prices, sync_us_stock_list
from src.config import DB_PATH, RAW_DART_DB_PATH, RAW_SEC_DB_PATH
from src.db.connection import db_session, vacuum_db
from src.db.raw_dart import init_raw_dart_db, raw_dart_session
from src.db.raw_sec import init_raw_sec_db, raw_sec_session
from src.db.schema import init_db
from src.exporter.web_export import export_web_data


def _fmt_date_int(val: int | None) -> str:
    if not val:
        return "-"
    s = str(val)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else s


def _print_db_status() -> None:
    with db_session() as conn:
        country_rows = conn.execute(
            "SELECT country, COUNT(*) AS cnt, "
            "SUM(CASE WHEN corp_code IS NOT NULL THEN 1 ELSE 0 END) AS dart_cnt, "
            "SUM(CASE WHEN cik IS NOT NULL THEN 1 ELSE 0 END) AS sec_cnt "
            "FROM stocks GROUP BY country"
        ).fetchall()
        stock_cnt = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        price_cnt = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
        done_cnt = conn.execute("SELECT COUNT(*) FROM price_backfill_state").fetchone()[0]
        date_range = conn.execute(
            "SELECT MIN(trade_date) AS min_dt, MAX(trade_date) AS max_dt FROM daily_prices"
        ).fetchone()
        fin_cnt = conn.execute("SELECT COUNT(*) FROM financials").fetchone()[0]
        fin_years = conn.execute(
            "SELECT MIN(bsns_year) AS min_y, MAX(bsns_year) AS max_y FROM financials"
        ).fetchone()
        disc_cnt = conn.execute("SELECT COUNT(*) FROM disclosures").fetchone()[0]
        metrics_cnt = conn.execute("SELECT COUNT(*) FROM daily_metrics").fetchone()[0]

    size_mb = (DB_PATH.stat().st_size / (1024 * 1024)) if DB_PATH.exists() else 0.0
    print("=== SQLite DB 현황 (stock.db) ===")
    print(f"- DB 파일 크기: {size_mb:.2f} MB ({DB_PATH})")
    for r in country_rows:
        extra = f"DART: {r['dart_cnt']:,}" if r["country"] == "KR" else f"SEC CIK: {r['sec_cnt']:,}"
        print(f"- 종목 마스터[{r['country']}]: {r['cnt']:,}개 ({extra})")
    print(f"- 10년 백필 완료 종목(price_backfill_state): {done_cnt:,} / {stock_cnt:,}개")
    print(
        f"- 일별 시세(daily_prices): {price_cnt:,}건 "
        f"({_fmt_date_int(date_range['min_dt'])} ~ {_fmt_date_int(date_range['max_dt'])})"
    )
    print(
        f"- 재무제표(financials): {fin_cnt:,}건 "
        f"({fin_years['min_y'] or '-'} ~ {fin_years['max_y'] or '-'})"
    )
    print(f"- 공시(disclosures): {disc_cnt:,}건 | 지표(daily_metrics): {metrics_cnt:,}개")

    if RAW_DART_DB_PATH.exists():
        raw_mb = RAW_DART_DB_PATH.stat().st_size / (1024 * 1024)
        with raw_dart_session() as rconn:
            raw_stats = rconn.execute(
                "SELECT endpoint, COUNT(*) AS batches, SUM(item_count) AS items "
                "FROM raw_dart_responses GROUP BY endpoint"
            ).fetchall()
        print(f"=== DART 원본 DB 현황 (raw_dart.db: {raw_mb:.2f} MB) ===")
        for r in raw_stats:
            print(f"- {r['endpoint']}: {r['batches']:,} 배치 / 원본 {r['items'] or 0:,}건")

    if RAW_SEC_DB_PATH.exists():
        sec_mb = RAW_SEC_DB_PATH.stat().st_size / (1024 * 1024)
        with raw_sec_session() as rconn:
            sec_cnt = rconn.execute("SELECT COUNT(*) FROM raw_sec_companyfacts").fetchone()[0]
        print(f"=== SEC 원본 DB 현황 (raw_sec.db: {sec_mb:.2f} MB) ===")
        print(f"- companyfacts: {sec_cnt:,}개 기업 저장")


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

    p_raw = sub.add_parser(
        "fetch-dart-raw",
        help="Stage 1: Fetch multi-year DART financials & disclosures raw JSON into raw_dart.db",
    )
    p_raw.add_argument("--start-year", type=int, default=2016, help="Start annual report year (default: 2016)")
    p_raw.add_argument("--end-year", type=int, default=2025, help="End annual report year (default: 2025)")
    p_raw.add_argument(
        "--quarter-year",
        type=int,
        default=2026,
        help="Latest year to also fetch 1Q/Half/3Q reports (default: 2026, 0 to skip)",
    )
    p_raw.add_argument(
        "--disc-days",
        type=int,
        default=365,
        help="Days of disclosures to fetch raw (default: 365, 0 to skip)",
    )
    p_raw.add_argument("--no-resume", action="store_true", help="Re-fetch already saved raw batches")

    sub.add_parser(
        "parse-dart-raw",
        help="Stage 2: Parse raw_dart.db into stock.db (0 API calls!)",
    )

    p_fin = sub.add_parser("sync-financials", help="Fetch + parse single DART financial report")
    p_fin.add_argument("--year", type=int, required=True, help="Business year (e.g. 2025)")
    p_fin.add_argument(
        "--reprt",
        default="11011",
        choices=["11011", "11012", "11013", "11014"],
        help="11011=사업, 11012=반기, 11013=1분기, 11014=3분기",
    )
    p_fin.add_argument("--codes", nargs="+", help="Optional list of 6-digit stock codes")

    p_disc = sub.add_parser("sync-disclosures", help="Fetch + parse recent DART disclosures")
    p_disc.add_argument("--days", type=int, default=7, help="Lookback days (default: 7)")

    p_metrics = sub.add_parser(
        "compute-metrics",
        help="Phase 2: Compute daily_metrics (returns, MDD, RSI, CAGR, ROE avg, 10y valuation band)",
    )
    p_metrics.add_argument("--codes", nargs="+", help="Optional list of 6-digit stock codes")

    p_screen = sub.add_parser("screen", help="Run preset stock screeners on daily_metrics")
    p_screen.add_argument(
        "--preset",
        default="growth",
        choices=["growth", "fallen_quality", "undervalued_band"],
        help="growth | fallen_quality | undervalued_band",
    )
    p_screen.add_argument("--country", choices=["KR", "US"], default=None, help="Filter by country (KR or US)")
    p_screen.add_argument("--limit", type=int, default=20, help="Max rows to display")

    p_us_stocks = sub.add_parser("sync-us-stocks", help="Sync US stock master + SEC CIK mapping")
    p_us_stocks.add_argument(
        "--universe",
        default="sp500_ndx100",
        choices=["sp500_ndx100", "all"],
        help="sp500_ndx100 (~520 stocks) or all (NYSE+NASDAQ)",
    )

    p_us_prices = sub.add_parser("backfill-us-prices", help="Resumable 10y US adjusted price backfill (cents)")
    p_us_prices.add_argument("--years", type=int, default=10, help="Years to backfill (default: 10)")
    p_us_prices.add_argument("--tickers", nargs="+", help="Optional list of US tickers (e.g. AAPL NVDA MSFT)")
    p_us_prices.add_argument("--no-resume", action="store_true", help="Force re-fetch completed tickers")
    p_us_prices.add_argument("--delay", type=float, default=None, help="Delay seconds between requests")

    p_us_sync = sub.add_parser("sync-us-prices", help="Incremental daily US adjusted price sync")
    p_us_sync.add_argument("--tickers", nargs="+", help="Optional list of US tickers")
    p_us_sync.add_argument("--days", type=int, default=None, help="Backfill lookback days")
    p_us_sync.add_argument("--full", action="store_true", help="Force full backfill")

    p_sec_raw = sub.add_parser("fetch-sec-raw", help="Stage 1: Fetch SEC EDGAR companyfacts into raw_sec.db")
    p_sec_raw.add_argument("--tickers", nargs="+", help="Optional list of US tickers")
    p_sec_raw.add_argument("--no-resume", action="store_true", help="Re-fetch already saved CIKs")
    p_sec_raw.add_argument("--delay", type=float, default=None, help="Delay seconds (min 0.12s)")

    p_sec_parse = sub.add_parser("parse-sec-raw", help="Stage 2: Parse raw_sec.db into stock.db (0 API calls!)")
    p_sec_parse.add_argument("--min-year", type=int, default=2016, help="Earliest fiscal year (default: 2016)")

    p_export = sub.add_parser("export-web-data", help="Export static JSON files into docs/data/ for GitHub Pages")
    p_export.add_argument("--no-details", action="store_true", help="Skip per-stock detail JSON files")
    p_export.add_argument("--country", choices=["KR", "US"], default=None, help="Only regenerate details for KR or US")

    p_macro = sub.add_parser("sync-macro", help="Sync 10y US/KR rates, VIX, CNN Fear & Greed, FX, SOX, Copper/Gold")
    p_macro.add_argument("--years", type=int, default=10, help="Lookback years (default: 10)")

    args = parser.parse_args()

    if args.command == "init-db":
        init_db()
        init_raw_dart_db()
        print("SQLite DB 초기화 완료 (stock.db + raw_dart.db).")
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
    elif args.command == "fetch-dart-raw":
        init_db()
        init_raw_dart_db()
        pairs = [(y, "11011") for y in range(args.start_year, args.end_year + 1)]
        if args.quarter_year and args.quarter_year > 0:
            pairs.extend(
                [
                    (args.quarter_year, "11013"),  # 1Q
                    (args.quarter_year, "11012"),  # 반기
                    (args.quarter_year, "11014"),  # 3Q
                ]
            )
        fin_res = fetch_dart_financials_raw(pairs, resume=not args.no_resume)
        print(f"재무 원본 수집 완료: {fin_res}")
        if args.disc_days > 0:
            disc_res = fetch_dart_disclosures_raw(days=args.disc_days, resume=not args.no_resume)
            print(f"공시 원본 수집 완료: {disc_res}")
    elif args.command == "parse-dart-raw":
        init_db()
        res = parse_dart_raw()
        print(f"원본 파싱 완료 (API 호출 0건): {res}")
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
    elif args.command == "compute-metrics":
        init_db()
        count = compute_all_metrics(stock_codes=args.codes)
        print(f"지표 계산 완료 (daily_metrics): {count:,}개 종목 갱신")
    elif args.command == "screen":
        init_db()
        rows = screen_stocks(preset=args.preset, limit=args.limit, country=args.country)
        if not rows:
            print(f"[{args.preset}] 조건에 맞는 종목이 없습니다. (먼저 compute-metrics를 실행하세요)")
        else:
            from tabulate import tabulate
            print(f"=== Screener Preset: {args.preset} ({args.country or 'ALL'}, 상위 {len(rows)}개) ===")
            print(tabulate(rows, headers="keys", tablefmt="github"))
    elif args.command == "sync-us-stocks":
        init_db()
        sync_us_stock_list(universe=args.universe)
    elif args.command == "backfill-us-prices":
        init_db()
        res = backfill_us_prices(
            years=args.years,
            tickers=args.tickers,
            resume=not args.no_resume,
            delay=args.delay,
        )
        print(f"미국 주가 백필 결과: {res}")
    elif args.command == "sync-us-prices":
        init_db()
        res = sync_us_prices(tickers=args.tickers, days=args.days, full_backfill=args.full)
        print(f"미국 일일 시세 동기화 완료: {res}")
    elif args.command == "fetch-sec-raw":
        init_db()
        init_raw_sec_db()
        res = fetch_sec_raw(tickers=args.tickers, resume=not args.no_resume, delay=args.delay)
        print(f"SEC 원본 수집 결과: {res}")
    elif args.command == "parse-sec-raw":
        init_db()
        res = parse_sec_raw(min_year=args.min_year)
        print(f"SEC 원본 파싱 완료 (API 호출 0건): {res}")
    elif args.command == "export-web-data":
        init_db()
        res = export_web_data(
            include_details=not args.no_details,
            detail_country=args.country,
        )
        print(f"정적 웹 데이터 내보내기 완료 (docs/data/): {res}")
    elif args.command == "sync-macro":
        init_db()
        sync_macro_indicators(years=args.years)


if __name__ == "__main__":
    main()
