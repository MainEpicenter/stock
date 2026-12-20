(() => {
  const PRESET_DESC = {
    growth:
      "ROE ≥ 12%, 매출 3Y CAGR ≥ 10%, 영업이익 3Y CAGR ≥ 15%, 연속 흑자 ≥ 3년, 부채비율 ≤ 150%, 금융·자본잠식·최근 30일 위험공시 제외",
    fallen_quality:
      "52주 고점 대비 MDD ≤ -25%, ROE ≥ 8%, 연속 흑자 ≥ 3년, 유동비율 ≥ 100%, 최근 90일 위험공시 0건 (우량주 일시 급락 후보)",
    undervalued_band:
      "10년 역사적 PBR 백분위 하위 25% 이내, 5년 평균 ROE ≥ 10%, 연속 흑자 ≥ 4년, 최근 90일 위험공시 0건",
    all: "전체 종목을 대상으로 아래 커스텀 필터와 컬럼 정렬을 자유롭게 조합해 검색합니다.",
  };

  const state = {
    country: "KR",
    preset: "growth",
    search: "",
    sortKey: "oc3",
    sortDir: "desc",
    page: 1,
    pageSize: 50,
    summary: null,
    stocks: { KR: [], US: [] },
    detailCache: new Map(),
    chart: null,
    currentDetailPrices: [],
  };

  const $ = (id) => document.getElementById(id);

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

  async function loadInitialData() {
    try {
      const [sumRes, krRes, usRes] = await Promise.all([
        fetch("./data/summary.json"),
        fetch("./data/stocks_kr.json"),
        fetch("./data/stocks_us.json"),
      ]);
      state.summary = await sumRes.json();
      state.stocks.KR = await krRes.json();
      state.stocks.US = await usRes.json();

      $("metaUpdated").textContent = `마지막 갱신: ${state.summary.generated_at}`;
      renderOverview();
      renderTable();
    } catch (err) {
      $("metaUpdated").textContent = "데이터를 불러오지 못했습니다. (export-web-data 실행 필요)";
      console.error(err);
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
    $("statAvgRet").innerHTML = `${pctHtml(info.avg_1d)} <span class="text-slate-500">/</span> ${pctHtml(info.avg_1m)}`;

    const topSec = (info.top_sectors || []).slice(0, 3);
    $("statTopSectors").innerHTML = topSec.length
      ? topSec
          .map(
            (s) =>
              `<div class="flex justify-between gap-2"><span class="truncate text-slate-300">${s.sector}</span>${pctHtml(s.avg_1m)}</div>`
          )
          .join("")
      : '<span class="text-slate-500">섹터 데이터 집계 중</span>';
  }

  function filterStocks() {
    const list = state.stocks[state.country] || [];
    const q = state.search.trim().toLowerCase();

    return list.filter((x) => {
      if (q) {
        const hay = `${x.c} ${x.n} ${x.sec} ${x.mk}`.toLowerCase();
        if (!hay.includes(q)) return false;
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

      // Custom filter mode ('all')
      const minRoe = parseFloat($("fMinRoe").value);
      const maxMdd = parseFloat($("fMaxMdd").value);
      const maxPbrPct = parseFloat($("fMaxPbrPct").value);
      const maxPer = parseFloat($("fMaxPer").value);
      const exclFin = $("fExclFin").checked;
      const exclRisk = $("fExclRisk").checked;

      if (exclFin && x.fin === 1) return false;
      if (exclRisk && (x.imp === 1 || x.rk90 > 0)) return false;
      if (!Number.isNaN(minRoe) && (x.roe === null || x.roe < minRoe)) return false;
      if (!Number.isNaN(maxMdd) && (x.mdd === null || x.mdd > maxMdd)) return false;
      if (!Number.isNaN(maxPbrPct) && (x.pbrp === null || x.pbrp > maxPbrPct)) return false;
      if (!Number.isNaN(maxPer) && (x.per === null || x.per <= 0 || x.per > maxPer)) return false;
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
        '<tr><td colspan="14" class="py-10 text-center text-slate-500">조건에 맞는 종목이 없습니다.</td></tr>';
    } else {
      tbody.innerHTML = slice
        .map(
          (x) => `
          <tr class="stock-row" data-code="${x.c}">
            <td class="py-2.5 pr-3">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-white">${x.n}</span>
                ${x.rk30 > 0 ? '<span class="badge-risk rounded px-1 py-0.2 text-[10px]">위험공시</span>' : ""}
                ${x.ps30 > 0 ? '<span class="badge-positive rounded px-1 py-0.2 text-[10px]">호재</span>' : ""}
              </div>
              <div class="text-[11px] text-slate-400">${x.c} · ${x.mk}${x.sec ? " · " + x.sec : ""}</div>
            </td>
            <td class="px-2 py-2.5 text-right font-medium text-slate-100">${fmtPrice(x.p, x.cur)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.r1d)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.r1m)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.mdd)}</td>
            <td class="px-2 py-2.5 text-right ${x.rsi !== null && x.rsi <= 30 ? "font-bold text-emerald-400" : "text-slate-300"}">${fmtNum(x.rsi, 1)}</td>
            <td class="px-2 py-2.5 text-right font-semibold ${x.roe >= 15 ? "text-emerald-400" : "text-slate-200"}">${fmtNum(x.roe, 1)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(x.roe5, 1)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.rc3)}</td>
            <td class="px-2 py-2.5 text-right">${pctHtml(x.oc3)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(x.per, 1)}</td>
            <td class="px-2 py-2.5 text-right text-slate-300">${fmtNum(x.pbr, 2)}</td>
            <td class="px-2 py-2.5 text-right ${x.pbrp !== null && x.pbrp <= 25 ? "font-bold text-amber-400" : "text-slate-300"}">${x.pbrp !== null ? fmtNum(x.pbrp, 0) + "%" : "-"}</td>
            <td class="pl-2 py-2.5 text-right text-slate-400">${fmtNum(x.dr, 0)}</td>
          </tr>`
        )
        .join("");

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

  function drawChart(prices, daysRange) {
    const container = $("chartContainer");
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
    state.chart = chart;
  }

  async function openDetail(code) {
    const stock = (state.stocks[state.country] || []).find((x) => x.c === code);
    if (!stock) return;

    $("mTitle").textContent = `${stock.n} (${stock.c})`;
    $("mBadge").textContent = `${stock.mk} · ${stock.cur}`;
    $("mSub").textContent = `${stock.sec || "섹터 정보 없음"} | 기준일: ${stock.dt} | 시가총액: ${fmtBigAmount(stock.mc, stock.cur)}`;

    const kpis = [
      ["현재가", fmtPrice(stock.p, stock.cur)],
      ["52주 MDD", pctHtml(stock.mdd)],
      ["RSI(14)", fmtNum(stock.rsi, 1)],
      ["ROE / 5Y평균", `${fmtNum(stock.roe, 1)}% / ${fmtNum(stock.roe5, 1)}%`],
      ["매출/영익 3Y", `${pctHtml(stock.rc3)} / ${pctHtml(stock.oc3)}`],
      ["PER / PBR", `${fmtNum(stock.per, 1)} / ${fmtNum(stock.pbr, 2)}`],
      ["PEG", fmtNum(stock.peg, 2)],
      ["10Y PBR 밴드", stock.pbrp !== null ? `${fmtNum(stock.pbrp, 0)}%` : "-"],
      ["부채 / 유동비율", `${fmtNum(stock.dr, 0)}% / ${fmtNum(stock.cr, 0)}%`],
      ["연속 흑자", `${stock.cpy}년`],
      ["최근 1개월", pctHtml(stock.r1m)],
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
      $("mFinBody").innerHTML = "";
      $("mDiscList").innerHTML = "";
      return;
    }

    state.currentDetailPrices = detail.prices || [];
    drawChart(state.currentDetailPrices, 3650);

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
    if (state.country === "KR") {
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
              const tagLabel = d.rsn || d.tag;
              return `
                <a href="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${d.no}" target="_blank" rel="noopener"
                   class="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs hover:border-slate-600">
                  <div class="flex items-center gap-2 truncate">
                    <span class="${badgeCls} shrink-0 rounded px-1.5 py-0.5 text-[10px]">${tagLabel}</span>
                    <span class="truncate text-slate-200">${d.nm}</span>
                  </div>
                  <span class="shrink-0 text-[11px] text-slate-500">${d.dt}</span>
                </a>`;
            })
            .join("")
        : '<div class="text-xs text-slate-500">최근 공시가 없습니다.</div>';
    } else {
      $("mDiscSection").classList.add("hidden");
    }
  }

  function closeModal() {
    $("detailModal").classList.add("hidden");
    $("detailModal").classList.remove("flex");
  }

  // Event wiring
  $("btnKR").addEventListener("click", () => {
    state.country = "KR";
    state.page = 1;
    $("btnKR").classList.add("active");
    $("btnUS").classList.remove("active");
    renderOverview();
    renderTable();
  });

  $("btnUS").addEventListener("click", () => {
    state.country = "US";
    state.page = 1;
    $("btnUS").classList.add("active");
    $("btnKR").classList.remove("active");
    renderOverview();
    renderTable();
  });

  $("searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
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

  ["fMinRoe", "fMaxMdd", "fMaxPbrPct", "fMaxPer", "fExclFin", "fExclRisk"].forEach((id) => {
    $(id).addEventListener("input", () => {
      state.page = 1;
      renderTable();
    });
    $(id).addEventListener("change", () => {
      state.page = 1;
      renderTable();
    });
  });

  document.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      } else {
        state.sortKey = key;
        state.sortDir = key === "mdd" || key === "pbrp" || key === "per" || key === "pbr" ? "asc" : "desc";
      }
      renderTable();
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

  $("mClose").addEventListener("click", closeModal);
  $("detailModal").addEventListener("click", (e) => {
    if (e.target === $("detailModal")) closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
  });

  loadInitialData();
})();
