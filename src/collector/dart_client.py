from __future__ import annotations

from datetime import datetime, timezone
import io
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Iterable

import httpx

from src.config import API_K_DART, DART_BASE_URL, REQUEST_DELAY_SEC
from src.db.connection import db_session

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


def sync_financials(
    bsns_year: int,
    reprt_code: str = "11011",
    stock_codes: list[str] | None = None,
    api_key: str | None = None,
) -> int:
    """Batch-fetch key financial accounts (up to 100 corps per request) via fnlttMultiAcnt.json."""
    key = _require_dart_key(api_key)

    with db_session() as conn:
        if stock_codes:
            placeholders = ",".join("?" for _ in stock_codes)
            rows = conn.execute(
                f"SELECT stock_code, corp_code FROM stocks "
                f"WHERE stock_code IN ({placeholders}) AND corp_code IS NOT NULL",
                stock_codes,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT stock_code, corp_code FROM stocks "
                "WHERE is_active = 1 AND corp_code IS NOT NULL"
            ).fetchall()

    corp_to_stock = {r["corp_code"]: r["stock_code"] for r in rows}
    corp_codes = list(corp_to_stock.keys())
    if not corp_codes:
        return 0

    url = f"{DART_BASE_URL}/fnlttMultiAcnt.json"
    # Keyed by (stock_code, fs_div) -> metrics dict
    aggregated: dict[tuple[str, str], dict[str, int | None]] = {}

    with httpx.Client(timeout=30.0) as client:
        for batch in _chunks(corp_codes, 100):
            resp = client.get(
                url,
                params={
                    "crtfc_key": key,
                    "corp_code": ",".join(batch),
                    "bsns_year": str(bsns_year),
                    "reprt_code": reprt_code,
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            status = payload.get("status")
            if status == "013":
                # 조회된 데이터 없음 (해당 연도/분기 미공시)
                time.sleep(REQUEST_DELAY_SEC)
                continue
            if status != "000":
                raise RuntimeError(
                    f"DART fnlttMultiAcnt 오류 (status={status}): {payload.get('message')}"
                )

            for item in payload.get("list", []):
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

            time.sleep(REQUEST_DELAY_SEC)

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

        roe = round((ni / eq) * 100, 2) if (ni is not None and eq and eq > 0) else None
        op_margin = round((op / rev) * 100, 2) if (op is not None and rev and rev > 0) else None
        debt_ratio = round((liab / eq) * 100, 2) if (liab is not None and eq and eq > 0) else None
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
                roe,
                op_margin,
                debt_ratio,
                rev_yoy,
                op_yoy,
                now,
            )
        )

    if records:
        with db_session() as conn:
            conn.executemany(
                """
                INSERT INTO financials (
                    stock_code, bsns_year, reprt_code, fs_div,
                    revenue, operating_profit, net_income,
                    total_assets, total_liabilities, total_equity,
                    roe, operating_margin, debt_ratio, revenue_yoy, op_yoy,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(stock_code, bsns_year, reprt_code, fs_div) DO UPDATE SET
                    revenue = excluded.revenue,
                    operating_profit = excluded.operating_profit,
                    net_income = excluded.net_income,
                    total_assets = excluded.total_assets,
                    total_liabilities = excluded.total_liabilities,
                    total_equity = excluded.total_equity,
                    roe = excluded.roe,
                    operating_margin = excluded.operating_margin,
                    debt_ratio = excluded.debt_ratio,
                    revenue_yoy = excluded.revenue_yoy,
                    op_yoy = excluded.op_yoy,
                    updated_at = excluded.updated_at
                """,
                records,
            )

    return len(records)


def sync_disclosures(
    bgn_de: str,
    end_de: str,
    api_key: str | None = None,
) -> int:
    """Fetch KOSPI/KOSDAQ disclosures in [bgn_de, end_de] (YYYYMMDD) and auto-tag them."""
    key = _require_dart_key(api_key)
    url = f"{DART_BASE_URL}/list.json"

    records: list[tuple] = []
    with httpx.Client(timeout=30.0) as client:
        for corp_cls in ("Y", "K"):  # Y=KOSPI, K=KOSDAQ
            page_no = 1
            while True:
                resp = client.get(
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
                resp.raise_for_status()
                payload = resp.json()
                status = payload.get("status")
                if status == "013":
                    break
                if status != "000":
                    raise RuntimeError(
                        f"DART list.json 오류 (status={status}): {payload.get('message')}"
                    )

                for item in payload.get("list", []):
                    rcept_no = item.get("rcept_no")
                    report_nm = (item.get("report_nm") or "").strip()
                    rcept_dt_raw = (item.get("rcept_dt") or "").strip()
                    rcept_dt = (
                        f"{rcept_dt_raw[:4]}-{rcept_dt_raw[4:6]}-{rcept_dt_raw[6:8]}"
                        if len(rcept_dt_raw) == 8
                        else rcept_dt_raw
                    )
                    tag, tag_reason = _classify_disclosure(report_nm)
                    stock_code = (item.get("stock_code") or "").strip() or None
                    records.append(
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

                total_page = int(payload.get("total_page", 1))
                if page_no >= total_page:
                    break
                page_no += 1
                time.sleep(REQUEST_DELAY_SEC)

    if records:
        with db_session() as conn:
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
                records,
            )

    return len(records)
