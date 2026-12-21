(() => {
  const WATCHLIST_KEY = "stock_analyzer_watchlist_v1";

  const PRESET_DESC = {
    growth:
      "ROE ≥ 12%, 매출 3Y CAGR ≥ 10%, 영업이익 3Y CAGR ≥ 15%, 연속 흑자 ≥ 3년, 부채비율 ≤ 150%, 금융·자본잠식·최근 30일 위험공시 제외",
    fallen_quality:
      "52주 고점 대비 MDD ≤ -25%, ROE ≥ 8%, 연속 흑자 ≥ 3년, 유동비율 ≥ 100%, 최근 90일 위험공시 0건 (우량주 일시 급락 후보)",
    undervalued_band:
      "10년 역사적 PBR 백분위 하위 25% 이내, 5년 평균 ROE ≥ 10%, 연속 흑자 ≥ 4년, 최근 90일 위험공시 0건",
    watchlist: "★ 즐겨찾기한 관심종목만 모아봅니다. (브라우저에 자동 저장되며 JSON 백업/복원 가능)",
    all: "전체 종목을 대상으로 아래 커스텀 필터와 컬럼 정렬을 자유롭게 조합해 검색합니다.",
  };

  function loadWatchlist() {
    try {
      return JSON.parse(localStorage.getItem(WATCHLIST_KEY) || "{}");
    } catch {
      return {};
    }
  }

  function saveWatchlist(wl) {
    localStorage.setItem(WATCHLIST_KEY, JSON.stringify(wl));
    updateWatchCount();
  }

  const state = {
    view: "screener", // screener | sectors | macro
    country: "KR",
    preset: "growth",
    sectorFilter: null,
    search: "",
    sortKey: "oc3",
    sortDir: "desc",
    secSortKey: "avg_1m",
    secSortDir: "desc",
    macroRangeDays: 3650,
    page: 1,
    pageSize: 50,
    summary: null,
    macro: null,
    stocks: { KR: [], US: [] },
    watchlist: loadWatchlist(),
    detailCache: new Map(),
    detailChart: null,
    macroCharts: {},
    currentModalCode: null,
    currentDetailPrices: [],
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function updateWatchCount() {
    const cnt = Object.keys(state.watchlist).length;
    const el = $("watchCount");
    if (el) el.textContent = String(cnt);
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

  async function loadInitialData() {
    updateWatchCount();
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

      $("metaUpdated").textContent = `마지막 갱신: ${state.summary.generated_at}`;
      renderMacroPulse();
      renderOverview();
      renderTable();
      renderSectorTable();
    } catch (err) {
      $("metaUpdated").textContent = "데이터를 불러오지 못했습니다. (export-web-data 실행 필요)";
      console.error(err);
    }
  }

  function renderMacroPulse() {
    const cards = state.macro?.cards || {};

    // Top 5 Stock Market Indices Bar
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
          return `
            <div class="glass-card cursor-pointer px-3.5 py-2.5 hover:border-blue-500/60" data-goto-macro="1">
              <div class="flex items-center justify-between text-[11px] text-slate-400">
                <span class="font-semibold text-slate-300">${d.label}</span>
                <span>${c ? esc(c.date) : "-"}</span>
              </div>
              <div class="mt-1 flex items-baseline justify-between gap-2">
                <span class="text-base font-bold text-white">${c ? fmtNum(c.value, 2) : "-"}</span>
                <span class="text-xs font-semibold">${pctHtml(c?.pct_1d)}</span>
              </div>
              <div class="mt-0.5 text-[10px] text-slate-400">1개월 ${pctHtml(c?.pct_1m)}</div>
            </div>`;
        })
        .join("");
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
      { title: "CNN 공포·탐욕", val: fg ? `${fmtNum(fg.value, 0)} / 100` : "-", sub: fg ? `1M ${deltaBadge(fg.chg_1m)}` : "-", badge: fgLabel, cls: fgCls },
      { title: "VIX 공포지수", val: vix ? fmtNum(vix.value, 1) : "-", sub: vix ? `1D ${deltaBadge(vix.chg_1d)}` : "-", badge: vixLabel, cls: vixCls },
      { title: "원/달러 환율", val: fx ? fmtNum(fx.value, 1) + "원" : "-", sub: fx ? `1M ${deltaBadge(fx.chg_1m)}` : "-", badge: fx?.value >= 1400 ? "고환율" : "보통", cls: fx?.value >= 1400 ? "badge-risk" : "badge-normal" },
      { title: "미국 10Y 금리", val: us10 ? fmtNum(us10.value, 2) + "%" : "-", sub: us10 ? `1M ${deltaBadge(us10.chg_1m, "%p")}` : "-", badge: us10?.value >= 4.5 ? "고금리" : "중립", cls: us10?.value >= 4.5 ? "badge-risk" : "badge-normal" },
      { title: "미국 10Y-2Y", val: sp102 ? fmtNum(sp102.value, 2) + "%p" : "-", sub: sp102 ? `1M ${deltaBadge(sp102.chg_1m)}` : "-", badge: sp102?.value < 0 ? "역전" : "정상", cls: sp102?.value < 0 ? "badge-risk" : "badge-positive" },
      { title: "한·미 10Y 금리차", val: krus ? fmtNum(krus.value, 2) + "%p" : "-", sub: cards.KR_10Y ? `한10Y ${fmtNum(cards.KR_10Y.value, 2)}%` : "-", badge: krus?.value < 0 ? "역전" : "정상", cls: krus?.value < 0 ? "badge-earnings" : "badge-positive" },
      { title: "신용스트레스", val: hy ? fmtNum(hy.value, 1) : "-", sub: hy ? `1M ${deltaBadge(hy.chg_1m)}` : "-", badge: hyLabel, cls: hyCls },
      { title: "반도체 (SOX)", val: sox ? fmtNum(sox.value, 0) : "-", sub: sox ? `1D ${deltaBadge(sox.chg_1d)}` : "-", badge: "선행", cls: "badge-earnings" },
    ];

    $("macroPulseGrid").innerHTML = defs
      .map(
        (d) => `
        <div class="glass-card cursor-pointer p-2.5 hover:border-slate-600" data-goto-macro="1">
          <div class="flex items-center justify-between gap-1">
            <span class="truncate text-[10px] text-slate-400">${d.title}</span>
            <span class="${d.cls} shrink-0 rounded px-1 py-0.2 text-[9px]">${d.badge}</span>
          </div>
          <div class="mt-1 text-sm font-bold text-white">${d.val}</div>
          <div class="mt-0.5 text-[10px] text-slate-400">${d.sub}</div>
        </div>`
      )
      .join("");

    document.querySelectorAll("[data-goto-macro]").forEach((el) => {
      el.addEventListener("click", () => switchView("macro"));
    });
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
  }

  function filterStocks() {
    const list =
      state.preset === "watchlist"
        ? [...(state.stocks.KR || []), ...(state.stocks.US || [])]
        : state.stocks[state.country] || [];
    const q = state.search.trim().toLowerCase();

    return list.filter((x) => {
      if (state.sectorFilter) {
        const sec = x.sec || "기타/미분류";
        if (sec !== state.sectorFilter) return false;
      }
      if (q) {
        const hay = `${x.c} ${x.n} ${x.sec} ${x.mk}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }

      if (state.preset === "watchlist") {
        return Boolean(state.watchlist[x.c]);
      }
      if (state.preset === "growth") {
        return (
          x.fin === 0 &&
          x.imp === 0 &&
          x.rk30 === 0 &&
          x.roe !== null &&
          x.roe >= 12 &&
          x.rc3 !== null &&
          x.rc3 >= 10 &&
          x.oc3 !== null &&
          x.oc3 >= 15 &&
          (x.dr === null || x.dr <= 150) &&
          x.cpy >= 3
        );
      }
      if (state.preset === "fallen_quality") {
        return (
          x.fin === 0 &&
          x.imp === 0 &&
          x.rk90 === 0 &&
          x.mdd !== null &&
          x.mdd <= -25 &&
          x.roe !== null &&
          x.roe >= 8 &&
          x.cpy >= 3 &&
          (x.cr === null || x.cr >= 100)
        );
      }
      if (state.preset === "undervalued_band") {
        return (
          x.fin === 0 &&
          x.imp === 0 &&
          x.rk90 === 0 &&
          x.pbrp !== null &&
          x.pbrp <= 25 &&
          x.roe5 !== null &&
          x.roe5 >= 10 &&
          x.cpy >= 4
        );
      }

      const minRoe = parseFloat($("fMinRoe").value);
      const maxMdd = parseFloat($("fMaxMdd").value);
      const maxPbrPct = parseFloat($("fMaxPbrPct").value);
      const minRs = parseFloat($("fMinRs").value);
      const exclFin = $("fExclFin").checked;
      const exclRisk = $("fExclRisk").checked;

      if (exclFin && x.fin === 1) return false;
      if (exclRisk && (x.imp === 1 || x.rk90 > 0)) return false;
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
    if (state.preset === "all") {
      cf.classList.remove("hidden");
      cf.classList.add("grid");
    } else {
      cf.classList.add("hidden");
      cf.classList.remove("grid");
    }

    const isWatch = state.preset === "watchlist";
    $("btnExportWatch").classList.toggle("hidden", !isWatch);
    $("lblImportWatch").classList.toggle("hidden", !isWatch);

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

    $("resultCount").textContent = `${filtered.length.toLocaleString()}개 종목`;

    const totalPages = Math.max(1, Math.ceil(filtered.length / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    const start = (state.page - 1) * state.pageSize;
    const slice = filtered.slice(start, start + state.pageSize);

    const tbody = $("tableBody");
    if (!slice.length) {
      tbody.innerHTML =
        '<tr><td colspan="15" class="py-10 text-center text-slate-500">조건에 맞는 종목이 없습니다.</td></tr>';
    } else {
      tbody.innerHTML = slice
        .map((x) => {
          const starred = Boolean(state.watchlist[x.c]);
          const memo = state.watchlist[x.c]?.memo || "";
          return `
          <tr class="stock-row" data-code="${esc(x.c)}">
            <td class="py-2.5 text-center">
              <button class="star-toggle text-sm ${starred ? "text-amber-400" : "text-slate-600 hover:text-amber-300"}" data-star="${esc(x.c)}">${starred ? "★" : "☆"}</button>
            </td>
            <td class="py-2.5 pr-3">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-white">${esc(x.n)}</span>
                ${x.rk30 > 0 ? '<span class="badge-risk rounded px-1 text-[10px]">위험</span>' : ""}
                ${x.ps30 > 0 ? '<span class="badge-positive rounded px-1 text-[10px]">호재</span>' : ""}
              </div>
              <div class="text-[11px] text-slate-400">${esc(x.c)} · ${esc(x.mk)}${x.sec ? " · " + esc(x.sec) : ""}${memo ? ` · <span class="text-amber-300">${esc(memo)}</span>` : ""}</div>
            </td>
            <td class="px-2 py-2.5 text-right font-medium text-slate-100">${fmtPrice(x.p, x.cur)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.r1d)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.r1m)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.mdd)}</td>
            <td class="px-2 py-2.5 text-right font-semibold ${x.rs >= 80 ? "text-amber-400" : "text-slate-300"}">${fmtNum(x.rs, 0)}</td>
            <td class="px-2 py-2.5 text-right ${x.rsi !== null && x.rsi <= 30 ? "font-bold text-emerald-400" : "text-slate-300"}">${fmtNum(x.rsi, 0)}</td>
            <td class="px-2 py-2.5 text-right ${x.bb !== null && x.bb <= 10 ? "font-bold text-emerald-400" : "text-slate-400"}">${x.bb !== null ? fmtNum(x.bb, 0) + "%" : "-"}</td>
            <td class="px-2 py-2.5 text-right font-semibold ${x.roe >= 15 ? "text-emerald-400" : "text-slate-200"}">${fmtNum(x.roe, 1)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.rc3)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.oc3)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(x.per, 1)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(x.pbr, 2)}</td>
            <td class="pl-2 py-2.5 text-right ${x.pbrp !== null && x.pbrp <= 25 ? "font-bold text-amber-400" : "text-slate-300"}">${x.pbrp !== null ? fmtNum(x.pbrp, 0) + "%" : "-"}</td>
          </tr>`;
        })
        .join("");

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
    $("prevPage")?.addEventListener("click", () => {
      state.page -= 1;
      renderTable();
    });
    $("nextPage")?.addEventListener("click", () => {
      state.page += 1;
      renderTable();
    });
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
    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: "#020617" }, textColor: "#94a3b8" },
      grid: { vertLines: { color: "#1e293b" }, horzLines: { color: "#1e293b" } },
      width: container.clientWidth || 500,
      height: container.clientHeight || 256,
      timeScale: { borderColor: "#334155" },
      rightPriceScale: { borderColor: "#334155", visible: true },
      leftPriceScale: { borderColor: "#334155", visible: hasDualAxis },
    });
    state.macroCharts[containerId] = chart;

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
      container.innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-500">매크로 데이터를 수집 중입니다. (sync-macro 실행 필요)</div>';
      return;
    }
    chart.timeScale().fitContent();
  }

  function renderMacroCharts() {
    const d = state.macroRangeDays;
    renderMultiLineChart(
      "chartKrIndex",
      [
        { id: "KOSPI", color: "#fb7185", scale: "left" },
        { id: "KOSDAQ", color: "#38bdf8", scale: "right" },
      ],
      d
    );
    renderMultiLineChart(
      "chartUsIndex",
      [
        { id: "SP500", color: "#34d399", scale: "left" },
        { id: "NASDAQ", color: "#fbbf24", scale: "right" },
      ],
      d
    );
    renderMultiLineChart(
      "chartUsRates",
      [
        { id: "US_FED_RATE", color: "#fbbf24" },
        { id: "US_2Y", color: "#38bdf8" },
        { id: "US_10Y", color: "#fb7185" },
      ],
      d
    );
    renderMultiLineChart(
      "chartKrRates",
      [
        { id: "KR_BASE_RATE", color: "#34d399" },
        { id: "KR_10Y", color: "#38bdf8" },
        { id: "US_FED_RATE", color: "#fbbf24", width: 1 },
        { id: "KR_US_SPREAD", color: "#c084fc" },
      ],
      d
    );
    renderMultiLineChart(
      "chartFearCredit",
      [
        { id: "VIX", color: "#fb7185", scale: "left" },
        { id: "HY_SPREAD", color: "#fbbf24", scale: "left" },
        { id: "USD_KRW", color: "#38bdf8", scale: "right" },
      ],
      d
    );
    renderMultiLineChart(
      "chartCycle",
      [
        { id: "SOX", color: "#34d399", scale: "left" },
        { id: "COPPER_GOLD", color: "#fbbf24", scale: "right" },
      ],
      d
    );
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
      labels += `<text x="${cx}" y="${h - 8}" text-anchor="middle" fill="#94a3b8" font-size="10">${f.y}</text>`;
    });

    const poly =
      linePts.length > 1
        ? `<polyline fill="none" stroke="#fbbf24" stroke-width="2" points="${linePts.map((p) => `${p[0]},${p[1]}`).join(" ")}" />`
        : "";
    const dots = linePts
      .map(
        ([x, y, val]) =>
          `<circle cx="${x}" cy="${y}" r="3" fill="#fbbf24"><title>ROE: ${fmtNum(val, 1)}%</title></circle>`
      )
      .join("");

    el.innerHTML = `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" class="mx-auto">${bars}${poly}${dots}${labels}</svg>`;
  }

  function toggleWatch(code) {
    if (state.watchlist[code]) {
      delete state.watchlist[code];
    } else {
      state.watchlist[code] = { memo: "", addedAt: new Date().toISOString().slice(0, 10) };
    }
    saveWatchlist(state.watchlist);
    renderTable();
    if (state.currentModalCode === code) {
      updateModalStar(code);
    }
  }

  function updateModalStar(code) {
    const starred = Boolean(state.watchlist[code]);
    $("mStarBtn").textContent = starred ? "★" : "☆";
    $("mStarBtn").className = `text-xl leading-none ${starred ? "text-amber-400" : "text-slate-500 hover:text-amber-400"}`;
    $("mMemoInput").value = state.watchlist[code]?.memo || "";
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
    const sliced = prices.filter((p) => new Date(p.t) >= cutoff);

    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: "#020617" }, textColor: "#94a3b8" },
      grid: { vertLines: { color: "#1e293b" }, horzLines: { color: "#1e293b" } },
      width: container.clientWidth,
      height: container.clientHeight,
      timeScale: { borderColor: "#334155" },
      rightPriceScale: { borderColor: "#334155" },
    });
    state.detailChart = chart;

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#f87171",
      downColor: "#60a5fa",
      borderVisible: false,
      wickUpColor: "#f87171",
      wickDownColor: "#60a5fa",
    });

    candleSeries.setData(
      sliced.map((p) => ({ time: p.t, open: p.o, high: p.h, low: p.l, close: p.c }))
    );
    chart.timeScale().fitContent();
  }

  async function openDetail(code) {
    const allList = [...(state.stocks.KR || []), ...(state.stocks.US || [])];
    const stock = allList.find((x) => x.c === code);
    if (!stock) return;

    state.currentModalCode = code;
    updateModalStar(code);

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
      ["연속 흑자", `${stock.cpy}년`],
      ["위험공시(90일)", `${stock.rk90}건`],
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

    let detail = state.detailCache.get(code);
    if (!detail) {
      try {
        const res = await fetch(`./data/details/${encodeURIComponent(code)}.json`);
        if (res.ok) {
          detail = await res.json();
          state.detailCache.set(code, detail);
        }
      } catch (e) {
        console.error(e);
      }
    }

    if (!detail) {
      $("chartContainer").innerHTML = '<div class="flex h-full items-center justify-center text-xs text-slate-500">상세 데이터가 아직 생성되지 않았습니다.</div>';
      $("mFinChart").innerHTML = "";
      $("mFinBody").innerHTML = "";
      $("mDiscList").innerHTML = "";
      return;
    }

    state.currentDetailPrices = detail.prices || [];
    drawChart(state.currentDetailPrices, 3650);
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
                d.tag === "risk"
                  ? "badge-risk"
                  : d.tag === "positive"
                  ? "badge-positive"
                  : d.tag === "earnings"
                  ? "badge-earnings"
                  : "badge-normal";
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
      b.classList.toggle("bg-blue-600", active);
      b.classList.toggle("text-white", active);
      b.classList.toggle("text-slate-300", !active);
    });
    $("viewScreener").classList.toggle("hidden", viewName !== "screener");
    $("viewSectors").classList.toggle("hidden", viewName !== "sectors");
    $("viewMacro").classList.toggle("hidden", viewName !== "macro");

    if (viewName === "macro") {
      setTimeout(renderMacroCharts, 30);
    }
  }

  function closeModal() {
    $("detailModal").classList.add("hidden");
    $("detailModal").classList.remove("flex");
  }

  // Event wiring
  document.querySelectorAll(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  $("btnKR").addEventListener("click", () => {
    state.country = "KR";
    state.sectorFilter = null;
    state.page = 1;
    $("btnKR").classList.add("active");
    $("btnUS").classList.remove("active");
    renderOverview();
    renderTable();
    renderSectorTable();
  });

  $("btnUS").addEventListener("click", () => {
    state.country = "US";
    state.sectorFilter = null;
    state.page = 1;
    $("btnUS").classList.add("active");
    $("btnKR").classList.remove("active");
    renderOverview();
    renderTable();
    renderSectorTable();
  });

  $("searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    state.page = 1;
    if (state.view !== "screener") switchView("screener");
    renderTable();
  });

  $("clearSectorBtn").addEventListener("click", () => {
    state.sectorFilter = null;
    state.page = 1;
    renderTable();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.remove("active");
        b.classList.add("bg-slate-900", "text-slate-300");
      });
      btn.classList.add("active");
      btn.classList.remove("bg-slate-900", "text-slate-300");
      state.preset = btn.dataset.preset;
      state.page = 1;
      if (state.preset === "growth") {
        state.sortKey = "oc3";
        state.sortDir = "desc";
      } else if (state.preset === "fallen_quality") {
        state.sortKey = "mdd";
        state.sortDir = "asc";
      } else if (state.preset === "undervalued_band") {
        state.sortKey = "pbrp";
        state.sortDir = "asc";
      } else {
        state.sortKey = "mc";
        state.sortDir = "desc";
      }
      renderTable();
    });
  });

  ["fMinRoe", "fMaxMdd", "fMaxPbrPct", "fMinRs", "fExclFin", "fExclRisk"].forEach((id) => {
    $(id).addEventListener("input", () => {
      state.page = 1;
      renderTable();
    });
    $(id).addEventListener("change", () => {
      state.page = 1;
      renderTable();
    });
  });

  document.querySelectorAll("th.sortable:not(.sec-sort)").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      } else {
        state.sortKey = key;
        state.sortDir = ["mdd", "pbrp", "per", "pbr", "bb", "rsi"].includes(key) ? "asc" : "desc";
      }
      renderTable();
    });
  });

  document.querySelectorAll("th.sec-sort").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.secsort;
      if (state.secSortKey === key) {
        state.secSortDir = state.secSortDir === "desc" ? "asc" : "desc";
      } else {
        state.secSortKey = key;
        state.secSortDir = "desc";
      }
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
      drawChart(state.currentDetailPrices, parseInt(btn.dataset.range, 10));
    });
  });

  $("mStarBtn").addEventListener("click", () => {
    if (state.currentModalCode) toggleWatch(state.currentModalCode);
  });

  $("mMemoSave").addEventListener("click", () => {
    const code = state.currentModalCode;
    if (!code) return;
    if (!state.watchlist[code]) {
      state.watchlist[code] = { memo: "", addedAt: new Date().toISOString().slice(0, 10) };
    }
    state.watchlist[code].memo = $("mMemoInput").value.trim();
    saveWatchlist(state.watchlist);
    updateModalStar(code);
    renderTable();
  });

  $("btnExportWatch").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(state.watchlist, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `watchlist_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
  });

  $("inpImportWatch").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
      state.watchlist = { ...state.watchlist, ...parsed };
      saveWatchlist(state.watchlist);
      renderTable();
    } catch {
      alert("올바른 JSON 파일이 아닙니다.");
    }
  });

  $("mClose").addEventListener("click", closeModal);
  $("detailModal").addEventListener("click", (e) => {
    if (e.target === $("detailModal")) closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
  });

  loadInitialData();
})();
