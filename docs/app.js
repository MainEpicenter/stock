(() => {
  const WATCHLIST_KEY = "stock_analyzer_watchlist_v1";
  const PRESETS_KEY = "stock_analyzer_custom_presets_v1";
  const COMPARE_COLORS = ["#60a5fa", "#34d399", "#fbbf24", "#f472b6"];

  const PRESET_DESC = {
    growth:
      "ROE ≥ 12%, 매출 3Y CAGR ≥ 10%, 영업이익 3Y CAGR ≥ 15%, 연속 흑자 ≥ 3년, 부채비율 ≤ 150%, 금융·자본잠식·최근 30일 위험공시 제외",
    fallen_quality:
      "52주 고점 대비 MDD ≤ -25%, ROE ≥ 8%, 연속 흑자 ≥ 3년, 유동비율 ≥ 100%, 최근 90일 위험공시 0건 (우량주 일시 급락 후보)",
    undervalued_band:
      "10년 역사적 PBR 백분위 하위 25% 이내, 5년 평균 ROE ≥ 10%, 연속 흑자 ≥ 4년, 최근 90일 위험공시 0건",
    turnaround:
      "전년 영업적자(≤0) → 당기 영업흑자(>0) 전환 성공 기업 (금융·자본잠식·최근 90일 위험공시 제외)",
    watchlist: "★ 즐겨찾기한 관심종목만 모아봅니다. (브라우저 자동 저장 + JSON 백업/복원 가능)",
    all: "전체 종목을 대상으로 아래 커스텀 필터와 컬럼 정렬을 자유롭게 조합하고 나만의 프리셋으로 저장할 수 있습니다.",
  };

  function loadJsonStorage(key, fallback) {
    try {
      return JSON.parse(localStorage.getItem(key) || "") ?? fallback;
    } catch {
      return fallback;
    }
  }

  const state = {
    view: "screener",
    country: "KR",
    preset: "growth",
    sectorFilter: null,
    marketFilter: "",
    minMcap: 0,
    newOnly: false,
    search: "",
    sortKey: "oc3",
    sortDir: "desc",
    secSortKey: "avg_1m",
    secSortDir: "desc",
    macroRangeDays: 3650,
    detailRangeDays: 3650,
    compareRangeDays: 1095,
    page: 1,
    pageSize: 50,
    summary: null,
    macro: null,
    stocks: { KR: [], US: [] },
    watchlist: loadJsonStorage(WATCHLIST_KEY, {}),
    customPresets: loadJsonStorage(PRESETS_KEY, []),
    compareCodes: [],
    detailCache: new Map(),
    detailChart: null,
    compareChart: null,
    macroCharts: {},
    resizeObservers: new Map(),
    currentModalCode: null,
    currentDetailPrices: [],
    currentCompareItems: [],
    currentCompareDetails: [],
    lastFiltered: [],
  };

  const $ = (id) => document.getElementById(id);

  function getChartTheme() {
    const isLight = document.documentElement.classList.contains("light");
    return isLight
      ? { bg: "#ffffff", text: "#334155", grid: "#e2e8f0", border: "#cbd5e1" }
      : { bg: "#020617", text: "#94a3b8", grid: "#1e293b", border: "#334155" };
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function observeChartResize(container, chart) {
    if (!container || !chart || typeof ResizeObserver === "undefined") return;
    if (state.resizeObservers.has(container)) {
      state.resizeObservers.get(container).disconnect();
    }
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const w = Math.floor(entry.contentRect.width);
        const h = Math.floor(entry.contentRect.height);
        if (w > 50 && h > 50) {
          try { chart.applyOptions({ width: w, height: h }); } catch {}
        }
      }
    });
    ro.observe(container);
    state.resizeObservers.set(container, ro);
  }

  function saveWatchlist(wl) {
    localStorage.setItem(WATCHLIST_KEY, JSON.stringify(wl));
    const el = $("watchCount");
    if (el) el.textContent = String(Object.keys(wl).length);
  }

  function saveCustomPresets() {
    localStorage.setItem(PRESETS_KEY, JSON.stringify(state.customPresets));
    renderSavedPresets();
  }

  function fmtNum(v, digits = 1) {
    if (v === null || v === undefined || Number.isNaN(v)) return "-";
    return Number(v).toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtPrice(v, cur) {
    if (v === null || v === undefined) return "-";
    if (cur === "USD") return "$" + fmtNum(v, 2);
    return Math.round(v).toLocaleString("ko-KR") + "원";
  }

  function fmtBigAmount(v, cur) {
    if (v === null || v === undefined) return "-";
    if (cur === "USD") {
      if (Math.abs(v) >= 1e9) return "$" + fmtNum(v / 1e9, 2) + "B";
      if (Math.abs(v) >= 1e6) return "$" + fmtNum(v / 1e6, 1) + "M";
      return "$" + fmtNum(v, 0);
    }
    if (Math.abs(v) >= 1e12) return fmtNum(v / 1e12, 2) + "조";
    if (Math.abs(v) >= 1e8) return fmtNum(v / 1e8, 0) + "억";
    return fmtNum(v, 0);
  }

  function pctHtml(v, suffix = "%") {
    if (v === null || v === undefined) return '<span class="text-slate-500">-</span>';
    const cls = v > 0 ? "num-pos" : v < 0 ? "num-neg" : "text-slate-300";
    const sign = v > 0 ? "+" : "";
    return `<span class="${cls}">${sign}${fmtNum(v, 1)}${suffix}</span>`;
  }

  function deltaBadge(v, unit = "") {
    if (v === null || v === undefined) return '<span class="text-slate-500">-</span>';
    const cls = v > 0 ? "text-rose-400" : v < 0 ? "text-sky-400" : "text-slate-400";
    const sign = v > 0 ? "+" : "";
    return `<span class="${cls}">${sign}${fmtNum(v, 2)}${unit}</span>`;
  }

  function populateMarketAndMcapOptions() {
    const mkSel = $("fMarket");
    const mcSel = $("fMinMcap");
    if (state.country === "KR") {
      mkSel.innerHTML = `
        <option value="">전체 시장</option>
        <option value="KOSPI">KOSPI</option>
        <option value="KOSDAQ">KOSDAQ</option>
      `;
      mcSel.innerHTML = `
        <option value="0">시총 전체</option>
        <option value="100000000000">1,000억 이상</option>
        <option value="300000000000">3,000억 이상</option>
        <option value="1000000000000">1조 이상</option>
      `;
    } else {
      mkSel.innerHTML = `
        <option value="">전체 시장</option>
        <option value="SP500">S&amp;P 500</option>
        <option value="NASDAQ">NASDAQ</option>
        <option value="NYSE">NYSE</option>
      `;
      mcSel.innerHTML = `
        <option value="0">시총 전체</option>
        <option value="300000000">$300M 이상</option>
        <option value="1000000000">$1B 이상</option>
        <option value="10000000000">$10B 이상</option>
      `;
    }
    state.marketFilter = "";
    state.minMcap = 0;
  }

  async function loadInitialData() {
    const el = $("watchCount");
    if (el) el.textContent = String(Object.keys(state.watchlist).length);
    populateMarketAndMcapOptions();
    renderSavedPresets();

    try {
      const [sumRes, krRes, usRes, macroRes] = await Promise.all([
        fetch("./data/summary.json"),
        fetch("./data/stocks_kr.json"),
        fetch("./data/stocks_us.json"),
        fetch("./data/macro.json").catch(() => null),
      ]);
      state.summary = await sumRes.json();
      state.stocks.KR = await krRes.json();
      state.stocks.US = await usRes.json();
      if (macroRes && macroRes.ok) {
        state.macro = await macroRes.json();
      }

      function formatUpdatedKst(raw) {
        if (!raw) return "-";
        const m = String(raw).match(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC$/);
        if (m) {
          const dt = new Date(`${m[1]}T${m[2]}:00Z`);
          if (!Number.isNaN(dt.getTime())) {
            const kst = new Date(dt.getTime() + 9 * 3600 * 1000);
            const y = kst.getUTCFullYear();
            const mo = String(kst.getUTCMonth() + 1).padStart(2, "0");
            const da = String(kst.getUTCDate()).padStart(2, "0");
            const hh = String(kst.getUTCHours()).padStart(2, "0");
            const mm = String(kst.getUTCMinutes()).padStart(2, "0");
            return `${y}-${mo}-${da} ${hh}:${mm} KST`;
          }
        }
        return raw;
      }

      $("metaUpdated").textContent = `마지막 갱신: ${formatUpdatedKst(state.summary.generated_at)}`;
      renderMacroPulse();
      renderOverview();
      renderTable();
      renderSectorTable();

      // Handle ?code=XXX deep link
      const params = new URLSearchParams(window.location.search);
      const deepCode = params.get("code");
      if (deepCode) {
        const foundUs = (state.stocks.US || []).find((x) => x.c.toUpperCase() === deepCode.toUpperCase());
        const foundKr = (state.stocks.KR || []).find((x) => x.c === deepCode);
        if (foundUs) {
          switchCountry("US");
          openDetail(foundUs.c);
        } else if (foundKr) {
          switchCountry("KR");
          openDetail(foundKr.c);
        }
      }
    } catch (err) {
      $("metaUpdated").textContent = "데이터를 불러오지 못했습니다. (export-web-data 실행 필요)";
      console.error(err);
    }
  }

  function renderMacroPulse() {
    const cards = state.macro?.cards || {};

    const idxDefs = [
      { id: "KOSPI", label: "🇰🇷 KOSPI" },
      { id: "KOSDAQ", label: "🇰🇷 KOSDAQ" },
      { id: "SP500", label: "🇺🇸 S&P 500" },
      { id: "NASDAQ", label: "🇺🇸 NASDAQ" },
      { id: "DOW", label: "🇺🇸 다우존스" },
    ];
    const idxGrid = $("indexPulseGrid");
    if (idxGrid) {
      idxGrid.innerHTML = idxDefs
        .map((d) => {
          const c = cards[d.id];
          const acc = !c || c.pct_1d == null ? "accent-top-flat" : c.pct_1d > 0 ? "accent-top-up" : c.pct_1d < 0 ? "accent-top-down" : "accent-top-flat";
          return `
            <div class="glass-card ${acc} tnum cursor-pointer px-4 py-3 hover:border-blue-400" data-goto-macro="1">
              <div class="flex items-center justify-between text-xs text-slate-400">
                <span class="font-bold text-slate-200">${d.label}</span>
                <span class="text-[11px]">${c ? esc(c.date) : "-"}</span>
              </div>
              <div class="mt-1.5 flex items-baseline justify-between gap-2">
                <span class="text-lg font-extrabold tracking-tight text-white">${c ? fmtNum(c.value, 2) : "-"}</span>
                <span class="text-sm font-bold">${pctHtml(c?.pct_1d)}</span>
              </div>
              <div class="mt-1 text-[11px] text-slate-400">1개월 추세 ${pctHtml(c?.pct_1m)}</div>
            </div>`;
        })
        .join("");
    }

    // Inline summary for collapsed Major Indices bar
    const sumIdx = $("sumIdx");
    if (sumIdx) {
      const parts = ["KOSPI", "KOSDAQ", "SP500", "NASDAQ"]
        .filter((k) => cards[k])
        .map((k) => {
          const label = k === "SP500" ? "S&P500" : k;
          return `${label} <strong class="text-slate-200">${fmtNum(cards[k].value, 0)}</strong> (${pctHtml(cards[k].pct_1d)})`;
        });
      sumIdx.innerHTML = parts.join(" · ");
    }

    const fg = cards.CNN_FEAR_GREED;
    const vix = cards.VIX;
    const fx = cards.USD_KRW;
    const us10 = cards.US_10Y;
    const sp102 = cards.US_10Y_2Y;
    const krus = cards.KR_US_SPREAD;
    const hy = cards.HY_SPREAD;
    const sox = cards.SOX;

    function fgTag(v) {
      if (v == null) return ["-", "badge-normal"];
      if (v <= 25) return ["극심한 공포", "badge-positive"];
      if (v <= 45) return ["공포", "badge-earnings"];
      if (v <= 55) return ["중립", "badge-normal"];
      if (v <= 75) return ["탐욕", "badge-risk"];
      return ["극심한 탐욕", "badge-risk"];
    }
    function vixTag(v) {
      if (v == null) return ["-", "badge-normal"];
      if (v >= 30) return ["패닉", "badge-positive"];
      if (v >= 20) return ["경계", "badge-risk"];
      return ["안정", "badge-normal"];
    }
    function hyTag(card) {
      if (!card || card.chg_1m == null) return ["-", "badge-normal"];
      if (card.chg_1m >= 5.0) return ["신용경계", "badge-risk"];
      if (card.chg_1m >= 2.5) return ["주의", "badge-earnings"];
      return ["양호", "badge-normal"];
    }

    const [fgLabel, fgCls] = fgTag(fg?.value);
    const [vixLabel, vixCls] = vixTag(vix?.value);
    const [hyLabel, hyCls] = hyTag(hy);

    const defs = [
      { title: "CNN 공포·탐욕", acc: "accent-left-fear", tip: "0~100 심리 지수: 25 이하 극심한 공포(분할매수 구간), 75 이상 과열", val: fg ? `${fmtNum(fg.value, 0)} / 100` : "-", sub: fg ? `1M ${deltaBadge(fg.chg_1m)}` : "-", badge: fgLabel, cls: fgCls },
      { title: "VIX 공포지수", acc: "accent-left-fear", tip: "S&P500 변동성 지수: 15 이하 안정, 20~30 경계, 30 이상 패닉(역발상 기회)", val: vix ? fmtNum(vix.value, 1) : "-", sub: vix ? `1D ${deltaBadge(vix.chg_1d)}` : "-", badge: vixLabel, cls: vixCls },
      { title: "원/달러 환율", acc: "accent-left-fx", tip: "환율 급등 시 외국인 수급 부담, 고점 꺾일 때 국내 증시 반등 경향", val: fx ? fmtNum(fx.value, 1) + "원" : "-", sub: fx ? `1M ${deltaBadge(fx.chg_1m)}` : "-", badge: fx?.value >= 1400 ? "고환율" : "보통", cls: fx?.value >= 1400 ? "badge-risk" : "badge-normal" },
      { title: "미국 10Y 금리", acc: "accent-left-rate", tip: "글로벌 할인율 기준: 급등 시 성장주 PER 부담, 하락 시 성장주 우호적", val: us10 ? fmtNum(us10.value, 2) + "%" : "-", sub: us10 ? `1M ${deltaBadge(us10.chg_1m, "%p")}` : "-", badge: us10?.value >= 4.5 ? "고금리" : "중립", cls: us10?.value >= 4.5 ? "badge-risk" : "badge-normal" },
      { title: "미국 10Y-2Y", acc: "accent-left-rate", tip: "장단기 금리차: 마이너스(역전) 및 역전 해소 직후 경기 침체 경계", val: sp102 ? fmtNum(sp102.value, 2) + "%p" : "-", sub: sp102 ? `1M ${deltaBadge(sp102.chg_1m)}` : "-", badge: sp102?.value < 0 ? "역전" : "정상", cls: sp102?.value < 0 ? "badge-risk" : "badge-positive" },
      { title: "한·미 10Y 금리차", acc: "accent-left-rate", tip: "한국 10Y - 미국 10Y: 역전폭 확대 시 원화 약세 압력", val: krus ? fmtNum(krus.value, 2) + "%p" : "-", sub: cards.KR_10Y ? `한10Y ${fmtNum(cards.KR_10Y.value, 2)}%` : "-", badge: krus?.value < 0 ? "역전" : "정상", cls: krus?.value < 0 ? "badge-earnings" : "badge-positive" },
      { title: "신용스트레스", acc: "accent-left-fear", tip: "국채(IEF)÷하이일드(HYG)×100: 1개월 +2.5 이상 급등 시 회사채 신용 위험 경계", val: hy ? fmtNum(hy.value, 1) : "-", sub: hy ? `1M ${deltaBadge(hy.chg_1m)}` : "-", badge: hyLabel, cls: hyCls },
      { title: "반도체 (SOX)", acc: "accent-left-semi", tip: "필라델피아 반도체 지수: 코스피 및 나스닥 기술주 핵심 선행지표", val: sox ? fmtNum(sox.value, 0) : "-", sub: sox ? `1D ${deltaBadge(sox.chg_1d)}` : "-", badge: "선행", cls: "badge-earnings" },
    ];

    $("macroPulseGrid").innerHTML = defs
      .map(
        (d) => `
        <div class="glass-card ${d.acc} tnum cursor-pointer p-3 hover:border-blue-400" data-goto-macro="1" data-tip-title="${esc(d.title)}" data-tip-body="${esc(d.tip)}">
          <div class="flex items-center justify-between gap-1">
            <span class="truncate text-[11px] font-semibold text-slate-300">${d.title}</span>
            <span class="${d.cls} shrink-0 rounded px-1.5 py-0.5 text-[10px]">${d.badge}</span>
          </div>
          <div class="mt-1.5 text-[15px] font-extrabold text-white">${d.val}</div>
          <div class="mt-0.5 text-[11px] text-slate-400">${d.sub}</div>
        </div>`
      )
      .join("");

    document.querySelectorAll("[data-goto-macro]").forEach((el) => {
      el.addEventListener("click", () => switchView("macro"));
    });

    // Inline summary for collapsed Global Macro bar
    const sumMacro = $("sumMacro");
    if (sumMacro) {
      const mParts = [];
      if (fg) mParts.push(`공포·탐욕 <strong class="text-slate-200">${fmtNum(fg.value, 0)}</strong>(${fgLabel})`);
      if (vix) mParts.push(`VIX <strong class="text-slate-200">${fmtNum(vix.value, 1)}</strong>`);
      if (fx) mParts.push(`원/달러 <strong class="text-slate-200">${fmtNum(fx.value, 0)}원</strong>`);
      if (us10) mParts.push(`미10Y <strong class="text-slate-200">${fmtNum(us10.value, 2)}%</strong>`);
      sumMacro.innerHTML = mParts.join(" · ");
    }
  }

  function renderOverview() {
    const info = state.summary?.countries?.[state.country];
    if (!info) return;
    $("statAsOf").textContent = info.as_of_date || "-";
    $("statCount").textContent = `총 ${info.count.toLocaleString()}개 종목`;
    $("statBreadth").innerHTML = `<span class="num-pos">${info.advancers.toLocaleString()}</span> / <span class="num-neg">${info.decliners.toLocaleString()}</span>`;
    const total = info.advancers + info.decliners;
    const ratio = total > 0 ? Math.round((info.advancers / total) * 100) : 50;
    $("breadthBar").style.width = `${ratio}%`;

    const adr = info.adr_20d;
    const adrEl = $("statAdrBadge");
    if (adr != null) {
      adrEl.textContent = `ADR ${adr}%`;
      adrEl.className =
        adr <= 75
          ? "badge-positive rounded px-1.5 py-0.5 text-[10px]"
          : adr >= 120
          ? "badge-risk rounded px-1.5 py-0.5 text-[10px]"
          : "badge-normal rounded px-1.5 py-0.5 text-[10px]";
    } else {
      adrEl.textContent = "ADR -";
    }

    $("statInternals").innerHTML = `${fmtNum(info.above_ma60_pct, 1)}% <span class="text-slate-500">/</span> <span class="text-emerald-400">${fmtNum(info.rsi_oversold_pct, 1)}%</span>`;
    $("statHighLow").textContent = `52주 신고가근접 ${info.new_high_52w || 0}개 · 급락(-40%↓) ${info.deep_mdd_52w || 0}개`;
    $("statMedVal").textContent = `PBR ${fmtNum(info.median_pbr, 2)}배 / PER ${fmtNum(info.median_per, 1)}배`;
    $("statAvgRet").innerHTML = `평균 1일 ${pctHtml(info.avg_1d)} · 1개월 ${pctHtml(info.avg_1m)}`;

    // Inline summary for collapsed Market Internals bar
    const sumInt = $("sumInternal");
    if (sumInt) {
      sumInt.innerHTML = `${state.country === "KR" ? "한국" : "미국"} ADR <strong class="text-slate-200">${adr != null ? adr + "%" : "-"}</strong> · 60일선 위 <strong class="text-slate-200">${fmtNum(info.above_ma60_pct, 1)}%</strong> · 중앙PBR <strong class="text-slate-200">${fmtNum(info.median_pbr, 2)}배</strong>`;
    }
  }

  function getNewSignalSet() {
    const ns = state.summary?.countries?.[state.country]?.new_signals || {};
    return new Set(ns[state.preset] || []);
  }

  function filterStocks() {
    const list =
      state.preset === "watchlist"
        ? [...(state.stocks.KR || []), ...(state.stocks.US || [])]
        : state.stocks[state.country] || [];
    const q = state.search.trim().toLowerCase();
    const newSet = getNewSignalSet();

    return list.filter((x) => {
      const isWatch = state.preset === "watchlist";
      if (!isWatch && state.marketFilter && x.mk !== state.marketFilter) return false;
      if (!isWatch && state.minMcap > 0 && (x.mc === null || x.mc < state.minMcap)) return false;
      if (state.newOnly && newSet.size > 0 && !newSet.has(x.c)) return false;
      if (state.sectorFilter) {
        const sec = x.sec || "기타/미분류";
        if (sec !== state.sectorFilter) return false;
      }
      if (q) {
        const hay = `${x.c} ${x.n} ${x.sec} ${x.mk}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }

      if (state.preset === "watchlist") return Boolean(state.watchlist[x.c]);
      if (state.preset === "growth") {
        return (
          x.fin === 0 && x.imp === 0 && x.rk30 === 0 &&
          x.roe !== null && x.roe >= 12 &&
          x.rc3 !== null && x.rc3 >= 10 &&
          x.oc3 !== null && x.oc3 >= 15 &&
          (x.dr === null || x.dr <= 150) && x.cpy >= 3
        );
      }
      if (state.preset === "fallen_quality") {
        return (
          x.fin === 0 && x.imp === 0 && x.rk90 === 0 &&
          x.mdd !== null && x.mdd <= -25 &&
          x.roe !== null && x.roe >= 8 &&
          x.cpy >= 3 && (x.cr === null || x.cr >= 100)
        );
      }
      if (state.preset === "undervalued_band") {
        return (
          x.fin === 0 && x.imp === 0 && x.rk90 === 0 &&
          x.pbrp !== null && x.pbrp <= 25 &&
          x.roe5 !== null && x.roe5 >= 10 && x.cpy >= 4
        );
      }
      if (state.preset === "turnaround") {
        return x.fin === 0 && x.imp === 0 && x.rk90 === 0 && x.turn === 1;
      }

      const minRoe = parseFloat($("fMinRoe").value);
      const maxMdd = parseFloat($("fMaxMdd").value);
      const maxPbrPct = parseFloat($("fMaxPbrPct").value);
      const minRs = parseFloat($("fMinRs").value);
      const ocfPos = $("fOcfPos").checked;
      const exclFin = $("fExclFin").checked;
      const exclRisk = $("fExclRisk").checked;

      if (exclFin && x.fin === 1) return false;
      if (exclRisk && (x.imp === 1 || x.rk90 > 0)) return false;
      if (ocfPos && (x.ocf === null || x.ocf <= 0)) return false;
      if (!Number.isNaN(minRoe) && (x.roe === null || x.roe < minRoe)) return false;
      if (!Number.isNaN(maxMdd) && (x.mdd === null || x.mdd > maxMdd)) return false;
      if (!Number.isNaN(maxPbrPct) && (x.pbrp === null || x.pbrp > maxPbrPct)) return false;
      if (!Number.isNaN(minRs) && (x.rs === null || x.rs < minRs)) return false;
      return true;
    });
  }

  function renderTable() {
    $("presetDesc").textContent = PRESET_DESC[state.preset] || "";
    const cf = $("customFilters");
    cf.classList.toggle("hidden", state.preset !== "all");

    const isWatch = state.preset === "watchlist";
    $("btnExportWatch").classList.toggle("hidden", !isWatch);
    $("lblImportWatch").classList.toggle("hidden", !isWatch);

    const newSet = getNewSignalSet();
    const lblNew = $("lblNewOnly");
    if (newSet.size > 0) {
      lblNew.classList.remove("hidden");
      lblNew.classList.add("inline-flex");
      $("newSigCount").textContent = String(newSet.size);
    } else {
      lblNew.classList.add("hidden");
      lblNew.classList.remove("inline-flex");
      state.newOnly = false;
      $("fNewOnly").checked = false;
    }

    if (state.sectorFilter) {
      $("activeSectorChip").classList.remove("hidden");
      $("activeSectorChip").classList.add("inline-flex");
      $("activeSectorName").textContent = `섹터: ${state.sectorFilter}`;
    } else {
      $("activeSectorChip").classList.add("hidden");
      $("activeSectorChip").classList.remove("inline-flex");
    }

    const filtered = filterStocks();
    const k = state.sortKey;
    const dir = state.sortDir === "asc" ? 1 : -1;

    filtered.sort((a, b) => {
      const av = a[k];
      const bv = b[k];
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      return (av - bv) * dir;
    });
    state.lastFiltered = filtered;

    // Update sort arrow indicators on screener headers
    document.querySelectorAll("th.sortable:not(.sec-sort)").forEach((th) => {
      if (!th.dataset.baseLabel) th.dataset.baseLabel = th.innerHTML;
      const active = th.dataset.sort === state.sortKey;
      th.classList.toggle("sort-active", active);
      th.innerHTML = active
        ? `${th.dataset.baseLabel} <span class="text-[10px]">${state.sortDir === "desc" ? "▼" : "▲"}</span>`
        : th.dataset.baseLabel;
    });

    $("resultCount").textContent = `${filtered.length.toLocaleString()}개 종목`;

    const totalPages = Math.max(1, Math.ceil(filtered.length / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    const start = (state.page - 1) * state.pageSize;
    const slice = filtered.slice(start, start + state.pageSize);

    const tbody = $("tableBody");
    if (!slice.length) {
      tbody.innerHTML =
        '<tr><td colspan="16" class="py-10 text-center text-slate-500">조건에 맞는 종목이 없습니다.</td></tr>';
    } else {
      tbody.innerHTML = slice
        .map((x) => {
          const starred = Boolean(state.watchlist[x.c]);
          const checked = state.compareCodes.includes(x.c);
          const isNew = newSet.has(x.c);
          const memo = state.watchlist[x.c]?.memo || "";
          return `
          <tr class="stock-row" data-code="${esc(x.c)}">
            <td class="py-2.5 text-center">
              <input type="checkbox" class="cmp-check cursor-pointer rounded border-slate-600 bg-slate-800" data-cmp="${esc(x.c)}" ${checked ? "checked" : ""} />
            </td>
            <td class="py-2.5 text-center">
              <button class="star-toggle text-sm ${starred ? "text-amber-400" : "text-slate-600 hover:text-amber-300"}" data-star="${esc(x.c)}">${starred ? "★" : "☆"}</button>
            </td>
            <td class="sticky-col min-w-[170px] py-2.5 pl-2 pr-3">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-white">${esc(x.n)}</span>
                ${isNew ? '<span class="rounded bg-emerald-500/25 px-1 text-[10px] font-bold text-emerald-300 border border-emerald-500/50">NEW</span>' : ""}
                ${x.rk30 > 0 ? '<span class="badge-risk rounded px-1 text-[10px]">위험</span>' : ""}
                ${x.ps30 > 0 ? '<span class="badge-positive rounded px-1 text-[10px]">호재</span>' : ""}
              </div>
              <div class="text-[11px] text-slate-400">${esc(x.c)} · ${esc(x.mk)}${x.mc ? " · " + fmtBigAmount(x.mc, x.cur) : ""}${x.sec ? " · " + esc(x.sec) : ""}${memo ? ` · <span class="text-amber-300">${esc(memo)}</span>` : ""}</div>
            </td>
            <td class="px-2.5 py-3 text-right font-semibold text-slate-100">${fmtPrice(x.p, x.cur)}</td>
            <td class="px-2.5 py-3 text-right">${pctHtml(x.r1d)}</td>
            <td class="px-2.5 py-3 text-right">${pctHtml(x.r1m)}</td>
            <td class="px-2.5 py-3 text-right">${pctHtml(x.mdd)}</td>
            <td class="px-2.5 py-3 text-right">${x.rs >= 80 ? `<span class="pill-hot">${fmtNum(x.rs, 0)}</span>` : `<span class="text-slate-300">${fmtNum(x.rs, 0)}</span>`}</td>
            <td class="px-2.5 py-3 text-right">${x.rsi !== null && x.rsi <= 30 ? `<span class="pill-good">${fmtNum(x.rsi, 0)}</span>` : `<span class="text-slate-300">${fmtNum(x.rsi, 0)}</span>`}</td>
            <td class="px-2.5 py-3 text-right">${x.bb !== null && x.bb <= 10 ? `<span class="pill-good">${fmtNum(x.bb, 0)}%</span>` : `<span class="text-slate-400">${x.bb !== null ? fmtNum(x.bb, 0) + "%" : "-"}</span>`}</td>
            <td class="px-2.5 py-3 text-right">${x.roe >= 15 ? `<span class="pill-good">${fmtNum(x.roe, 1)}</span>` : `<span class="text-slate-200">${fmtNum(x.roe, 1)}</span>`}</td>
            <td class="px-2.5 py-3 text-right">${pctHtml(x.rc3)}</td>
            <td class="px-2.5 py-3 text-right">${pctHtml(x.oc3)}</td>
            <td class="px-2.5 py-3 text-right text-slate-200">${fmtNum(x.per, 1)}</td>
            <td class="px-2.5 py-3 text-right text-slate-200">${fmtNum(x.pbr, 2)}</td>
            <td class="pl-2.5 pr-3 py-3 text-right">${x.pbrp !== null && x.pbrp <= 25 ? `<span class="pill-value">${fmtNum(x.pbrp, 0)}%</span>` : `<span class="text-slate-300">${x.pbrp !== null ? fmtNum(x.pbrp, 0) + "%" : "-"}</span>`}</td>
          </tr>`;
        })
        .join("");

      tbody.querySelectorAll(".cmp-check").forEach((cb) => {
        cb.addEventListener("click", (e) => e.stopPropagation());
        cb.addEventListener("change", () => toggleCompare(cb.dataset.cmp, cb.checked));
      });
      tbody.querySelectorAll(".star-toggle").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          toggleWatch(btn.dataset.star);
        });
      });
      tbody.querySelectorAll("tr.stock-row").forEach((tr) => {
        tr.addEventListener("click", () => openDetail(tr.dataset.code));
      });
    }

    $("paginationBar").innerHTML = `
      <span>페이지 ${state.page} / ${totalPages}</span>
      <div class="flex gap-2">
        <button id="prevPage" class="rounded border border-slate-700 px-2.5 py-1 hover:bg-slate-800 disabled:opacity-40" ${state.page <= 1 ? "disabled" : ""}>이전</button>
        <button id="nextPage" class="rounded border border-slate-700 px-2.5 py-1 hover:bg-slate-800 disabled:opacity-40" ${state.page >= totalPages ? "disabled" : ""}>다음</button>
      </div>
    `;
    $("prevPage")?.addEventListener("click", () => { state.page -= 1; renderTable(); });
    $("nextPage")?.addEventListener("click", () => { state.page += 1; renderTable(); });
  }

  function renderSavedPresets() {
    const bar = $("savedPresetsBar");
    if (!bar) return;
    bar.innerHTML = state.customPresets
      .map(
        (p, i) => `
        <span class="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[11px] text-slate-200">
          <button class="apply-preset hover:text-blue-400" data-pidx="${i}">${esc(p.name)}</button>
          <button class="del-preset text-slate-500 hover:text-rose-400" data-pidx="${i}">×</button>
        </span>`
      )
      .join("");

    bar.querySelectorAll(".apply-preset").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = state.customPresets[Number(btn.dataset.pidx)];
        if (!p) return;
        $("fMinRoe").value = p.minRoe ?? "";
        $("fMaxMdd").value = p.maxMdd ?? "";
        $("fMaxPbrPct").value = p.maxPbrPct ?? "";
        $("fMinRs").value = p.minRs ?? "";
        $("fOcfPos").checked = Boolean(p.ocfPos);
        $("fExclFin").checked = p.exclFin !== false;
        $("fExclRisk").checked = p.exclRisk !== false;
        state.page = 1;
        renderTable();
      });
    });
    bar.querySelectorAll(".del-preset").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.customPresets.splice(Number(btn.dataset.pidx), 1);
        saveCustomPresets();
      });
    });
  }

  function exportFilteredCsv() {
    const rows = state.lastFiltered || [];
    if (!rows.length) return;
    const headers = [
      "코드", "종목명", "시장", "섹터", "통화", "현재가", "시가총액",
      "1일%", "1개월%", "52주MDD%", "RS", "RSI", "볼린저%B",
      "ROE%", "5Y평균ROE%", "매출3YCAGR%", "영익3YCAGR%", "PER", "PBR", "10Y밴드%", "부채비율%", "영업현금흐름"
    ];
    const lines = [headers.join(",")];
    for (const x of rows) {
      const vals = [
        x.c, `"${String(x.n).replace(/"/g, '""')}"`, x.mk, `"${String(x.sec).replace(/"/g, '""')}"`, x.cur,
        x.p ?? "", x.mc ?? "", x.r1d ?? "", x.r1m ?? "", x.mdd ?? "", x.rs ?? "", x.rsi ?? "", x.bb ?? "",
        x.roe ?? "", x.roe5 ?? "", x.rc3 ?? "", x.oc3 ?? "", x.per ?? "", x.pbr ?? "", x.pbrp ?? "", x.dr ?? "", x.ocf ?? ""
      ];
      lines.push(vals.join(","));
    }
    const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    const objUrl = URL.createObjectURL(blob);
    a.href = objUrl;
    a.download = `stocks_${state.country}_${state.preset}_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
  }

  function toggleCompare(code, checked) {
    if (checked) {
      if (state.compareCodes.includes(code)) return;
      if (state.compareCodes.length >= 4) {
        alert("최대 4개 종목까지 비교할 수 있습니다.");
        renderTable();
        return;
      }
      state.compareCodes.push(code);
    } else {
      state.compareCodes = state.compareCodes.filter((c) => c !== code);
    }
    renderCompareTray();
  }

  function renderCompareTray() {
    const tray = $("compareTray");
    const cnt = state.compareCodes.length;
    if (cnt === 0) {
      tray.classList.add("hidden");
      tray.classList.remove("flex");
      return;
    }
    tray.classList.remove("hidden");
    tray.classList.add("flex");
    $("compareCount").textContent = String(cnt);
    $("btnOpenCompare").disabled = cnt < 2;

    const all = [...(state.stocks.KR || []), ...(state.stocks.US || [])];
    $("compareChips").innerHTML = state.compareCodes
      .map((code) => {
        const s = all.find((x) => x.c === code);
        return `<span class="rounded-full bg-slate-800 px-2 py-0.5 text-slate-200">${esc(s ? s.n : code)}</span>`;
      })
      .join("");
  }

  async function fetchDetail(code) {
    if (state.detailCache.has(code)) return state.detailCache.get(code);
    try {
      const res = await fetch(`./data/details/${encodeURIComponent(code)}.json`);
      if (res.ok) {
        const data = await res.json();
        state.detailCache.set(code, data);
        return data;
      }
    } catch (e) {
      console.error(e);
    }
    return null;
  }

  async function openCompareModal() {
    if (state.compareCodes.length < 2) return;
    $("compareModal").classList.remove("hidden");
    $("compareModal").classList.add("flex");
    $("compareChartContainer").innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-400">비교 데이터 불러오는 중...</div>';

    const all = [...(state.stocks.KR || []), ...(state.stocks.US || [])];
    const items = state.compareCodes.map((c) => all.find((x) => x.c === c)).filter(Boolean);
    const details = await Promise.all(items.map((s) => fetchDetail(s.c)));

    $("compareLegend").innerHTML = items
      .map(
        (s, i) => `<span style="color:${COMPARE_COLORS[i]}" class="font-semibold">● ${esc(s.n)} (${esc(s.c)})</span>`
      )
      .join("");

    state.currentCompareItems = items;
    state.currentCompareDetails = details;
    renderCompareChart(items, details);
    renderCompareTable(items);
  }

  function renderCompareChart(items, details) {
    const container = $("compareChartContainer");
    if (state.compareChart) {
      try { state.compareChart.remove(); } catch {}
      state.compareChart = null;
    }
    container.innerHTML = "";

    const th = getChartTheme();
    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: th.bg }, textColor: th.text },
      grid: { vertLines: { color: th.grid }, horzLines: { color: th.grid } },
      width: container.clientWidth || 600,
      height: container.clientHeight || 288,
      timeScale: { borderColor: th.border },
      rightPriceScale: { borderColor: th.border },
    });
    state.compareChart = chart;
    observeChartResize(container, chart);

    const cutoffMs = Date.now() - state.compareRangeDays * 86400 * 1000;
    items.forEach((s, i) => {
      const det = details[i];
      if (!det || !det.prices?.length) return;
      const sliced = det.prices.filter((p) => new Date(p.t).getTime() >= cutoffMs && p.c > 0);
      if (!sliced.length) return;
      const base = sliced[0].c;
      const line = chart.addLineSeries({ color: COMPARE_COLORS[i], lineWidth: 2 });
      line.setData(sliced.map((p) => ({ time: p.t, value: Number(((p.c / base) * 100).toFixed(2)) })));
    });
    chart.timeScale().fitContent();
  }

  function renderCompareTable(items) {
    const metrics = [
      ["현재가", (s) => fmtPrice(s.p, s.cur)],
      ["시가총액", (s) => fmtBigAmount(s.mc, s.cur)],
      ["1개월 수익률", (s) => pctHtml(s.r1m)],
      ["1년 수익률", (s) => pctHtml(s.r1y)],
      ["52주 MDD", (s) => pctHtml(s.mdd)],
      ["RS Rating", (s) => fmtNum(s.rs, 0)],
      ["RSI(14)", (s) => fmtNum(s.rsi, 1)],
      ["ROE (%)", (s) => fmtNum(s.roe, 1)],
      ["5Y 평균 ROE (%)", (s) => fmtNum(s.roe5, 1)],
      ["매출 3Y CAGR", (s) => pctHtml(s.rc3)],
      ["영익 3Y CAGR", (s) => pctHtml(s.oc3)],
      ["PER / PBR", (s) => `${fmtNum(s.per, 1)} / ${fmtNum(s.pbr, 2)}`],
      ["10Y PBR 밴드", (s) => (s.pbrp != null ? fmtNum(s.pbrp, 0) + "%" : "-")],
      ["부채 / 유동비율", (s) => `${fmtNum(s.dr, 0)}% / ${fmtNum(s.cr, 0)}%`],
      ["영업현금흐름(OCF)", (s) => fmtBigAmount(s.ocf, s.cur)],
    ];

    const thead = `<thead class="bg-slate-950 text-[11px] text-slate-300"><tr><th class="px-3 py-2 text-left">지표</th>${items
      .map((s, i) => `<th class="px-3 py-2" style="color:${COMPARE_COLORS[i]}">${esc(s.n)}</th>`)
      .join("")}</tr></thead>`;
    const tbody = `<tbody class="divide-y divide-slate-800/70">${metrics
      .map(
        ([label, fn]) =>
          `<tr><td class="px-3 py-2 text-left text-slate-400">${label}</td>${items
            .map((s) => `<td class="px-3 py-2 font-medium text-slate-100">${fn(s)}</td>`)
            .join("")}</tr>`
      )
      .join("")}</tbody>`;
    $("compareTable").innerHTML = thead + tbody;
  }

  function renderSectorTable() {
    const info = state.summary?.countries?.[state.country];
    const sectors = [...(info?.sectors || [])];
    $("sectorCountLabel").textContent = `${sectors.length}개 섹터`;

    const k = state.secSortKey;
    const dir = state.secSortDir === "asc" ? 1 : -1;
    sectors.sort((a, b) => {
      const av = a[k];
      const bv = b[k];
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      return (av - bv) * dir;
    });

    document.querySelectorAll("th.sec-sort").forEach((th) => {
      if (!th.dataset.baseLabel) th.dataset.baseLabel = th.innerHTML;
      const active = th.dataset.secsort === state.secSortKey;
      th.classList.toggle("sort-active", active);
      th.innerHTML = active
        ? `${th.dataset.baseLabel} <span class="text-[10px]">${state.secSortDir === "desc" ? "▼" : "▲"}</span>`
        : th.dataset.baseLabel;
    });

    $("sectorTableBody").innerHTML = sectors.length
      ? sectors
          .map(
            (s) => `
          <tr class="stock-row" data-sector="${esc(s.sector)}">
            <td class="py-2.5 pr-3 font-semibold text-white">${esc(s.sector)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${s.count}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(s.avg_1d)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(s.avg_1w)}</td>
            <td class="px-2 py-2.5 text-right font-semibold">${pctHtml(s.avg_1m)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(s.avg_3m)}</td>
            <td class="px-2 py-2.5 text-right text-emerald-400">${fmtNum(s.avg_roe, 1)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(s.med_per, 1)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(s.med_pbr, 2)}</td>
            <td class="pl-2 py-2.5 text-right">${pctHtml(s.avg_mdd)}</td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="10" class="py-8 text-center text-slate-500">섹터 데이터가 없습니다.</td></tr>';

    $("sectorTableBody").querySelectorAll("tr.stock-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        state.sectorFilter = tr.dataset.sector;
        state.preset = "all";
        state.sortKey = "mc";
        state.sortDir = "desc";
        state.page = 1;
        document.querySelectorAll(".tab-btn").forEach((b) => {
          b.classList.remove("active");
          b.classList.add("bg-slate-900", "text-slate-300");
        });
        const allBtn = document.querySelector('.tab-btn[data-preset="all"]');
        if (allBtn) {
          allBtn.classList.add("active");
          allBtn.classList.remove("bg-slate-900", "text-slate-300");
        }
        switchView("screener");
        renderTable();
      });
    });
  }

  function renderMultiLineChart(containerId, seriesConfigs, rangeDays) {
    const container = $(containerId);
    if (!container) return;
    if (state.macroCharts[containerId]) {
      try { state.macroCharts[containerId].remove(); } catch {}
      delete state.macroCharts[containerId];
    }
    container.innerHTML = "";
    const allSeries = state.macro?.series || {};

    const hasDualAxis = seriesConfigs.some((c) => c.scale === "left");
    const th = getChartTheme();
    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: th.bg }, textColor: th.text },
      grid: { vertLines: { color: th.grid }, horzLines: { color: th.grid } },
      width: container.clientWidth || 500,
      height: container.clientHeight || 256,
      timeScale: { borderColor: th.border },
      rightPriceScale: { borderColor: th.border, visible: true },
      leftPriceScale: { borderColor: th.border, visible: hasDualAxis },
    });
    state.macroCharts[containerId] = chart;
    observeChartResize(container, chart);

    const cutoffMs = Date.now() - rangeDays * 86400 * 1000;
    let plotted = 0;

    for (const cfg of seriesConfigs) {
      const raw = allSeries[cfg.id] || [];
      const data = raw
        .filter((p) => new Date(p.t).getTime() >= cutoffMs)
        .map((p) => ({ time: p.t, value: p.v }));
      if (!data.length) continue;
      const line = chart.addLineSeries({
        color: cfg.color,
        lineWidth: cfg.width || 2,
        priceScaleId: cfg.scale || "right",
      });
      line.setData(data);
      plotted += 1;
    }

    if (plotted === 0) {
      container.innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-500">매크로 데이터를 수집 중입니다.</div>';
      return;
    }
    chart.timeScale().fitContent();
  }

  function renderMacroCharts() {
    const d = state.macroRangeDays;
    renderMultiLineChart("chartKrIndex", [{ id: "KOSPI", color: "#fb7185", scale: "left" }, { id: "KOSDAQ", color: "#38bdf8", scale: "right" }], d);
    renderMultiLineChart("chartUsIndex", [{ id: "SP500", color: "#34d399", scale: "left" }, { id: "NASDAQ", color: "#fbbf24", scale: "right" }], d);
    renderMultiLineChart("chartUsRates", [{ id: "US_FED_RATE", color: "#fbbf24" }, { id: "US_2Y", color: "#38bdf8" }, { id: "US_10Y", color: "#fb7185" }], d);
    renderMultiLineChart("chartKrRates", [{ id: "KR_BASE_RATE", color: "#34d399" }, { id: "KR_10Y", color: "#38bdf8" }, { id: "US_FED_RATE", color: "#fbbf24", width: 1 }, { id: "KR_US_SPREAD", color: "#c084fc" }], d);
    renderMultiLineChart("chartFearCredit", [{ id: "VIX", color: "#fb7185", scale: "left" }, { id: "HY_SPREAD", color: "#fbbf24", scale: "left" }, { id: "USD_KRW", color: "#38bdf8", scale: "right" }], d);
    renderMultiLineChart("chartCycle", [{ id: "SOX", color: "#34d399", scale: "left" }, { id: "COPPER_GOLD", color: "#fbbf24", scale: "right" }], d);
  }

  function computeCalendarMaSeries(prices, tradingDays) {
    // Calendar-day sliding window (~1.45 cal days per trading day) stays consistent across weekly + daily candles
    const windowMs = Math.round(tradingDays * 1.45) * 86400 * 1000;
    const times = prices.map((p) => new Date(p.t).getTime());
    const out = [];
    let left = 0;
    let sum = 0;
    for (let i = 0; i < prices.length; i++) {
      sum += prices[i].c;
      while (left < i && times[i] - times[left] > windowMs) {
        sum -= prices[left].c;
        left += 1;
      }
      const spanMs = times[i] - times[0];
      const count = i - left + 1;
      if (spanMs >= windowMs * 0.85 && count >= 2) {
        out.push({ time: prices[i].t, value: Number((sum / count).toFixed(2)) });
      }
    }
    return out;
  }

  function drawChart(prices, daysRange) {
    const container = $("chartContainer");
    if (state.detailChart) {
      try { state.detailChart.remove(); } catch {}
      state.detailChart = null;
    }
    container.innerHTML = "";
    if (!prices || !prices.length) {
      container.innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-500">주가 데이터가 없습니다.</div>';
      return;
    }

    const lastDate = new Date(prices[prices.length - 1].t);
    const cutoff = new Date(lastDate.getTime() - daysRange * 86400 * 1000);
    const cutoffTime = cutoff.getTime();
    const sliced = prices.filter((p) => new Date(p.t).getTime() >= cutoffTime);

    const th = getChartTheme();
    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: th.bg }, textColor: th.text },
      grid: { vertLines: { color: th.grid }, horzLines: { color: th.grid } },
      width: container.clientWidth || 600,
      height: container.clientHeight || 320,
      timeScale: { borderColor: th.border },
      rightPriceScale: { borderColor: th.border, scaleMargins: { top: 0.08, bottom: 0.25 } },
    });
    state.detailChart = chart;
    observeChartResize(container, chart);

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#f87171",
      downColor: "#60a5fa",
      borderVisible: false,
      wickUpColor: "#f87171",
      wickDownColor: "#60a5fa",
    });
    candleSeries.setData(sliced.map((p) => ({ time: p.t, open: p.o, high: p.h, low: p.l, close: p.c })));

    // Volume histogram at bottom 20%
    const volSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    volSeries.setData(
      sliced.map((p) => ({
        time: p.t,
        value: p.v || 0,
        color: p.c >= p.o ? "rgba(248, 113, 113, 0.35)" : "rgba(96, 165, 250, 0.35)",
      }))
    );

    // Moving averages computed on full series then sliced to visible window
    const maConfigs = [
      { id: "ma20Toggle", period: 20, color: "#fbbf24" },
      { id: "ma60Toggle", period: 60, color: "#34d399" },
      { id: "ma120Toggle", period: 120, color: "#38bdf8" },
      { id: "ma240Toggle", period: 240, color: "#c084fc" },
    ];
    for (const mc of maConfigs) {
      if (!$(mc.id)?.checked) continue;
      const fullMa = computeCalendarMaSeries(prices, mc.period).filter((pt) => new Date(pt.time).getTime() >= cutoffTime);
      if (fullMa.length) {
        const line = chart.addLineSeries({ color: mc.color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
        line.setData(fullMa);
      }
    }

    chart.timeScale().fitContent();
  }

  function renderFinancialMiniChart(fins, cur) {
    const el = $("mFinChart");
    if (!fins || !fins.length) {
      el.innerHTML = '<div class="py-6 text-center text-xs text-slate-500">재무 차트 데이터가 없습니다.</div>';
      return;
    }
    const w = Math.max(520, fins.length * 64);
    const h = 150;
    const padL = 16;
    const padR = 16;
    const padT = 18;
    const padB = 26;
    const chartH = h - padT - padB;

    const maxRev = Math.max(...fins.map((f) => Math.max(f.rev || 0, f.op || 0, 1)));
    const roes = fins.map((f) => f.roe).filter((v) => v !== null && v !== undefined);
    const minRoe = Math.min(0, ...(roes.length ? roes : [0]));
    const maxRoe = Math.max(20, ...(roes.length ? roes : [20]));
    const step = (w - padL - padR) / fins.length;

    let bars = "";
    let linePts = [];
    let labels = "";

    const isLight = document.documentElement.classList.contains("light");
    const roeColor = isLight ? "#d97706" : "#fbbf24";
    const labelColor = isLight ? "#475569" : "#94a3b8";

    fins.forEach((f, idx) => {
      const cx = padL + idx * step + step / 2;
      const revH = f.rev && f.rev > 0 ? (f.rev / maxRev) * chartH : 0;
      const opH = f.op && f.op > 0 ? (f.op / maxRev) * chartH : 0;

      bars += `<rect x="${cx - 14}" y="${padT + chartH - revH}" width="12" height="${revH}" rx="2" fill="#3b82f6" opacity="0.85"><title>${f.y} 매출: ${fmtBigAmount(f.rev, cur)}</title></rect>`;
      bars += `<rect x="${cx + 1}" y="${padT + chartH - opH}" width="12" height="${opH}" rx="2" fill="#10b981" opacity="0.9"><title>${f.y} 영업이익: ${fmtBigAmount(f.op, cur)}</title></rect>`;

      if (f.roe !== null && f.roe !== undefined) {
        const yRoe = padT + chartH - ((f.roe - minRoe) / Math.max(1, maxRoe - minRoe)) * chartH;
        linePts.push([cx, yRoe, f.roe]);
      }
      labels += `<text x="${cx}" y="${h - 8}" text-anchor="middle" fill="${labelColor}" font-size="10">${f.y}</text>`;
    });

    const poly =
      linePts.length > 1
        ? `<polyline fill="none" stroke="${roeColor}" stroke-width="2" points="${linePts.map((p) => `${p[0]},${p[1]}`).join(" ")}" />`
        : "";
    const dots = linePts
      .map(([x, y, val]) => `<circle cx="${x}" cy="${y}" r="3" fill="${roeColor}"><title>ROE: ${fmtNum(val, 1)}%</title></circle>`)
      .join("");

    el.innerHTML = `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" class="mx-auto">${bars}${poly}${dots}${labels}</svg>`;
  }

  function toggleWatch(code) {
    if (state.watchlist[code]) delete state.watchlist[code];
    else state.watchlist[code] = { memo: "", addedAt: new Date().toISOString().slice(0, 10) };
    saveWatchlist(state.watchlist);
    renderTable();
    if (state.currentModalCode === code) updateModalStar(code);
  }

  function updateModalStar(code) {
    const starred = Boolean(state.watchlist[code]);
    $("mStarBtn").textContent = starred ? "★" : "☆";
    $("mStarBtn").className = `text-xl leading-none ${starred ? "text-amber-400" : "text-slate-500 hover:text-amber-400"}`;
    $("mMemoInput").value = state.watchlist[code]?.memo || "";
  }

  async function openDetail(code) {
    const allList = [...(state.stocks.KR || []), ...(state.stocks.US || [])];
    const stock = allList.find((x) => x.c === code);
    if (!stock) return;

    state.currentModalCode = code;
    updateModalStar(code);

    // Update prev/next navigation state inside detail modal
    const navIdx = (state.lastFiltered || []).findIndex((x) => x.c === code);
    const navTotal = (state.lastFiltered || []).length;
    if ($("mNavPos")) {
      $("mNavPos").textContent = navIdx >= 0 ? `${navIdx + 1} / ${navTotal}` : "-";
      $("mPrevStock").disabled = navIdx <= 0;
      $("mNextStock").disabled = navIdx < 0 || navIdx >= navTotal - 1;
    }

    // Update URL query param for deep linking
    const url = new URL(window.location.href);
    url.searchParams.set("code", code);
    history.replaceState(null, "", url.toString());

    $("mTitle").textContent = `${stock.n} (${stock.c})`;
    $("mBadge").textContent = `${stock.mk} · ${stock.cur}`;
    $("mSub").textContent = `${stock.sec || "섹터 정보 없음"} | 기준일: ${stock.dt} | 시가총액: ${fmtBigAmount(stock.mc, stock.cur)}`;

    const kpis = [
      ["현재가", fmtPrice(stock.p, stock.cur)],
      ["52주 MDD", pctHtml(stock.mdd)],
      ["RS / RSI(14)", `${fmtNum(stock.rs, 0)} / ${fmtNum(stock.rsi, 1)}`],
      ["볼린저 %B", stock.bb !== null ? `${fmtNum(stock.bb, 0)}%` : "-"],
      ["ROE / 5Y평균", `${fmtNum(stock.roe, 1)}% / ${fmtNum(stock.roe5, 1)}%`],
      ["매출/영익 3Y", `${pctHtml(stock.rc3)} / ${pctHtml(stock.oc3)}`],
      ["PER / PBR", `${fmtNum(stock.per, 1)} / ${fmtNum(stock.pbr, 2)}`],
      ["섹터PER 대비", pctHtml(stock.spd)],
      ["10Y PBR 밴드", stock.pbrp !== null ? `${fmtNum(stock.pbrp, 0)}%` : "-"],
      ["부채 / 유동비율", `${fmtNum(stock.dr, 0)}% / ${fmtNum(stock.cr, 0)}%`],
      ["영업현금흐름", fmtBigAmount(stock.ocf, stock.cur)],
      ["연속 흑자 / 위험", `${stock.cpy}년 / ${stock.rk90}건`],
    ];
    $("mKpis").innerHTML = kpis
      .map(
        ([label, val]) => `
        <div class="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
          <div class="text-[11px] text-slate-400">${label}</div>
          <div class="mt-0.5 text-xs font-semibold text-white">${val}</div>
        </div>`
      )
      .join("");

    $("detailModal").classList.remove("hidden");
    $("detailModal").classList.add("flex");
    $("chartContainer").innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-400">차트 불러오는 중...</div>';

    const detail = await fetchDetail(code);
    if (!detail) {
      $("chartContainer").innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-500">상세 데이터가 아직 생성되지 않았습니다.</div>';
      $("mFinChart").innerHTML = "";
      $("mFinBody").innerHTML = "";
      $("mDiscList").innerHTML = "";
      return;
    }

    state.currentDetailPrices = detail.prices || [];
    drawChart(state.currentDetailPrices, state.detailRangeDays);
    renderFinancialMiniChart(detail.financials || [], detail.cur);

    const fins = [...(detail.financials || [])].reverse();
    $("mFinBody").innerHTML = fins.length
      ? fins
          .map(
            (f) => `
          <tr>
            <td class="px-3 py-2 text-left font-semibold text-slate-200">${f.y}</td>
            <td class="px-2 py-2 text-slate-200">${fmtBigAmount(f.rev, detail.cur)}</td>
            <td class="px-2 py-2 text-slate-200">${fmtBigAmount(f.op, detail.cur)}</td>
            <td class="px-2 py-2 text-slate-200">${fmtBigAmount(f.ni, detail.cur)}</td>
            <td class="px-2 py-2 text-slate-300">${fmtBigAmount(f.ocf, detail.cur)}</td>
            <td class="px-2 py-2 font-semibold ${f.roe >= 15 ? "text-emerald-400" : "text-slate-200"}">${fmtNum(f.roe, 1)}</td>
            <td class="px-2 py-2 text-slate-300">${fmtNum(f.opm, 1)}</td>
            <td class="px-2 py-2 text-slate-400">${fmtNum(f.dr, 0)}</td>
            <td class="px-2 py-2 text-slate-400">${fmtNum(f.cr, 0)}</td>
            <td class="px-2 py-2">${pctHtml(f.ryoy)}</td>
            <td class="px-3 py-2">${pctHtml(f.oyoy)}</td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="11" class="py-4 text-center text-slate-500">재무 데이터가 없습니다.</td></tr>';

    const discs = detail.disclosures || [];
    if (stock.cur === "KRW") {
      $("mDiscSection").classList.remove("hidden");
      $("mDiscList").innerHTML = discs.length
        ? discs
            .map((d) => {
              const badgeCls =
                d.tag === "risk" ? "badge-risk" : d.tag === "positive" ? "badge-positive" : d.tag === "earnings" ? "badge-earnings" : "badge-normal";
              return `
                <a href="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${encodeURIComponent(d.no)}" target="_blank" rel="noopener"
                   class="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs hover:border-slate-600">
                  <div class="flex items-center gap-2 truncate">
                    <span class="${badgeCls} shrink-0 rounded px-1.5 py-0.5 text-[10px]">${esc(d.rsn || d.tag)}</span>
                    <span class="truncate text-slate-200">${esc(d.nm)}</span>
                  </div>
                  <span class="shrink-0 text-[11px] text-slate-500">${esc(d.dt)}</span>
                </a>`;
            })
            .join("")
        : '<div class="text-xs text-slate-500">최근 공시가 없습니다.</div>';
    } else {
      $("mDiscSection").classList.add("hidden");
    }
  }

  function switchView(viewName) {
    state.view = viewName;
    document.querySelectorAll(".view-btn").forEach((b) => {
      const active = b.dataset.view === viewName;
      b.classList.toggle("active", active);
      b.classList.toggle("bg-blue-600", active);
      b.classList.toggle("text-white", active);
      b.classList.toggle("text-slate-300", !active);
    });
    $("viewScreener").classList.toggle("hidden", viewName !== "screener");
    $("viewSectors").classList.toggle("hidden", viewName !== "sectors");
    $("viewMacro").classList.toggle("hidden", viewName !== "macro");
    if (viewName === "macro") setTimeout(renderMacroCharts, 30);
  }

  function switchCountry(c) {
    state.country = c;
    state.sectorFilter = null;
    state.newOnly = false;
    state.page = 1;
    $("btnKR").classList.toggle("active", c === "KR");
    $("btnUS").classList.toggle("active", c === "US");
    populateMarketAndMcapOptions();
    renderOverview();
    renderTable();
    renderSectorTable();
  }

  function closeModal() {
    $("detailModal").classList.add("hidden");
    $("detailModal").classList.remove("flex");
    const url = new URL(window.location.href);
    if (url.searchParams.has("code")) {
      url.searchParams.delete("code");
      history.replaceState(null, "", url.toString());
    }
  }

  function closeCompareModal() {
    $("compareModal").classList.add("hidden");
    $("compareModal").classList.remove("flex");
  }

  // Event wiring
  document.querySelectorAll(".view-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
  $("btnKR").addEventListener("click", () => switchCountry("KR"));
  $("btnUS").addEventListener("click", () => switchCountry("US"));

  $("searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    state.page = 1;
    if (state.view !== "screener") switchView("screener");
    renderTable();
  });

  $("fMarket").addEventListener("change", (e) => { state.marketFilter = e.target.value; state.page = 1; renderTable(); });
  $("fMinMcap").addEventListener("change", (e) => { state.minMcap = Number(e.target.value) || 0; state.page = 1; renderTable(); });
  $("fNewOnly").addEventListener("change", (e) => { state.newOnly = e.target.checked; state.page = 1; renderTable(); });
  $("btnExportCsv").addEventListener("click", exportFilteredCsv);
  $("clearSectorBtn").addEventListener("click", () => { state.sectorFilter = null; state.page = 1; renderTable(); });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.remove("active");
        b.classList.add("bg-slate-900", "text-slate-300");
      });
      btn.classList.add("active");
      btn.classList.remove("bg-slate-900", "text-slate-300");
      state.preset = btn.dataset.preset;
      state.newOnly = false;
      $("fNewOnly").checked = false;
      state.page = 1;
      if (state.preset === "growth") { state.sortKey = "oc3"; state.sortDir = "desc"; }
      else if (state.preset === "fallen_quality") { state.sortKey = "mdd"; state.sortDir = "asc"; }
      else if (state.preset === "undervalued_band") { state.sortKey = "pbrp"; state.sortDir = "asc"; }
      else if (state.preset === "turnaround") { state.sortKey = "roe"; state.sortDir = "desc"; }
      else { state.sortKey = "mc"; state.sortDir = "desc"; }
      renderTable();
    });
  });

  ["fMinRoe", "fMaxMdd", "fMaxPbrPct", "fMinRs", "fOcfPos", "fExclFin", "fExclRisk"].forEach((id) => {
    $(id).addEventListener("input", () => { state.page = 1; renderTable(); });
    $(id).addEventListener("change", () => { state.page = 1; renderTable(); });
  });

  $("btnSavePreset").addEventListener("click", () => {
    const name = prompt("저장할 커스텀 필터 이름을 입력하세요 (예: 고ROE 급락주):");
    if (!name || !name.trim()) return;
    state.customPresets.push({
      name: name.trim(),
      minRoe: $("fMinRoe").value,
      maxMdd: $("fMaxMdd").value,
      maxPbrPct: $("fMaxPbrPct").value,
      minRs: $("fMinRs").value,
      ocfPos: $("fOcfPos").checked,
      exclFin: $("fExclFin").checked,
      exclRisk: $("fExclRisk").checked,
    });
    saveCustomPresets();
  });

  $("btnResetCustom").addEventListener("click", () => {
    $("fMinRoe").value = "";
    $("fMaxMdd").value = "";
    $("fMaxPbrPct").value = "";
    $("fMinRs").value = "";
    $("fOcfPos").checked = false;
    $("fExclFin").checked = true;
    $("fExclRisk").checked = true;
    state.page = 1;
    renderTable();
  });

  document.querySelectorAll("th.sortable:not(.sec-sort)").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.sortKey === key) state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      else {
        state.sortKey = key;
        state.sortDir = ["mdd", "pbrp", "per", "pbr", "bb", "rsi"].includes(key) ? "asc" : "desc";
      }
      renderTable();
    });
  });

  document.querySelectorAll("th.sec-sort").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.secsort;
      if (state.secSortKey === key) state.secSortDir = state.secSortDir === "desc" ? "asc" : "desc";
      else { state.secSortKey = key; state.secSortDir = "desc"; }
      renderSectorTable();
    });
  });

  document.querySelectorAll(".mrange-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mrange-btn").forEach((b) => {
        b.classList.remove("active", "border-blue-500", "bg-blue-600", "text-white");
        b.classList.add("border-slate-700", "text-slate-300");
      });
      btn.classList.add("active", "border-blue-500", "bg-blue-600", "text-white");
      btn.classList.remove("border-slate-700", "text-slate-300");
      state.macroRangeDays = parseInt(btn.dataset.mrange, 10);
      renderMacroCharts();
    });
  });

  document.querySelectorAll(".range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".range-btn").forEach((b) => {
        b.classList.remove("active", "border-blue-500", "bg-blue-600", "text-white");
        b.classList.add("border-slate-700", "text-slate-300");
      });
      btn.classList.add("active", "border-blue-500", "bg-blue-600", "text-white");
      btn.classList.remove("border-slate-700", "text-slate-300");
      state.detailRangeDays = parseInt(btn.dataset.range, 10);
      drawChart(state.currentDetailPrices, state.detailRangeDays);
    });
  });

  ["ma20Toggle", "ma60Toggle", "ma120Toggle", "ma240Toggle"].forEach((id) => {
    $(id).addEventListener("change", () => {
      if (state.currentDetailPrices.length) drawChart(state.currentDetailPrices, state.detailRangeDays);
    });
  });

  document.querySelectorAll(".crange-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".crange-btn").forEach((b) => {
        b.classList.remove("active", "border-blue-500", "bg-blue-600", "text-white");
        b.classList.add("border-slate-700", "text-slate-300");
      });
      btn.classList.add("active", "border-blue-500", "bg-blue-600", "text-white");
      btn.classList.remove("border-slate-700", "text-slate-300");
      state.compareRangeDays = parseInt(btn.dataset.crange, 10);
      if (state.currentCompareItems.length) {
        renderCompareChart(state.currentCompareItems, state.currentCompareDetails);
      } else {
        openCompareModal();
      }
    });
  });

  $("btnOpenCompare").addEventListener("click", openCompareModal);
  $("btnClearCompare").addEventListener("click", () => {
    state.compareCodes = [];
    renderCompareTray();
    renderTable();
  });
  $("cClose").addEventListener("click", closeCompareModal);
  $("compareModal").addEventListener("click", (e) => { if (e.target === $("compareModal")) closeCompareModal(); });

  $("mStarBtn").addEventListener("click", () => { if (state.currentModalCode) toggleWatch(state.currentModalCode); });
  $("mCopyLink").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      $("mCopyLink").textContent = "✅ 복사됨!";
      setTimeout(() => { $("mCopyLink").textContent = "🔗 링크 복사"; }, 1500);
    } catch {}
  });
  $("mMemoSave").addEventListener("click", () => {
    const code = state.currentModalCode;
    if (!code) return;
    if (!state.watchlist[code]) state.watchlist[code] = { memo: "", addedAt: new Date().toISOString().slice(0, 10) };
    state.watchlist[code].memo = $("mMemoInput").value.trim();
    saveWatchlist(state.watchlist);
    updateModalStar(code);
    renderTable();
  });

  $("btnExportWatch").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(state.watchlist, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    const objUrl = URL.createObjectURL(blob);
    a.href = objUrl;
    a.download = `watchlist_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
  });
  $("inpImportWatch").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      state.watchlist = { ...state.watchlist, ...JSON.parse(await file.text()) };
      saveWatchlist(state.watchlist);
      renderTable();
    } catch {
      alert("올바른 JSON 파일이 아닙니다.");
    }
  });

  function navigateModal(delta) {
    if ($("detailModal").classList.contains("hidden")) return;
    const list = state.lastFiltered || [];
    const idx = list.findIndex((x) => x.c === state.currentModalCode);
    const nextIdx = idx + delta;
    if (idx >= 0 && nextIdx >= 0 && nextIdx < list.length) {
      openDetail(list[nextIdx].c);
    }
  }

  $("mPrevStock")?.addEventListener("click", () => navigateModal(-1));
  $("mNextStock")?.addEventListener("click", () => navigateModal(1));

  // Independent collapse/expand toggles for the 3 top Market Pulse blocks
  const COLLAPSE_KEY = "stock_pulse_collapsed_v1";
  const collapsedState = loadJsonStorage(COLLAPSE_KEY, { idx: false, macro: false, internal: false });
  const sumIdMap = { idx: "sumIdx", macro: "sumMacro", internal: "sumInternal" };

  function renderCollapseState(key) {
    const isCollapsed = Boolean(collapsedState[key]);
    $(`secBody_${key}`)?.classList.toggle("hidden", isCollapsed);
    const arrow = document.querySelector(`[data-arrow-key="${key}"]`);
    if (arrow) arrow.textContent = isCollapsed ? "펼치기 ▼" : "접기 ▲";
    const sumEl = $(sumIdMap[key]);
    if (sumEl) sumEl.classList.toggle("hidden", !isCollapsed);
  }

  ["idx", "macro", "internal"].forEach((k) => renderCollapseState(k));

  document.querySelectorAll("[data-collapse-key]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.collapseKey;
      collapsedState[key] = !collapsedState[key];
      localStorage.setItem(COLLAPSE_KEY, JSON.stringify(collapsedState));
      renderCollapseState(key);
    });
  });

  $("mClose").addEventListener("click", closeModal);
  $("detailModal").addEventListener("click", (e) => { if (e.target === $("detailModal")) closeModal(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal();
      closeCompareModal();
    } else if (!$("detailModal").classList.contains("hidden") && document.activeElement?.tagName !== "INPUT") {
      if (e.key === "ArrowLeft") { e.preventDefault(); navigateModal(-1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); navigateModal(1); }
    }
  });

  // Theme toggle (Dark / Light)
  function applyTheme(mode) {
    const isLight = mode === "light";
    document.documentElement.classList.toggle("light", isLight);
    document.documentElement.classList.toggle("dark", !isLight);
    const btn = $("btnThemeToggle");
    if (btn) btn.textContent = isLight ? "🌙 다크" : "☀️ 라이트";
    localStorage.setItem("stock_analyzer_theme", mode);
  }
  applyTheme(localStorage.getItem("stock_analyzer_theme") || "dark");
  $("btnThemeToggle")?.addEventListener("click", () => {
    const next = document.documentElement.classList.contains("light") ? "dark" : "light";
    applyTheme(next);
    if (state.view === "macro") renderMacroCharts();
    if (!$("detailModal").classList.contains("hidden") && state.currentDetailPrices.length) {
      drawChart(state.currentDetailPrices, state.detailRangeDays);
    }
    if (!$("compareModal").classList.contains("hidden") && state.currentCompareItems.length) {
      renderCompareChart(state.currentCompareItems, state.currentCompareDetails);
    }
  });

  // Instant custom popover tooltip (delegated so dynamically rendered elements work too)
  (function initCustomTooltips() {
    const tipEl = $("customTooltip");
    if (!tipEl) return;

    function showTip(target) {
      const title = target.dataset.tipTitle || "";
      const body = target.dataset.tipBody || "";
      if (!title && !body) return;

      tipEl.innerHTML = `${title ? `<div class="tip-title">${esc(title)}</div>` : ""}<div>${esc(body).replace(/\n/g, "<br>")}</div>`;
      tipEl.classList.add("show");

      const rect = target.getBoundingClientRect();
      const tipRect = tipEl.getBoundingClientRect();
      let left = rect.left + rect.width / 2 - tipRect.width / 2;
      left = Math.max(10, Math.min(left, window.innerWidth - tipRect.width - 10));
      let top = rect.top - tipRect.height - 10;
      if (top < 10) top = rect.bottom + 10;
      tipEl.style.left = `${left}px`;
      tipEl.style.top = `${top}px`;
    }

    function hideTip() {
      tipEl.classList.remove("show");
    }

    document.addEventListener("mouseover", (e) => {
      const target = e.target.closest("[data-tip-body]");
      if (target) showTip(target);
    });
    document.addEventListener("mouseout", (e) => {
      const target = e.target.closest("[data-tip-body]");
      if (target && !target.contains(e.relatedTarget)) hideTip();
    });
    document.addEventListener("click", (e) => {
      const dot = e.target.closest(".info-dot[data-tip-body]");
      if (dot) {
        e.stopPropagation();
        showTip(dot);
      } else {
        hideTip();
      }
    });
    window.addEventListener("scroll", hideTip, true);
  })();

  loadInitialData();
})();
