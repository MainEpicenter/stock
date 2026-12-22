from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from statistics import median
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
            week_bucket = {"t": _fmt_date_iso(d_int), "o": o, "h": h, "l": l, "c": c, "v": v}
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


def _compress_macro_series(points: list[tuple[str, float]]) -> list[dict[str, Any]]:
    """Keep last 260 points daily and downsample older points weekly so macro.json stays ~150KB."""
    if len(points) <= 300:
        return [{"t": d, "v": round(v, 3)} for d, v in points]

    older = points[:-260]
    recent = points[-260:]
    out: list[dict[str, Any]] = []
    last_wk: tuple[int, int] | None = None
    wk_item: dict[str, Any] | None = None
    for d, v in older:
        try:
            dt = datetime.strptime(d, "%Y-%m-%d")
            wk = (dt.isocalendar()[0], dt.isocalendar()[1])
        except ValueError:
            continue
        if wk != last_wk:
            if wk_item is not None:
                out.append(wk_item)
            last_wk = wk
        wk_item = {"t": d, "v": round(v, 3)}
    if wk_item is not None:
        out.append(wk_item)

    for d, v in recent:
        out.append({"t": d, "v": round(v, 3)})
    return out


def _macro_card_stats(points: list[tuple[str, float]]) -> dict[str, Any] | None:
    if not points:
        return None
    lat_d, lat_v = points[-1]
    prev_1d = points[-2][1] if len(points) >= 2 else None
    # ~21 trading days or 1 month back
    prev_1m = points[-22][1] if len(points) >= 22 else (points[0][1] if len(points) >= 2 else None)
    return {
        "date": lat_d,
        "value": round(lat_v, 2),
        "chg_1d": round(lat_v - prev_1d, 2) if prev_1d is not None else None,
        "chg_1m": round(lat_v - prev_1m, 2) if prev_1m is not None else None,
        "pct_1d": round(((lat_v - prev_1d) / prev_1d) * 100.0, 2) if (prev_1d and prev_1d != 0) else None,
        "pct_1m": round(((lat_v - prev_1m) / prev_1m) * 100.0, 2) if (prev_1m and prev_1m != 0) else None,
    }


def _export_macro_json(conn, target_dir: Path, generated_at: str) -> None:
    by_sid: dict[str, list[tuple[str, float]]] = {}
    for r in conn.execute(
        "SELECT series_id, obs_date, value FROM macro_series ORDER BY series_id, obs_date ASC"
    ).fetchall():
        by_sid.setdefault(r["series_id"], []).append((r["obs_date"], float(r["value"])))

    # Compute KR - US spread fallback only if not already stored in macro_series
    if "KR_US_SPREAD" not in by_sid:
        kr_rate_m = {d[:7]: v for d, v in by_sid.get("KR_BASE_RATE", [])}
        us_rate_m = {d[:7]: v for d, v in by_sid.get("US_FED_RATE", [])}
        spread_pts: list[tuple[str, float]] = []
        for ym in sorted(set(kr_rate_m) & set(us_rate_m)):
            spread_pts.append((f"{ym}-01", round(kr_rate_m[ym] - us_rate_m[ym], 2)))
        if spread_pts:
            by_sid["KR_US_SPREAD"] = spread_pts

    cards = {sid: _macro_card_stats(pts) for sid, pts in by_sid.items()}
    series = {sid: _compress_macro_series(pts) for sid, pts in by_sid.items()}

    _write_json(
        target_dir / "macro.json",
        {"generated_at": generated_at, "cards": cards, "series": series},
    )


