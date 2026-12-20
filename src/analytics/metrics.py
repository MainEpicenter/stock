from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from src.db.connection import db_session


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pct_change(cur: float, prev: float | None) -> float | None:
    if prev is None or prev <= 0:
        return None
    return round(((cur - prev) / prev) * 100.0, 2)


def _cagr(end_val: int | None, start_val: int | None, years: int) -> float | None:
    if end_val is None or start_val is None or start_val <= 0 or end_val <= 0 or years <= 0:
        return None
    return round((((end_val / start_val) ** (1.0 / years)) - 1.0) * 100.0, 2)


def _sma(values: list[int], window: int) -> float | None:
    if len(values) < window:
        return None
    return round(sum(values[-window:]) / window, 2)


def _compute_rsi(closes: list[int], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0) for d in deltas]
    losses = [abs(min(d, 0)) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _percentile_rank(current: float | None, history: list[float]) -> float | None:
    if current is None or len(history) < 2:
        return None
    sample = history + [current]
    below_or_eq = sum(1 for v in sample if v <= current)
    return round((below_or_eq / len(sample)) * 100.0, 1)


def _select_annual_series(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer CFS over OFS for each business year (11011 annual reports), sorted ascending by year."""
    by_year: dict[int, dict[str, Any]] = {}
    for r in rows:
        if r["reprt_code"] != "11011":
            continue
        y = int(r["bsns_year"])
        existing = by_year.get(y)
        if existing is None or (existing["fs_div"] != "CFS" and r["fs_div"] == "CFS"):
            by_year[y] = r
    return [by_year[y] for y in sorted(by_year.keys())]


def compute_all_metrics(stock_codes: list[str] | None = None) -> int:
    """
    Compute technical + fundamental + 10y valuation band + disclosure risk metrics
    for all active stocks and upsert into daily_metrics.
    """
    today = date.today()
    cut_30d = (today - timedelta(days=30)).strftime("%Y-%m-%d")
    cut_90d = (today - timedelta(days=90)).strftime("%Y-%m-%d")

    with db_session() as conn:
        if stock_codes:
            placeholders = ",".join("?" for _ in stock_codes)
            stocks = conn.execute(
                f"SELECT stock_id, stock_code, currency, market_cap, shares_outstanding "
                f"FROM stocks WHERE stock_code IN ({placeholders})",
                stock_codes,
            ).fetchall()
        else:
            stocks = conn.execute(
                "SELECT stock_id, stock_code, currency, market_cap, shares_outstanding "
                "FROM stocks WHERE is_active = 1"
            ).fetchall()

        # Preload financials grouped by stock_code
        fin_by_code: dict[str, list[dict[str, Any]]] = {}
        for r in conn.execute("SELECT * FROM financials WHERE reprt_code = '11011'").fetchall():
            fin_by_code.setdefault(r["stock_code"], []).append(dict(r))

        # Preload recent disclosure counts (30d / 90d)
        disc_stats: dict[str, list[int]] = {}
        for r in conn.execute(
            """
            SELECT stock_code,
                   SUM(CASE WHEN tag = 'risk' AND rcept_dt >= ? THEN 1 ELSE 0 END) AS risk_30d,
                   SUM(CASE WHEN tag = 'risk' AND rcept_dt >= ? THEN 1 ELSE 0 END) AS risk_90d,
                   SUM(CASE WHEN tag = 'positive' AND rcept_dt >= ? THEN 1 ELSE 0 END) AS pos_30d
            FROM disclosures
            WHERE stock_code IS NOT NULL AND rcept_dt >= ?
            GROUP BY stock_code
            """,
            (cut_30d, cut_90d, cut_30d, cut_90d),
        ).fetchall():
            disc_stats[r["stock_code"]] = [
                int(r["risk_30d"] or 0),
                int(r["risk_90d"] or 0),
                int(r["pos_30d"] or 0),
            ]

        now = _now_iso()
        out_rows: list[tuple] = []

        for st in stocks:
            stock_id = int(st["stock_id"])
            code = st["stock_code"]
            currency = st["currency"] or "KRW"
            price_divisor = 100.0 if currency == "USD" else 1.0
            shares = int(st["shares_outstanding"]) if st["shares_outstanding"] else None
            stored_mcap = int(st["market_cap"]) if st["market_cap"] else None

            price_rows = conn.execute(
                """
                SELECT trade_date, close, volume
                FROM daily_prices
                WHERE stock_id = ?
                ORDER BY trade_date ASC
                """,
                (stock_id,),
            ).fetchall()

            if not price_rows:
                continue

            dates = [int(r["trade_date"]) for r in price_rows]
            closes = [int(r["close"]) for r in price_rows]
            volumes = [int(r["volume"] or 0) for r in price_rows]

            as_of_date = dates[-1]
            cur_close = closes[-1]
            cur_price_unit = cur_close / price_divisor
            mcap = stored_mcap or (int(round(cur_price_unit * shares)) if shares else None)

            # Returns
            ret_1d = _pct_change(cur_close, closes[-2]) if len(closes) >= 2 else None
            ret_1w = _pct_change(cur_close, closes[-6]) if len(closes) >= 6 else None
            ret_1m = _pct_change(cur_close, closes[-21]) if len(closes) >= 21 else None
            ret_3m = _pct_change(cur_close, closes[-61]) if len(closes) >= 61 else None
            ret_1y = _pct_change(cur_close, closes[-241]) if len(closes) >= 241 else None

            # MDD (52w ~252 trading days, 3y ~756 trading days)
            high_52w = max(closes[-252:])
            mdd_52w = round(((cur_close - high_52w) / high_52w) * 100.0, 2) if high_52w > 0 else None
            high_3y = max(closes[-756:])
            mdd_3y = round(((cur_close - high_3y) / high_3y) * 100.0, 2) if high_3y > 0 else None

            # Moving averages & disparity
            ma20 = _sma(closes, 20)
            ma60 = _sma(closes, 60)
            ma120 = _sma(closes, 120)
            ma240 = _sma(closes, 240)
            disp_20 = round(((cur_close / ma20) - 1.0) * 100.0, 2) if ma20 and ma20 > 0 else None
            disp_60 = round(((cur_close / ma60) - 1.0) * 100.0, 2) if ma60 and ma60 > 0 else None
            disp_120 = round(((cur_close / ma120) - 1.0) * 100.0, 2) if ma120 and ma120 > 0 else None

            rsi_14 = _compute_rsi(closes[-60:], period=14)

            vol_ratio_20d = None
            if len(volumes) >= 20:
                avg_vol_20 = sum(volumes[-20:]) / 20.0
                if avg_vol_20 > 0:
                    vol_ratio_20d = round(volumes[-1] / avg_vol_20, 2)

            # Year-end close map for 10y valuation band
            ye_close: dict[int, int] = {}
            for d_int, c_val in zip(dates, closes):
                ye_close[d_int // 10000] = c_val

            # Fundamentals (annual series)
            annuals = _select_annual_series(fin_by_code.get(code, []))
            latest_bsns_year = None
            latest_roe = latest_roa = latest_op_margin = latest_debt_ratio = None
            latest_current_ratio = latest_rev_yoy = latest_op_yoy = None
            capital_impaired = 0
            retained_earnings_ratio = None
            roe_3y_avg = roe_5y_avg = None
            rev_cagr_3y = op_cagr_3y = rev_cagr_5y = None
            op_margin_chg_3y = None
            consec_profit_years = 0
            consec_rev_growth_years = 0
            per = pbr = psr = peg = None
            pbr_10y_pct = per_10y_pct = None

            if annuals:
                lat = annuals[-1]
                latest_bsns_year = int(lat["bsns_year"])
                latest_roe = lat.get("roe")
                latest_roa = lat.get("roa")
                latest_op_margin = lat.get("operating_margin")
                latest_debt_ratio = lat.get("debt_ratio")
                latest_current_ratio = lat.get("current_ratio")
                latest_rev_yoy = lat.get("revenue_yoy")
                latest_op_yoy = lat.get("op_yoy")
                capital_impaired = int(lat.get("capital_impaired") or 0)

                eq = lat.get("total_equity")
                ret_e = lat.get("retained_earnings")
                if ret_e is not None and eq and eq > 0:
                    retained_earnings_ratio = round((ret_e / eq) * 100.0, 2)

                # Multi-year ROE averages
                roes_3 = [r["roe"] for r in annuals[-3:] if r.get("roe") is not None]
                if len(roes_3) >= 2:
                    roe_3y_avg = round(sum(roes_3) / len(roes_3), 2)
                roes_5 = [r["roe"] for r in annuals[-5:] if r.get("roe") is not None]
                if len(roes_5) >= 3:
                    roe_5y_avg = round(sum(roes_5) / len(roes_5), 2)

                # 3Y / 5Y CAGR & margin change
                by_y = {int(r["bsns_year"]): r for r in annuals}
                y_cur = latest_bsns_year
                if (y_cur - 3) in by_y:
                    r3 = by_y[y_cur - 3]
                    rev_cagr_3y = _cagr(lat.get("revenue"), r3.get("revenue"), 3)
                    op_cagr_3y = _cagr(lat.get("operating_profit"), r3.get("operating_profit"), 3)
                    if latest_op_margin is not None and r3.get("operating_margin") is not None:
                        op_margin_chg_3y = round(latest_op_margin - r3["operating_margin"], 2)
                if (y_cur - 5) in by_y:
                    r5 = by_y[y_cur - 5]
                    rev_cagr_5y = _cagr(lat.get("revenue"), r5.get("revenue"), 5)

                # Consecutive operating profit years (from latest backwards)
                for r in reversed(annuals):
                    if r.get("operating_profit") is not None and r["operating_profit"] > 0:
                        consec_profit_years += 1
                    else:
                        break

                # Consecutive revenue growth years
                for i in range(len(annuals) - 1, 0, -1):
                    cur_r = annuals[i].get("revenue")
                    prev_r = annuals[i - 1].get("revenue")
                    if cur_r is not None and prev_r is not None and cur_r > prev_r:
                        consec_rev_growth_years += 1
                    else:
                        break

                # Valuation (current)
                ni = lat.get("net_income")
                rev = lat.get("revenue")
                if mcap and mcap > 0:
                    if ni and ni > 0:
                        per = round(mcap / ni, 2)
                    if eq and eq > 0:
                        pbr = round(mcap / eq, 2)
                    if rev and rev > 0:
                        psr = round(mcap / rev, 2)

                if per and per > 0 and op_cagr_3y and op_cagr_3y > 0:
                    peg = round(per / op_cagr_3y, 2)

                # Historical 10y PBR / PER band percentile
                if shares and shares > 0:
                    hist_pbrs: list[float] = []
                    hist_pers: list[float] = []
                    for r in annuals:
                        y = int(r["bsns_year"])
                        yc = ye_close.get(y)
                        if not yc or yc <= 0:
                            continue
                        approx_mcap = (yc / price_divisor) * shares
                        if r.get("total_equity") and r["total_equity"] > 0:
                            hist_pbrs.append(approx_mcap / r["total_equity"])
                        if r.get("net_income") and r["net_income"] > 0:
                            hist_pers.append(approx_mcap / r["net_income"])
                    pbr_10y_pct = _percentile_rank(pbr, hist_pbrs)
                    per_10y_pct = _percentile_rank(per, hist_pers)

            risk_30d, risk_90d, pos_30d = disc_stats.get(code, [0, 0, 0])

            out_rows.append(
                (
                    code,
                    as_of_date,
                    cur_close,
                    mcap,
                    ret_1d,
                    ret_1w,
                    ret_1m,
                    ret_3m,
                    ret_1y,
                    mdd_52w,
                    mdd_3y,
                    ma20,
                    ma60,
                    ma120,
                    ma240,
                    disp_20,
                    disp_60,
                    disp_120,
                    rsi_14,
                    vol_ratio_20d,
                    latest_bsns_year,
                    latest_roe,
                    latest_roa,
                    latest_op_margin,
                    latest_debt_ratio,
                    latest_current_ratio,
                    latest_rev_yoy,
                    latest_op_yoy,
                    capital_impaired,
                    retained_earnings_ratio,
                    roe_3y_avg,
                    roe_5y_avg,
                    rev_cagr_3y,
                    op_cagr_3y,
                    rev_cagr_5y,
                    op_margin_chg_3y,
                    consec_profit_years,
                    consec_rev_growth_years,
                    per,
                    pbr,
                    psr,
                    peg,
                    pbr_10y_pct,
                    per_10y_pct,
                    risk_30d,
                    risk_90d,
                    pos_30d,
                    now,
                )
            )

        if out_rows:
            conn.executemany(
                """
                INSERT INTO daily_metrics (
                    stock_code, as_of_date, close, market_cap,
                    ret_1d, ret_1w, ret_1m, ret_3m, ret_1y,
                    mdd_52w, mdd_3y, ma20, ma60, ma120, ma240,
                    disp_20, disp_60, disp_120, rsi_14, vol_ratio_20d,
                    latest_bsns_year, latest_roe, latest_roa, latest_op_margin,
                    latest_debt_ratio, latest_current_ratio, latest_rev_yoy, latest_op_yoy,
                    capital_impaired, retained_earnings_ratio,
                    roe_3y_avg, roe_5y_avg, rev_cagr_3y, op_cagr_3y, rev_cagr_5y,
                    op_margin_chg_3y, consec_profit_years, consec_rev_growth_years,
                    per, pbr, psr, peg, pbr_10y_pct, per_10y_pct,
                    risk_disclosure_30d, risk_disclosure_90d, positive_disclosure_30d,
                    updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(stock_code) DO UPDATE SET
                    as_of_date = excluded.as_of_date,
                    close = excluded.close,
                    market_cap = excluded.market_cap,
                    ret_1d = excluded.ret_1d,
                    ret_1w = excluded.ret_1w,
                    ret_1m = excluded.ret_1m,
                    ret_3m = excluded.ret_3m,
                    ret_1y = excluded.ret_1y,
                    mdd_52w = excluded.mdd_52w,
                    mdd_3y = excluded.mdd_3y,
                    ma20 = excluded.ma20,
                    ma60 = excluded.ma60,
                    ma120 = excluded.ma120,
                    ma240 = excluded.ma240,
                    disp_20 = excluded.disp_20,
                    disp_60 = excluded.disp_60,
                    disp_120 = excluded.disp_120,
                    rsi_14 = excluded.rsi_14,
                    vol_ratio_20d = excluded.vol_ratio_20d,
                    latest_bsns_year = excluded.latest_bsns_year,
                    latest_roe = excluded.latest_roe,
                    latest_roa = excluded.latest_roa,
                    latest_op_margin = excluded.latest_op_margin,
                    latest_debt_ratio = excluded.latest_debt_ratio,
                    latest_current_ratio = excluded.latest_current_ratio,
                    latest_rev_yoy = excluded.latest_rev_yoy,
                    latest_op_yoy = excluded.latest_op_yoy,
                    capital_impaired = excluded.capital_impaired,
                    retained_earnings_ratio = excluded.retained_earnings_ratio,
                    roe_3y_avg = excluded.roe_3y_avg,
                    roe_5y_avg = excluded.roe_5y_avg,
                    rev_cagr_3y = excluded.rev_cagr_3y,
                    op_cagr_3y = excluded.op_cagr_3y,
                    rev_cagr_5y = excluded.rev_cagr_5y,
                    op_margin_chg_3y = excluded.op_margin_chg_3y,
                    consec_profit_years = excluded.consec_profit_years,
                    consec_rev_growth_years = excluded.consec_rev_growth_years,
                    per = excluded.per,
                    pbr = excluded.pbr,
                    psr = excluded.psr,
                    peg = excluded.peg,
                    pbr_10y_pct = excluded.pbr_10y_pct,
                    per_10y_pct = excluded.per_10y_pct,
                    risk_disclosure_30d = excluded.risk_disclosure_30d,
                    risk_disclosure_90d = excluded.risk_disclosure_90d,
                    positive_disclosure_30d = excluded.positive_disclosure_30d,
                    updated_at = excluded.updated_at
                """,
                out_rows,
            )

    return len(out_rows)


def screen_stocks(
    preset: str = "growth", limit: int = 20, country: str | None = None
) -> list[dict[str, Any]]:
    """Run preset screening queries against daily_metrics."""
    country_clause = "AND s.country = ?" if country else ""
    params: list[Any] = [country.upper()] if country else []
    params.append(limit)

    if preset == "growth":
        sql = f"""
            SELECT s.country, s.stock_code, s.name, s.market,
                   CASE WHEN s.currency = 'USD' THEN ROUND(m.close / 100.0, 2) ELSE m.close END AS price,
                   m.latest_roe, m.roe_5y_avg, m.rev_cagr_3y, m.op_cagr_3y,
                   m.latest_debt_ratio, m.per, m.peg, m.ret_1m
            FROM daily_metrics m
            JOIN stocks s ON s.stock_code = m.stock_code
            WHERE s.is_financial = 0
              {country_clause}
              AND m.capital_impaired = 0
              AND m.risk_disclosure_30d = 0
              AND m.latest_roe >= 12
              AND m.rev_cagr_3y >= 10
              AND m.op_cagr_3y >= 15
              AND (m.latest_debt_ratio IS NULL OR m.latest_debt_ratio <= 150)
              AND m.consec_profit_years >= 3
            ORDER BY m.op_cagr_3y DESC
            LIMIT ?
        """
    elif preset == "fallen_quality":
        sql = f"""
            SELECT s.country, s.stock_code, s.name, s.market,
                   CASE WHEN s.currency = 'USD' THEN ROUND(m.close / 100.0, 2) ELSE m.close END AS price,
                   m.mdd_52w, m.ret_1m, m.rsi_14,
                   m.latest_roe, m.roe_5y_avg, m.pbr, m.pbr_10y_pct, m.latest_current_ratio
            FROM daily_metrics m
            JOIN stocks s ON s.stock_code = m.stock_code
            WHERE s.is_financial = 0
              {country_clause}
              AND m.capital_impaired = 0
              AND m.risk_disclosure_90d = 0
              AND m.mdd_52w <= -25
              AND m.latest_roe >= 8
              AND m.consec_profit_years >= 3
              AND (m.latest_current_ratio IS NULL OR m.latest_current_ratio >= 100)
            ORDER BY m.mdd_52w ASC
            LIMIT ?
        """
    elif preset == "undervalued_band":
        sql = f"""
            SELECT s.country, s.stock_code, s.name, s.market,
                   CASE WHEN s.currency = 'USD' THEN ROUND(m.close / 100.0, 2) ELSE m.close END AS price,
                   m.pbr, m.pbr_10y_pct, m.per, m.per_10y_pct,
                   m.roe_5y_avg, m.latest_roe, m.mdd_52w
            FROM daily_metrics m
            JOIN stocks s ON s.stock_code = m.stock_code
            WHERE s.is_financial = 0
              {country_clause}
              AND m.capital_impaired = 0
              AND m.risk_disclosure_90d = 0
              AND m.pbr_10y_pct IS NOT NULL
              AND m.pbr_10y_pct <= 25
              AND m.roe_5y_avg >= 10
              AND m.consec_profit_years >= 4
            ORDER BY m.pbr_10y_pct ASC, m.roe_5y_avg DESC
            LIMIT ?
        """
    else:
        raise ValueError(f"알 수 없는 프리셋: {preset}")

    with db_session() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
