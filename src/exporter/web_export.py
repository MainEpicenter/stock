from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from src.config import BASE_DIR
from src.db.connection import db_session

DEFAULT_WEB_DATA_DIR = BASE_DIR / "docs" / "data"


def _fmt_date_iso(d_int: int) -> str:
    s = str(d_int)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _compress_prices_for_chart(rows: list[Any], divisor: float) -> list[dict[str, Any]]:
    """
    Keep last 260 trading days (~1 year) as daily candles,
    and compress older history (years 2..10) into weekly candles to keep JSON tiny (~6KB/stock).
    """
    if not rows:
        return []

    cutoff_idx = max(0, len(rows) - 260)
    older = rows[:cutoff_idx]
    recent = rows[cutoff_idx:]

    candles: list[dict[str, Any]] = []

    # Aggregate older rows by ISO year-week
    week_bucket: dict[str, Any] | None = None
    cur_week_key: tuple[int, int] | None = None
    for r in older:
        d_int = int(r["trade_date"])
        dt = datetime(d_int // 10000, (d_int // 100) % 100, d_int % 100)
        iso = dt.isocalendar()
        wkey = (iso[0], iso[1])
        o = round((r["open"] or r["close"]) / divisor, 2)
        h = round((r["high"] or r["close"]) / divisor, 2)
        l = round((r["low"] or r["close"]) / divisor, 2)
        c = round(r["close"] / divisor, 2)
        v = int(r["volume"] or 0)

        if wkey != cur_week_key:
            if week_bucket is not None:
                candles.append(week_bucket)
            cur_week_key = wkey
            week_bucket = {
                "t": _fmt_date_iso(d_int),
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "v": v,
            }
        else:
            assert week_bucket is not None
            week_bucket["t"] = _fmt_date_iso(d_int)
            week_bucket["h"] = max(week_bucket["h"], h)
            week_bucket["l"] = min(week_bucket["l"], l)
            week_bucket["c"] = c
            week_bucket["v"] += v

    if week_bucket is not None:
        candles.append(week_bucket)

    for r in recent:
        d_int = int(r["trade_date"])
        candles.append(
            {
                "t": _fmt_date_iso(d_int),
                "o": round((r["open"] or r["close"]) / divisor, 2),
                "h": round((r["high"] or r["close"]) / divisor, 2),
                "l": round((r["low"] or r["close"]) / divisor, 2),
                "c": round(r["close"] / divisor, 2),
                "v": int(r["volume"] or 0),
            }
        )

    return candles


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def export_web_data(
    out_dir: Path | None = None,
    include_details: bool = True,
) -> dict[str, int]:
    """
    Export static JSON datasets into docs/data/ for GitHub Pages hosting.
    - summary.json: market breadth, sector performance, update timestamp
    - stocks_kr.json / stocks_us.json: full daily_metrics for instant client-side screening
    - details/{stock_code}.json: 10y chart candles + 10y financials + recent disclosures
    """
    target_dir = out_dir or DEFAULT_WEB_DATA_DIR
    details_dir = target_dir / "details"
    target_dir.mkdir(parents=True, exist_ok=True)

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT s.stock_id, s.stock_code, s.country, s.currency, s.name, s.market,
                   s.sector, s.is_financial,
                   m.as_of_date, m.close, m.market_cap,
                   m.ret_1d, m.ret_1w, m.ret_1m, m.ret_3m, m.ret_1y,
                   m.mdd_52w, m.mdd_3y, m.ma20, m.ma60, m.ma120,
                   m.disp_20, m.disp_60, m.rsi_14, m.vol_ratio_20d,
                   m.latest_bsns_year, m.latest_roe, m.latest_roa, m.latest_op_margin,
                   m.latest_debt_ratio, m.latest_current_ratio,
                   m.latest_rev_yoy, m.latest_op_yoy, m.capital_impaired,
                   m.retained_earnings_ratio, m.roe_3y_avg, m.roe_5y_avg,
                   m.rev_cagr_3y, m.op_cagr_3y, m.rev_cagr_5y, m.op_margin_chg_3y,
                   m.consec_profit_years, m.consec_rev_growth_years,
                   m.per, m.pbr, m.psr, m.peg, m.pbr_10y_pct, m.per_10y_pct,
                   m.risk_disclosure_30d, m.risk_disclosure_90d, m.positive_disclosure_30d
            FROM daily_metrics m
            JOIN stocks s ON s.stock_code = m.stock_code
            WHERE s.is_active = 1
            ORDER BY COALESCE(m.market_cap, 0) DESC
            """
        ).fetchall()

        by_country: dict[str, list[dict[str, Any]]] = {"KR": [], "US": []}
        stock_id_meta: list[tuple[int, str, str]] = []

        for r in rows:
            country = r["country"] or "KR"
            currency = r["currency"] or "KRW"
            div = 100.0 if currency == "USD" else 1.0
            price_val = round(r["close"] / div, 2) if r["close"] is not None else None

            item = {
                "c": r["stock_code"],
                "n": r["name"],
                "mk": r["market"],
                "sec": r["sector"] or "",
                "fin": int(r["is_financial"] or 0),
                "cur": currency,
                "dt": _fmt_date_iso(int(r["as_of_date"])),
                "p": price_val,
                "mc": r["market_cap"],
                "r1d": r["ret_1d"],
                "r1w": r["ret_1w"],
                "r1m": r["ret_1m"],
                "r3m": r["ret_3m"],
                "r1y": r["ret_1y"],
                "mdd": r["mdd_52w"],
                "mdd3": r["mdd_3y"],
                "d20": r["disp_20"],
                "d60": r["disp_60"],
                "rsi": r["rsi_14"],
                "vr": r["vol_ratio_20d"],
                "fy": r["latest_bsns_year"],
                "roe": r["latest_roe"],
                "roa": r["latest_roa"],
                "opm": r["latest_op_margin"],
                "dr": r["latest_debt_ratio"],
                "cr": r["latest_current_ratio"],
                "ryoy": r["latest_rev_yoy"],
                "oyoy": r["latest_op_yoy"],
                "imp": int(r["capital_impaired"] or 0),
                "rer": r["retained_earnings_ratio"],
                "roe3": r["roe_3y_avg"],
                "roe5": r["roe_5y_avg"],
                "rc3": r["rev_cagr_3y"],
                "oc3": r["op_cagr_3y"],
                "rc5": r["rev_cagr_5y"],
                "omc": r["op_margin_chg_3y"],
                "cpy": int(r["consec_profit_years"] or 0),
                "cgy": int(r["consec_rev_growth_years"] or 0),
                "per": r["per"],
                "pbr": r["pbr"],
                "psr": r["psr"],
                "peg": r["peg"],
                "pbrp": r["pbr_10y_pct"],
                "perp": r["per_10y_pct"],
                "rk30": int(r["risk_disclosure_30d"] or 0),
                "rk90": int(r["risk_disclosure_90d"] or 0),
                "ps30": int(r["positive_disclosure_30d"] or 0),
            }
            by_country.setdefault(country, []).append(item)
            stock_id_meta.append((int(r["stock_id"]), r["stock_code"], currency))

        # Build summary per country
        summary: dict[str, Any] = {"generated_at": generated_at, "countries": {}}
        for country_key in ("KR", "US"):
            items = by_country.get(country_key, [])
            adv = sum(1 for x in items if (x["r1d"] or 0) > 0)
            dec = sum(1 for x in items if (x["r1d"] or 0) < 0)
            r1d_vals = [x["r1d"] for x in items if x["r1d"] is not None]
            r1m_vals = [x["r1m"] for x in items if x["r1m"] is not None]
            latest_dt = max((x["dt"] for x in items), default="-")

            # Sector averages (top sectors by count >= 5)
            sec_buckets: dict[str, list[float]] = {}
            for x in items:
                if x["sec"] and x["r1m"] is not None:
                    sec_buckets.setdefault(x["sec"], []).append(x["r1m"])
            sectors = [
                {
                    "sector": sec,
                    "count": len(vals),
                    "avg_1m": round(sum(vals) / len(vals), 2),
                }
                for sec, vals in sec_buckets.items()
                if len(vals) >= 5
            ]
            sectors.sort(key=lambda s: s["avg_1m"], reverse=True)

            summary["countries"][country_key] = {
                "count": len(items),
                "as_of_date": latest_dt,
                "advancers": adv,
                "decliners": dec,
                "avg_1d": round(sum(r1d_vals) / len(r1d_vals), 2) if r1d_vals else None,
                "avg_1m": round(sum(r1m_vals) / len(r1m_vals), 2) if r1m_vals else None,
                "top_sectors": sectors[:6],
                "bottom_sectors": sectors[-6:][::-1] if len(sectors) >= 6 else [],
            }

        _write_json(target_dir / "summary.json", summary)
        _write_json(target_dir / "stocks_kr.json", by_country.get("KR", []))
        _write_json(target_dir / "stocks_us.json", by_country.get("US", []))

        details_exported = 0
        if include_details:
            details_dir.mkdir(parents=True, exist_ok=True)

            # Preload annual financials by stock_code
            fin_map: dict[str, list[dict[str, Any]]] = {}
            for fr in conn.execute(
                """
                SELECT stock_code, bsns_year, fs_div, revenue, operating_profit, net_income,
                       total_assets, total_equity, operating_cash_flow,
                       roe, roa, operating_margin, debt_ratio, current_ratio,
                       revenue_yoy, op_yoy
                FROM financials
                WHERE reprt_code = '11011'
                ORDER BY stock_code, bsns_year ASC
                """
            ).fetchall():
                fin_map.setdefault(fr["stock_code"], []).append(dict(fr))

            # Preload recent disclosures by stock_code
            disc_map: dict[str, list[dict[str, Any]]] = {}
            for dr in conn.execute(
                """
                SELECT stock_code, rcept_no, rcept_dt, report_nm, tag, tag_reason
                FROM disclosures
                WHERE stock_code IS NOT NULL
                ORDER BY rcept_dt DESC
                """
            ).fetchall():
                bucket = disc_map.setdefault(dr["stock_code"], [])
                if len(bucket) < 20:
                    bucket.append(
                        {
                            "no": dr["rcept_no"],
                            "dt": dr["rcept_dt"],
                            "nm": dr["report_nm"],
                            "tag": dr["tag"],
                            "rsn": dr["tag_reason"],
                        }
                    )

            for stock_id, code, currency in stock_id_meta:
                div = 100.0 if currency == "USD" else 1.0
                price_rows = conn.execute(
                    """
                    SELECT trade_date, open, high, low, close, volume
                    FROM daily_prices
                    WHERE stock_id = ?
                    ORDER BY trade_date ASC
                    """,
                    (stock_id,),
                ).fetchall()

                candles = _compress_prices_for_chart(price_rows, div)

                # Deduplicate CFS over OFS per year
                by_year: dict[int, dict[str, Any]] = {}
                for fr in fin_map.get(code, []):
                    y = int(fr["bsns_year"])
                    if y not in by_year or (by_year[y]["fs_div"] != "CFS" and fr["fs_div"] == "CFS"):
                        by_year[y] = fr

                fins = [
                    {
                        "y": y,
                        "rev": by_year[y]["revenue"],
                        "op": by_year[y]["operating_profit"],
                        "ni": by_year[y]["net_income"],
                        "eq": by_year[y]["total_equity"],
                        "ocf": by_year[y]["operating_cash_flow"],
                        "roe": by_year[y]["roe"],
                        "opm": by_year[y]["operating_margin"],
                        "dr": by_year[y]["debt_ratio"],
                        "cr": by_year[y]["current_ratio"],
                        "ryoy": by_year[y]["revenue_yoy"],
                        "oyoy": by_year[y]["op_yoy"],
                    }
                    for y in sorted(by_year.keys())
                ]

                _write_json(
                    details_dir / f"{code}.json",
                    {
                        "code": code,
                        "cur": currency,
                        "prices": candles,
                        "financials": fins,
                        "disclosures": disc_map.get(code, []),
                    },
                )
                details_exported += 1

    return {
        "kr_stocks": len(by_country.get("KR", [])),
        "us_stocks": len(by_country.get("US", [])),
        "details_exported": details_exported,
    }