def _compute_true_adr_20d(conn, country: str) -> float | None:
    """
    Compute classic 20-trading-day ADR:
    (sum of daily advancing stocks over last 20 trading days / sum of declining stocks) * 100.
    Uses a tight 45-calendar-day cutoff (~6x faster than 1y scan on Raspberry Pi).
    """
    max_row = conn.execute("SELECT MAX(as_of_date) AS mx FROM daily_metrics").fetchone()
    if not max_row or not max_row["mx"]:
        return None
    mx = int(max_row["mx"])
    mx_dt = datetime(mx // 10000, (mx // 100) % 100, mx % 100)
    cut_dt = mx_dt - timedelta(days=45)
    cutoff_int = cut_dt.year * 10000 + cut_dt.month * 100 + cut_dt.day

    rows = conn.execute(
        """
        WITH ranked AS (
            SELECT dp.stock_id, dp.trade_date, dp.close,
                   LAG(dp.close) OVER (PARTITION BY dp.stock_id ORDER BY dp.trade_date) AS prev_close,
                   ROW_NUMBER() OVER (PARTITION BY dp.stock_id ORDER BY dp.trade_date DESC) AS rn
            FROM daily_prices dp
            JOIN stocks s ON s.stock_id = dp.stock_id
            WHERE s.country = ? AND s.is_active = 1
              AND dp.trade_date >= ?
        )
        SELECT
            SUM(CASE WHEN prev_close IS NOT NULL AND close > prev_close THEN 1 ELSE 0 END) AS adv,
            SUM(CASE WHEN prev_close IS NOT NULL AND close < prev_close THEN 1 ELSE 0 END) AS dec
        FROM ranked
        WHERE rn <= 20
        """,
        (country, cutoff_int),
    ).fetchone()
    if not rows or not rows["dec"]:
        return None
    return round((rows["adv"] / rows["dec"]) * 100.0, 1)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def export_web_data(
    out_dir: Path | None = None,
    include_details: bool = True,
    detail_country: str | None = None,
) -> dict[str, int]:
    """
    Export static JSON datasets into docs/data/ for GitHub Pages hosting.
    - summary.json: market breadth, internals (ADR/MA60/52w H-L/median PBR), full sector table
    - macro.json: US/KR rates, VIX, CNN Fear & Greed, USD/KRW, HY Spread, SOX, Copper/Gold
    - stocks_kr.json / stocks_us.json: full daily_metrics for instant client-side screening
    - details/{stock_code}.json: 10y chart candles + 10y financials + recent disclosures
    """
    target_dir = out_dir or DEFAULT_WEB_DATA_DIR
    details_dir = target_dir / "details"
    target_dir.mkdir(parents=True, exist_ok=True)

    kst = timezone(timedelta(hours=9))
    generated_at = datetime.now(kst).strftime("%Y-%m-%d %H:%M KST")

    with db_session() as conn:
        _export_macro_json(conn, target_dir, generated_at)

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
                   m.rs_rating, m.bb_pct_b, m.sector_per_discount,
                   m.risk_disclosure_30d, m.risk_disclosure_90d, m.positive_disclosure_30d
            FROM daily_metrics m
            JOIN stocks s ON s.stock_code = m.stock_code
            WHERE s.is_active = 1
            ORDER BY COALESCE(m.market_cap, 0) DESC
            """
        ).fetchall()

        # Preload latest OCF and turnaround (prev_op <= 0 and latest_op > 0) for all stocks
        annual_fin_by_code: dict[str, dict[int, dict[str, Any]]] = {}
        for fr in conn.execute(
            """
            SELECT stock_code, bsns_year, fs_div, operating_profit, operating_cash_flow
            FROM financials
            WHERE reprt_code = '11011'
            ORDER BY stock_code, bsns_year ASC
            """
        ).fetchall():
            code_k = fr["stock_code"]
            y_k = int(fr["bsns_year"])
            y_map = annual_fin_by_code.setdefault(code_k, {})
            if y_k not in y_map or (y_map[y_k]["fs_div"] != "CFS" and fr["fs_div"] == "CFS"):
                y_map[y_k] = dict(fr)

        ocf_turn_map: dict[str, tuple[int | None, int]] = {}
        for code_k, y_map in annual_fin_by_code.items():
            ys = sorted(y_map.keys())
            if not ys:
                continue
            lat_f = y_map[ys[-1]]
            lat_ocf = lat_f.get("operating_cash_flow")
            turn = 0
            if len(ys) >= 2:
                prev_f = y_map[ys[-2]]
                lat_op = lat_f.get("operating_profit")
                prev_op = prev_f.get("operating_profit")
                if lat_op is not None and prev_op is not None and lat_op > 0 and prev_op <= 0:
                    turn = 1
            ocf_turn_map[code_k] = (lat_ocf, turn)

        by_country: dict[str, list[dict[str, Any]]] = {"KR": [], "US": []}
        stock_id_meta: list[tuple[int, str, str]] = []

        for r in rows:
            country = r["country"] or "KR"
            currency = r["currency"] or "KRW"
            div = 100.0 if currency == "USD" else 1.0
            price_val = round(r["close"] / div, 2) if r["close"] is not None else None
            lat_ocf, is_turn = ocf_turn_map.get(r["stock_code"], (None, 0))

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
                "rs": r["rs_rating"],
                "bb": r["bb_pct_b"],
                "spd": r["sector_per_discount"],
                "ocf": lat_ocf,
                "turn": is_turn,
                "rk30": int(r["risk_disclosure_30d"] or 0),
                "rk90": int(r["risk_disclosure_90d"] or 0),
                "ps30": int(r["positive_disclosure_30d"] or 0),
            }
            by_country.setdefault(country, []).append(item)
            if not detail_country or country == detail_country.upper():
                stock_id_meta.append((int(r["stock_id"]), r["stock_code"], currency))

        summary: dict[str, Any] = {"generated_at": generated_at, "countries": {}}
        for country_key in ("KR", "US"):
            items = by_country.get(country_key, [])
            adv = sum(1 for x in items if (x["r1d"] or 0) > 0)
            dec = sum(1 for x in items if (x["r1d"] or 0) < 0)
            adr_20d = _compute_true_adr_20d(conn, country_key)

            d60_vals = [x["d60"] for x in items if x["d60"] is not None]
            above_ma60_pct = (
                round((sum(1 for v in d60_vals if v > 0) / len(d60_vals)) * 100.0, 1)
                if d60_vals
                else None
            )
            rsi_vals = [x["rsi"] for x in items if x["rsi"] is not None]
            rsi_oversold_pct = (
                round((sum(1 for v in rsi_vals if v <= 30) / len(rsi_vals)) * 100.0, 1)
                if rsi_vals
                else None
            )
            new_high_52w = sum(1 for x in items if x["mdd"] is not None and x["mdd"] >= -2.0)
            deep_mdd_52w = sum(1 for x in items if x["mdd"] is not None and x["mdd"] <= -40.0)

            pbr_vals = [x["pbr"] for x in items if x["pbr"] is not None and 0 < x["pbr"] < 100]
            per_vals = [x["per"] for x in items if x["per"] is not None and 0 < x["per"] < 200]
            med_pbr = round(median(pbr_vals), 2) if pbr_vals else None
            med_per = round(median(per_vals), 1) if per_vals else None

            r1d_vals = [x["r1d"] for x in items if x["r1d"] is not None]
            r1m_vals = [x["r1m"] for x in items if x["r1m"] is not None]
            latest_dt = max((x["dt"] for x in items), default="-")

            # Complete sector analytics table
            sec_groups: dict[str, list[dict[str, Any]]] = {}
            for x in items:
                sec_name = x["sec"] or "기타/미분류"
                sec_groups.setdefault(sec_name, []).append(x)

            sectors: list[dict[str, Any]] = []
            for sec_name, grp in sec_groups.items():
                if len(grp) < 2 and sec_name != "기타/미분류":
                    continue
                g_r1d = [x["r1d"] for x in grp if x["r1d"] is not None]
                g_r1w = [x["r1w"] for x in grp if x["r1w"] is not None]
                g_r1m = [x["r1m"] for x in grp if x["r1m"] is not None]
                g_r3m = [x["r3m"] for x in grp if x["r3m"] is not None]
                g_roe = [x["roe"] for x in grp if x["roe"] is not None and -100 < x["roe"] < 200]
                g_per = [x["per"] for x in grp if x["per"] is not None and 0 < x["per"] < 200]
                g_pbr = [x["pbr"] for x in grp if x["pbr"] is not None and 0 < x["pbr"] < 100]
                g_mdd = [x["mdd"] for x in grp if x["mdd"] is not None]
                sectors.append(
                    {
                        "sector": sec_name,
                        "count": len(grp),
                        "avg_1d": round(sum(g_r1d) / len(g_r1d), 2) if g_r1d else None,
                        "avg_1w": round(sum(g_r1w) / len(g_r1w), 2) if g_r1w else None,
                        "avg_1m": round(sum(g_r1m) / len(g_r1m), 2) if g_r1m else None,
                        "avg_3m": round(sum(g_r3m) / len(g_r3m), 2) if g_r3m else None,
                        "avg_roe": round(sum(g_roe) / len(g_roe), 1) if g_roe else None,
                        "med_per": round(median(g_per), 1) if g_per else None,
                        "med_pbr": round(median(g_pbr), 2) if g_pbr else None,
                        "avg_mdd": round(sum(g_mdd) / len(g_mdd), 1) if g_mdd else None,
                    }
                )
            sectors.sort(key=lambda s: (s["avg_1m"] is None, -(s["avg_1m"] or -999)))

            named_sectors = [s for s in sectors if s["sector"] != "기타/미분류" and s["count"] >= 3]
            summary["countries"][country_key] = {
                "count": len(items),
                "as_of_date": latest_dt,
                "advancers": adv,
                "decliners": dec,
                "adr_20d": adr_20d,
                "above_ma60_pct": above_ma60_pct,
                "rsi_oversold_pct": rsi_oversold_pct,
                "new_high_52w": new_high_52w,
                "deep_mdd_52w": deep_mdd_52w,
                "median_pbr": med_pbr,
                "median_per": med_per,
                "avg_1d": round(sum(r1d_vals) / len(r1d_vals), 2) if r1d_vals else None,
                "avg_1m": round(sum(r1m_vals) / len(r1m_vals), 2) if r1m_vals else None,
                "top_sectors": named_sectors[:6],
                "sectors": sectors,
            }

        # Compute preset signal sets and diff against previous snapshot for NEW badges
        prev_sig_path = target_dir / "prev_signals.json"
        prev_signals: dict[str, Any] = {}
        if prev_sig_path.exists():
            try:
                prev_signals = json.loads(prev_sig_path.read_text(encoding="utf-8"))
            except Exception:
                prev_signals = {}

        cur_signals: dict[str, Any] = {}
        for country_key in ("KR", "US"):
            items = by_country.get(country_key, [])
            as_of = summary["countries"][country_key]["as_of_date"]
            sig_growth = sorted(
                x["c"]
                for x in items
                if x["fin"] == 0
                and x["imp"] == 0
                and x["rk30"] == 0
                and x["roe"] is not None
                and x["roe"] >= 12
                and x["rc3"] is not None
                and x["rc3"] >= 10
                and x["oc3"] is not None
                and x["oc3"] >= 15
                and (x["dr"] is None or x["dr"] <= 150)
                and x["cpy"] >= 3
            )
            sig_fallen = sorted(
                x["c"]
                for x in items
                if x["fin"] == 0
                and x["imp"] == 0
                and x["rk90"] == 0
                and x["mdd"] is not None
                and x["mdd"] <= -25
                and x["roe"] is not None
                and x["roe"] >= 8
                and x["cpy"] >= 3
                and (x["cr"] is None or x["cr"] >= 100)
            )
            sig_value = sorted(
                x["c"]
                for x in items
                if x["fin"] == 0
                and x["imp"] == 0
                and x["rk90"] == 0
                and x["pbrp"] is not None
                and x["pbrp"] <= 25
                and x["roe5"] is not None
                and x["roe5"] >= 10
                and x["cpy"] >= 4
            )
            sig_turn = sorted(
                x["c"]
                for x in items
                if x["fin"] == 0 and x["imp"] == 0 and x["rk90"] == 0 and x["turn"] == 1
            )

            cur_sets = {
                "growth": sig_growth,
                "fallen_quality": sig_fallen,
                "undervalued_band": sig_value,
                "turnaround": sig_turn,
            }
            prev_c = prev_signals.get(country_key, {})
            prev_date = prev_c.get("as_of_date")
            if prev_date and prev_date != as_of:
                # Date advanced: compute freshly entered tickers!
                new_map = {
                    k: sorted(set(v) - set(prev_c.get("sets", {}).get(k, [])))
                    for k, v in cur_sets.items()
                }
            elif prev_date == as_of:
                # Same trading date re-export: preserve today's NEW list
                new_map = prev_c.get("new", {k: [] for k in cur_sets})
            else:
                new_map = {k: [] for k in cur_sets}

            summary["countries"][country_key]["new_signals"] = new_map
            cur_signals[country_key] = {
                "as_of_date": as_of,
                "sets": cur_sets,
                "new": new_map,
            }

        _write_json(prev_sig_path, cur_signals)
        _write_json(target_dir / "summary.json", summary)
        _write_json(target_dir / "stocks_kr.json", by_country.get("KR", []))
        _write_json(target_dir / "stocks_us.json", by_country.get("US", []))

        details_exported = 0
        if include_details:
            details_dir.mkdir(parents=True, exist_ok=True)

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
