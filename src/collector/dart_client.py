from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import io
import json
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import Iterable

import httpx

from src.config import API_K_DART, DART_BASE_URL, REQUEST_DELAY_SEC
from src.db.connection import db_session
from src.db.raw_dart import init_raw_dart_db, raw_dart_session

RISK_KEYWORDS = [
    "유상증자",
    "전환사채",
    "신주인수권부사채",
    "교환사채",
    "감자결정",
    "감사의견",
    "횡령",
    "배임",
    "상장폐지",
    "관리종목",
    "거래정지",
    "부도",
    "회생절차",
    "파산",
    "영업정지",
    "불성실공시",
    "소송등의제기",
]

POSITIVE_KEYWORDS = [
    "단일판매",
    "공급계약",
    "자기주식취득",
    "자기주식소각",
    "무상증자",
    "현금ㆍ현물배당",
    "특허권",
]

EARNINGS_KEYWORDS = [
    "영업(잠정)실적",
    "매출액또는손익구조",
    "사업보고서",
    "반기보고서",
    "분기보고서",
]

REVENUE_NAMES = {"매출액", "영업수익", "수익(매출액)", "매출"}
OP_NAMES = {"영업이익", "영업이익(손실)"}
NI_NAMES = {"당기순이익", "당기순이익(손실)", "반기순이익", "분기순이익", "당기순이익(손실)지배"}
ASSETS_NAMES = {"자산총계"}
LIAB_NAMES = {"부채총계"}
EQUITY_NAMES = {"자본총계"}
CURRENT_ASSETS_NAMES = {"유동자산"}
CURRENT_LIAB_NAMES = {"유동부채"}
CAPITAL_STOCK_NAMES = {"자본금"}
RETAINED_EARNINGS_NAMES = {"이익잉여금", "이익잉여금(결손금)"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_dart_key(api_key: str | None = None) -> str:
    key = (api_key or API_K_DART).strip()
    if not key:
        raise ValueError(
            "API_K_DART 환경변수가 설정되지 않았습니다. "
            ".env 파일에 OpenDART 인증키를 입력해 주세요."
        )
    return key


def _parse_amount(value: str | None) -> int | None:
    if not value:
        return None
    cleaned = value.strip().replace(",", "")
    if cleaned in ("", "-", "N/A"):
        return None
    try:
        return int(float(cleaned))
    except ValueError:
        return None


def _classify_disclosure(report_nm: str) -> tuple[str, str | None]:
    compact = report_nm.replace(" ", "")
    for kw in RISK_KEYWORDS:
        if kw in compact:
            return "risk", kw
    for kw in POSITIVE_KEYWORDS:
        if kw in compact:
            return "positive", kw
    for kw in EARNINGS_KEYWORDS:
        if kw in compact:
            return "earnings", kw
    return "normal", None


def _chunks(items: list[str], size: int) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _get_json_with_retry(client: httpx.Client, url: str, params: dict, retries: int = 3) -> dict:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(min(8.0, 1.5 * (2 ** (attempt - 1))))
    assert last_err is not None
    raise last_err


def sync_dart_corp_codes(api_key: str | None = None) -> int:
    """Download DART corpCode.xml ZIP and map 8-digit corp_code onto stocks table."""
    key = _require_dart_key(api_key)
    url = f"{DART_BASE_URL}/corpCode.xml"

    with httpx.Client(timeout=60.0) as client:
        resp = client.get(url, params={"crtfc_key": key})
        resp.raise_for_status()

    if not resp.content.startswith(b"PK"):
        raise RuntimeError(f"DART corpCode.xml 응답 오류: {resp.text[:300]}")

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_name = zf.namelist()[0]
        xml_bytes = zf.read(xml_name)

    root = ET.fromstring(xml_bytes)
    pairs: list[tuple[str, str]] = []
    for elem in root.findall("list"):
        stock_code = (elem.findtext("stock_code") or "").strip()
        corp_code = (elem.findtext("corp_code") or "").strip()
        if len(stock_code) == 6 and corp_code:
            pairs.append((corp_code, stock_code))

    now = _now_iso()
    with db_session() as conn:
        conn.executemany(
            "UPDATE stocks SET corp_code = ?, updated_at = ? WHERE stock_code = ?",
            [(corp_code, now, stock_code) for corp_code, stock_code in pairs],
        )
        matched = conn.execute(
            "SELECT COUNT(*) FROM stocks WHERE corp_code IS NOT NULL"
        ).fetchone()[0]

    return int(matched)


def fetch_dart_financials_raw(
    year_reprt_pairs: list[tuple[int, str]],
    stock_codes: list[str] | None = None,
    resume: bool = True,
    api_key: str | None = None,
) -> dict[str, int]:
    """
    Stage 1 (Raw): Fetch fnlttMultiAcnt.json in 100-corp batches and store zlib-compressed JSON in raw_dart.db.
    """
    key = _require_dart_key(api_key)
    init_raw_dart_db()

    with db_session() as conn:
        if stock_codes:
            placeholders = ",".join("?" for _ in stock_codes)
            rows = conn.execute(
                f"SELECT stock_code, corp_code FROM stocks "
                f"WHERE stock_code IN ({placeholders}) AND corp_code IS NOT NULL "
                f"ORDER BY stock_code",
                stock_codes,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT stock_code, corp_code FROM stocks "
                "WHERE is_active = 1 AND corp_code IS NOT NULL "
                "ORDER BY stock_code"
            ).fetchall()

    corp_codes = [r["corp_code"] for r in rows]
    batches = list(_chunks(corp_codes, 100))
    if not batches:
        return {"api_calls": 0, "skipped": 0, "items_saved": 0}

    existing_keys: set[str] = set()
    if resume:
        with raw_dart_session() as rconn:
            existing_keys = {
                r["partition_key"]
                for r in rconn.execute(
                    "SELECT partition_key FROM raw_dart_responses WHERE endpoint = 'fnlttMultiAcnt'"
                ).fetchall()
            }

    url = f"{DART_BASE_URL}/fnlttMultiAcnt.json"
    api_calls = 0
    skipped = 0
    items_saved = 0
    scope_tag = "custom" if stock_codes else "all"

    print(
        f"[RAW FIN] 대상 리포트 {len(year_reprt_pairs)}개 × 배치 {len(batches)}개 "
        f"(총 {len(corp_codes)}개 종목)",
        flush=True,
    )

    with httpx.Client(timeout=30.0) as client:
        for bsns_year, reprt_code in year_reprt_pairs:
            year_items = 0
            year_calls = 0
            for b_idx, batch in enumerate(batches, start=1):
                part_key = f"{scope_tag}_{bsns_year}_{reprt_code}_b{b_idx:03d}"
                if resume and part_key in existing_keys:
                    skipped += 1
                    continue

                payload = _get_json_with_retry(
                    client,
                    url,
                    params={
                        "crtfc_key": key,
                        "corp_code": ",".join(batch),
                        "bsns_year": str(bsns_year),
                        "reprt_code": reprt_code,
                    },
                )
                api_calls += 1
                year_calls += 1
                status = payload.get("status")
                if status not in ("000", "013"):
                    raise RuntimeError(
                        f"DART fnlttMultiAcnt 오류 ({bsns_year}/{reprt_code}, status={status}): "
                        f"{payload.get('message')}"
                    )

                items = payload.get("list", []) if status == "000" else []
                compressed = zlib.compress(
                    json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                    level=6,
                )
                with raw_dart_session() as rconn:
                    rconn.execute(
                        """
                        INSERT INTO raw_dart_responses (
                            endpoint, partition_key, bsns_year, reprt_code,
                            payload_zlib, item_count, fetched_at
                        ) VALUES ('fnlttMultiAcnt', ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(endpoint, partition_key) DO UPDATE SET
                            payload_zlib = excluded.payload_zlib,
                            item_count = excluded.item_count,
                            fetched_at = excluded.fetched_at
                        """,
                        (part_key, bsns_year, reprt_code, compressed, len(items), _now_iso()),
                    )
                year_items += len(items)
                items_saved += len(items)
                time.sleep(REQUEST_DELAY_SEC)

            print(
                f"  - {bsns_year}/{reprt_code} 완료: API {year_calls}회 호출, 원본 항목 {year_items:,}건 저장",
                flush=True,
            )

    return {"api_calls": api_calls, "skipped": skipped, "items_saved": items_saved}


def fetch_dart_disclosures_raw(
    days: int = 365,
    resume: bool = True,
    api_key: str | None = None,
) -> dict[str, int]:
    """
    Stage 1 (Raw): Fetch KOSPI/KOSDAQ disclosures over the past N days in <=90-day windows
    and store zlib-compressed JSON pages in raw_dart.db.
    """
    key = _require_dart_key(api_key)
    init_raw_dart_db()

    today = date.today()
    start_dt = today - timedelta(days=days)
    windows: list[tuple[date, date]] = []
    cur = start_dt
    # Use single-day partitions for short incremental runs (<=14d) to avoid overlapping key accumulation
    step_days = 0 if days <= 14 else 89
    while cur <= today:
        win_end = min(today, cur + timedelta(days=step_days))
        windows.append((cur, win_end))
        cur = win_end + timedelta(days=1)

    existing_keys: set[str] = set()
    if resume:
        with raw_dart_session() as rconn:
            existing_keys = {
                r["partition_key"]
                for r in rconn.execute(
                    "SELECT partition_key FROM raw_dart_responses WHERE endpoint = 'list'"
                ).fetchall()
            }

    url = f"{DART_BASE_URL}/list.json"
    api_calls = 0
    skipped = 0
    items_saved = 0

    print(f"[RAW DISC] 공시 원본 수집 시작 ({start_dt} ~ {today}, {len(windows)}개 구간)", flush=True)

    with httpx.Client(timeout=30.0) as client:
        for w_start, w_end in windows:
            bgn_de = w_start.strftime("%Y%m%d")
            end_de = w_end.strftime("%Y%m%d")
            is_historical = w_end < (today - timedelta(days=3))

            for corp_cls in ("Y", "K"):
                marker_key = f"list_{corp_cls}_{bgn_de}_{end_de}_p001"
                if resume and is_historical and marker_key in existing_keys:
                    skipped += 1
                    continue

                page_no = 1
                while True:
                    payload = _get_json_with_retry(
                        client,
                        url,
                        params={
                            "crtfc_key": key,
                            "bgn_de": bgn_de,
                            "end_de": end_de,
                            "corp_cls": corp_cls,
                            "page_no": page_no,
                            "page_count": 100,
                        },
                    )
                    api_calls += 1
                    status = payload.get("status")
                    if status == "013":
                        break
                    if status != "000":
                        raise RuntimeError(
                            f"DART list.json 오류 ({bgn_de}~{end_de}, status={status}): "
                            f"{payload.get('message')}"
                        )

                    items = payload.get("list", [])
                    part_key = f"list_{corp_cls}_{bgn_de}_{end_de}_p{page_no:03d}"
                    compressed = zlib.compress(
                        json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                        level=6,
                    )
                    with raw_dart_session() as rconn:
                        rconn.execute(
                            """
                            INSERT INTO raw_dart_responses (
                                endpoint, partition_key, bsns_year, reprt_code,
                                payload_zlib, item_count, fetched_at
                            ) VALUES ('list', ?, ?, NULL, ?, ?, ?)
                            ON CONFLICT(endpoint, partition_key) DO UPDATE SET
                                payload_zlib = excluded.payload_zlib,
                                item_count = excluded.item_count,
                                fetched_at = excluded.fetched_at
                            """,
                            (part_key, w_start.year, compressed, len(items), _now_iso()),
                        )
                    items_saved += len(items)

                    total_page = int(payload.get("total_page", 1))
                    if page_no >= total_page:
                        break
                    page_no += 1
                    time.sleep(REQUEST_DELAY_SEC)

            print(
                f"  - {bgn_de}~{end_de} 완료 (누적 API {api_calls}회, 공시 {items_saved:,}건)",
                flush=True,
            )

    return {"api_calls": api_calls, "skipped": skipped, "items_saved": items_saved}


def _extract_financial_records(
    items: list[dict],
    corp_to_stock: dict[str, str],
    bsns_year: int,
    reprt_code: str,
) -> list[tuple]:
    """Parse raw fnlttMultiAcnt items into compact financials rows."""
    aggregated: dict[tuple[str, str], dict[str, int | None]] = {}

    for item in items:
        corp_code = item.get("corp_code")
        stock_code = corp_to_stock.get(corp_code)
        if not stock_code:
            continue
        fs_div = item.get("fs_div", "CFS")
        sj_div = item.get("sj_div", "")
        acct_nm = (item.get("account_nm") or "").strip()
        cur_val = _parse_amount(item.get("thstrm_amount"))
        prev_val = _parse_amount(item.get("frmtrm_amount"))

        bucket = aggregated.setdefault(
            (stock_code, fs_div),
            {
                "revenue": None,
                "prev_revenue": None,
                "operating_profit": None,
                "prev_op": None,
                "net_income": None,
                "total_assets": None,
                "total_liabilities": None,
                "total_equity": None,
                "current_assets": None,
                "current_liabilities": None,
                "capital_stock": None,
                "retained_earnings": None,
            },
        )

        if sj_div == "IS":
            if acct_nm in REVENUE_NAMES and bucket["revenue"] is None:
                bucket["revenue"] = cur_val
                bucket["prev_revenue"] = prev_val
            elif acct_nm in OP_NAMES and bucket["operating_profit"] is None:
                bucket["operating_profit"] = cur_val
                bucket["prev_op"] = prev_val
            elif acct_nm in NI_NAMES and bucket["net_income"] is None:
                bucket["net_income"] = cur_val
        elif sj_div == "BS":
            if acct_nm in ASSETS_NAMES and bucket["total_assets"] is None:
                bucket["total_assets"] = cur_val
            elif acct_nm in LIAB_NAMES and bucket["total_liabilities"] is None:
                bucket["total_liabilities"] = cur_val
            elif acct_nm in EQUITY_NAMES and bucket["total_equity"] is None:
                bucket["total_equity"] = cur_val
            elif acct_nm in CURRENT_ASSETS_NAMES and bucket["current_assets"] is None:
                bucket["current_assets"] = cur_val
            elif acct_nm in CURRENT_LIAB_NAMES and bucket["current_liabilities"] is None:
                bucket["current_liabilities"] = cur_val
            elif acct_nm in CAPITAL_STOCK_NAMES and bucket["capital_stock"] is None:
                bucket["capital_stock"] = cur_val
            elif acct_nm in RETAINED_EARNINGS_NAMES and bucket["retained_earnings"] is None:
                bucket["retained_earnings"] = cur_val

    now = _now_iso()
    records: list[tuple] = []
    for (stock_code, fs_div), m in aggregated.items():
        rev = m["revenue"]
        prev_rev = m["prev_revenue"]
        op = m["operating_profit"]
        prev_op = m["prev_op"]
        ni = m["net_income"]
        assets = m["total_assets"]
        liab = m["total_liabilities"]
        eq = m["total_equity"]
        cur_assets = m["current_assets"]
        cur_liab = m["current_liabilities"]
        cap_stock = m["capital_stock"]
        ret_earn = m["retained_earnings"]

        roe = round((ni / eq) * 100, 2) if (ni is not None and eq and eq > 0) else None
        roa = round((ni / assets) * 100, 2) if (ni is not None and assets and assets > 0) else None
        op_margin = round((op / rev) * 100, 2) if (op is not None and rev and rev > 0) else None
        debt_ratio = round((liab / eq) * 100, 2) if (liab is not None and eq and eq > 0) else None
        current_ratio = (
            round((cur_assets / cur_liab) * 100, 2)
            if (cur_assets is not None and cur_liab and cur_liab > 0)
            else None
        )
        capital_impaired = (
            1 if (eq is not None and cap_stock is not None and cap_stock > 0 and eq < cap_stock) else 0
        )
        rev_yoy = (
            round(((rev - prev_rev) / abs(prev_rev)) * 100, 2)
            if (rev is not None and prev_rev and prev_rev != 0)
            else None
        )
        op_yoy = (
            round(((op - prev_op) / abs(prev_op)) * 100, 2)
            if (op is not None and prev_op and prev_op != 0)
            else None
        )

        records.append(
            (
                stock_code,
                bsns_year,
                reprt_code,
                fs_div,
                rev,
                op,
                ni,
                assets,
                liab,
                eq,
                cur_assets,
                cur_liab,
                cap_stock,
                ret_earn,
                roe,
                roa,
                op_margin,
                debt_ratio,
                current_ratio,
                capital_impaired,
                rev_yoy,
                op_yoy,
                now,
            )
        )
    return records


def _upsert_financial_records(conn, records: list[tuple]) -> None:
    conn.executemany(
        """
        INSERT INTO financials (
            stock_code, bsns_year, reprt_code, fs_div,
            revenue, operating_profit, net_income,
            total_assets, total_liabilities, total_equity,
            current_assets, current_liabilities, capital_stock, retained_earnings,
            roe, roa, operating_margin, debt_ratio, current_ratio, capital_impaired,
            revenue_yoy, op_yoy, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(stock_code, bsns_year, reprt_code, fs_div) DO UPDATE SET
            revenue = excluded.revenue,
            operating_profit = excluded.operating_profit,
            net_income = excluded.net_income,
            total_assets = excluded.total_assets,
            total_liabilities = excluded.total_liabilities,
            total_equity = excluded.total_equity,
            current_assets = excluded.current_assets,
            current_liabilities = excluded.current_liabilities,
            capital_stock = excluded.capital_stock,
            retained_earnings = excluded.retained_earnings,
            roe = excluded.roe,
            roa = excluded.roa,
            operating_margin = excluded.operating_margin,
            debt_ratio = excluded.debt_ratio,
            current_ratio = excluded.current_ratio,
            capital_impaired = excluded.capital_impaired,
            revenue_yoy = excluded.revenue_yoy,
            op_yoy = excluded.op_yoy,
            updated_at = excluded.updated_at
        """,
        records,
    )


def parse_dart_raw(
    include_financials: bool = True,
    include_disclosures: bool = True,
) -> dict[str, int]:
    """
    Stage 2 (Parse): Read compressed JSON payloads from raw_dart.db (0 API calls!)
    and populate financials & disclosures tables in stock.db.
    """
    init_raw_dart_db()

    with db_session() as conn:
        corp_to_stock = {
            r["corp_code"]: r["stock_code"]
            for r in conn.execute(
                "SELECT corp_code, stock_code FROM stocks WHERE corp_code IS NOT NULL"
            ).fetchall()
        }

    fin_upserted = 0
    disc_upserted = 0

    fin_rows = []
    disc_rows = []
    with raw_dart_session() as rconn:
        if include_financials:
            fin_rows = rconn.execute(
                """
                SELECT bsns_year, reprt_code, payload_zlib
                FROM raw_dart_responses
                WHERE endpoint = 'fnlttMultiAcnt'
                ORDER BY bsns_year, reprt_code, partition_key
                """
            ).fetchall()

        if include_disclosures:
            disc_rows = rconn.execute(
                """
                SELECT payload_zlib
                FROM raw_dart_responses
                WHERE endpoint = 'list'
                ORDER BY partition_key
                """
            ).fetchall()

    # Group financials by (bsns_year, reprt_code) so batches parse cleanly
    grouped_items: dict[tuple[int, str], list[dict]] = {}
    for row in fin_rows:
        key = (int(row["bsns_year"]), str(row["reprt_code"]))
        items = json.loads(zlib.decompress(row["payload_zlib"]).decode("utf-8"))
        if items:
            grouped_items.setdefault(key, []).extend(items)

    with db_session() as conn:
        for (bsns_year, reprt_code), items in grouped_items.items():
            records = _extract_financial_records(items, corp_to_stock, bsns_year, reprt_code)
            if records:
                _upsert_financial_records(conn, records)
                fin_upserted += len(records)

        disc_batch: list[tuple] = []
        for row in disc_rows:
            items = json.loads(zlib.decompress(row["payload_zlib"]).decode("utf-8"))
            for item in items:
                rcept_no = item.get("rcept_no")
                if not rcept_no:
                    continue
                report_nm = (item.get("report_nm") or "").strip()
                rcept_dt_raw = (item.get("rcept_dt") or "").strip()
                rcept_dt = (
                    f"{rcept_dt_raw[:4]}-{rcept_dt_raw[4:6]}-{rcept_dt_raw[6:8]}"
                    if len(rcept_dt_raw) == 8
                    else rcept_dt_raw
                )
                tag, tag_reason = _classify_disclosure(report_nm)
                stock_code = (item.get("stock_code") or "").strip() or None
                disc_batch.append(
                    (
                        rcept_no,
                        item.get("corp_code", ""),
                        stock_code,
                        item.get("corp_name", ""),
                        report_nm,
                        rcept_dt,
                        item.get("flr_nm", ""),
                        tag,
                        tag_reason,
                    )
                )

            if len(disc_batch) >= 5000:
                conn.executemany(
                    """
                    INSERT INTO disclosures (
                        rcept_no, corp_code, stock_code, corp_name,
                        report_nm, rcept_dt, flr_nm, tag, tag_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(rcept_no) DO UPDATE SET
                        tag = excluded.tag,
                        tag_reason = excluded.tag_reason
                    """,
                    disc_batch,
                )
                disc_upserted += len(disc_batch)
                disc_batch.clear()

        if disc_batch:
            conn.executemany(
                """
                INSERT INTO disclosures (
                    rcept_no, corp_code, stock_code, corp_name,
                    report_nm, rcept_dt, flr_nm, tag, tag_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rcept_no) DO UPDATE SET
                    tag = excluded.tag,
                    tag_reason = excluded.tag_reason
                """,
                disc_batch,
            )
            disc_upserted += len(disc_batch)

    return {"financials_upserted": fin_upserted, "disclosures_upserted": disc_upserted}


def sync_financials(
    bsns_year: int,
    reprt_code: str = "11011",
    stock_codes: list[str] | None = None,
    api_key: str | None = None,
) -> int:
    """Convenience wrapper: fetch raw for 1 report + parse financials into stock.db."""
    fetch_dart_financials_raw(
        [(bsns_year, reprt_code)],
        stock_codes=stock_codes,
        resume=False,
        api_key=api_key,
    )
    res = parse_dart_raw(include_financials=True, include_disclosures=False)
    return res["financials_upserted"]


def sync_disclosures(
    bgn_de: str,
    end_de: str,
    api_key: str | None = None,
) -> int:
    """Convenience wrapper: fetch recent disclosures raw + parse disclosures only into stock.db."""
    d1 = datetime.strptime(bgn_de, "%Y%m%d").date()
    d2 = datetime.strptime(end_de, "%Y%m%d").date()
    days = max(1, (d2 - d1).days)
    fetch_dart_disclosures_raw(days=days, resume=False, api_key=api_key)
    res = parse_dart_raw(include_financials=False, include_disclosures=True)
    return res["disclosures_upserted"]
