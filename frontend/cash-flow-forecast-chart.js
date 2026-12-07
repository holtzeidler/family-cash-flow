/**
 * Collapsible Cash Flow Forecast chart helpers.
 * Reads the same calendar-month-daily end balances the calendar uses — never a separate forecast engine.
 */

const CFF_RANGE_PRESETS = Object.freeze({
  "30d": { key: "30d", label: "30 days", kind: "days", days: 30 },
  "90d": { key: "90d", label: "90 days", kind: "days", days: 90 },
  "6m": { key: "6m", label: "6 months", kind: "months", months: 6 },
  "1y": { key: "1y", label: "1 year", kind: "months", months: 12 },
});

const CFF_DEFAULT_RANGE = "30d";
const CFF_COLLAPSED_KEY = "familyCashFlow_cffChartCollapsed";

function cffPad2(n) {
  return String(n).padStart(2, "0");
}

function cffAddDays(iso, days) {
  const p = String(iso || "").split("-").map(Number);
  if (p.length < 3 || !Number.isFinite(p[0]) || !Number.isFinite(p[1]) || !Number.isFinite(p[2])) return "";
  const d = new Date(Date.UTC(p[0], p[1] - 1, p[2] + Number(days || 0)));
  return `${d.getUTCFullYear()}-${cffPad2(d.getUTCMonth() + 1)}-${cffPad2(d.getUTCDate())}`;
}

/** Add calendar months with day-of-month clamp (e.g. Jan 31 + 1m → Feb 28/29). */
function cffAddMonths(iso, months) {
  const p = String(iso || "").split("-").map(Number);
  if (p.length < 3 || !Number.isFinite(p[0]) || !Number.isFinite(p[1]) || !Number.isFinite(p[2])) return "";
  const y0 = p[0];
  const m0 = p[1] - 1;
  const day = p[2];
  const total = m0 + Number(months || 0);
  const y = y0 + Math.floor(total / 12);
  const m = ((total % 12) + 12) % 12;
  const dim = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  const d = Math.min(day, dim);
  return `${y}-${cffPad2(m + 1)}-${cffPad2(d)}`;
}

function cffNormalizeRangeKey(key) {
  const k = String(key || "").trim();
  if (k === "custom") return "custom";
  return CFF_RANGE_PRESETS[k] ? k : CFF_DEFAULT_RANGE;
}

/** Contextual loading copy for period switches (ellipsis character). */
function cffLoadingMessage(rangeKey) {
  const raw = String(rangeKey || "").trim();
  if (raw === "custom") return "Updating forecast…";
  const key = cffNormalizeRangeKey(raw);
  switch (key) {
    case "30d":
      return "Loading 30-day forecast…";
    case "90d":
      return "Loading 90-day forecast…";
    case "6m":
      return "Loading 6-month forecast…";
    case "1y":
      return "Loading 1-year forecast…";
    default:
      return "Loading forecast…";
  }
}

function cffIsoDate(iso) {
  const value = String(iso || "").slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : "";
}

/**
 * Custom stays custom. Preset keys stay preset keys.
 * Both custom dates are part of the token so two ranges never share a cache entry.
 */
function cffCacheRangeToken(rangeKey, startIso, endIso) {
  if (String(rangeKey || "").trim() === "custom") {
    return `custom|${cffIsoDate(startIso)}|${cffIsoDate(endIso)}`;
  }
  return cffNormalizeRangeKey(rangeKey);
}

/**
 * Inclusive custom window inside today … the 1-year horizon, including a single day.
 * Does not calculate a forecast. Callers fetch only after this returns ok.
 */
function cffValidateCustomRange(todayIso, startIso, endIso) {
  const horizon = cffRangeForPreset(todayIso, "1y");
  const start = cffIsoDate(startIso);
  const end = cffIsoDate(endIso);
  if (!horizon.startIso || !horizon.endIso || horizon.key !== "1y") {
    return { ok: false, message: "Forecast dates are unavailable." };
  }
  if (!start || !end) return { ok: false, message: "Enter a From date and a To date." };
  if (end < start) return { ok: false, message: "To date must be on or after the From date." };
  if (start < horizon.startIso || end > horizon.endIso) {
    return { ok: false, message: "Choose dates from today through the 1-year forecast." };
  }
  return { ok: true, startIso: start, endIso: end, horizonStart: horizon.startIso, horizonEnd: horizon.endIso };
}

function cffFormatAppliedRange(startIso, endIso) {
  const fmt = (iso) => {
    const p = String(iso || "").split("-").map(Number);
    if (p.length < 3 || p.some((n) => !Number.isFinite(n))) return "";
    const d = new Date(Date.UTC(p[0], p[1] - 1, p[2]));
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  };
  const a = fmt(startIso);
  const b = fmt(endIso);
  if (!a || !b) return "";
  if (String(startIso).slice(0, 10) === String(endIso).slice(0, 10)) return a;
  return `${a} – ${b}`;
}

/**
 * Inclusive window starting at todayIso for a preset.
 * Day presets: N calendar days inclusive (today … today+N-1).
 * Month presets: today … (today + M months) − 1 day.
 */
function cffRangeForPreset(todayIso, rangeKey) {
  const key = cffNormalizeRangeKey(rangeKey);
  const preset = CFF_RANGE_PRESETS[key];
  const startIso = String(todayIso || "").slice(0, 10);
  if (key === "custom") {
    return { key: "custom", label: "Custom", startIso: "", endIso: "" };
  }
  if (!/^\d{4}-\d{2}-\d{2}$/.test(startIso) || !preset) {
    return { key: CFF_DEFAULT_RANGE, label: CFF_RANGE_PRESETS[CFF_DEFAULT_RANGE].label, startIso: "", endIso: "" };
  }
  let endIso = "";
  if (preset.kind === "days") {
    endIso = cffAddDays(startIso, preset.days - 1);
  } else {
    endIso = cffAddDays(cffAddMonths(startIso, preset.months), -1);
  }
  return { key, label: preset.label, startIso, endIso };
}

function cffRowEnd(row) {
  if (!row || row.end == null) return null;
  const n = Number(row.end);
  return Number.isFinite(n) ? n : null;
}

/** Build ordered series points from a Map/object of calendar daily rows ({end}). */
function cffPointsFromRows(rows, startIso, endIso) {
  const out = [];
  if (!startIso || !endIso || endIso < startIso) return out;
  let iso = startIso;
  for (let guard = 0; guard < 800; guard++) {
    if (iso > endIso) break;
    const row =
      rows && typeof rows.get === "function"
        ? rows.get(iso)
        : rows && typeof rows === "object"
          ? rows[iso]
          : null;
    const end = cffRowEnd(row);
    if (end != null) out.push({ date: iso, end });
    iso = cffAddDays(iso, 1);
    if (!iso) break;
  }
  return out;
}

function cffSummarizePoints(points) {
  const list = Array.isArray(points) ? points : [];
  if (!list.length) {
    return {
      ending: null,
      endingDate: null,
      lowest: null,
      lowestDate: null,
      hasNegative: false,
      crossesOrTouchesZero: false,
    };
  }
  const endingPoint = list[list.length - 1];
  let lowestPoint = list[0];
  let hasNegative = Number(list[0].end) < 0;
  for (let i = 1; i < list.length; i++) {
    const p = list[i];
    if (Number(p.end) < Number(lowestPoint.end)) lowestPoint = p;
    if (Number(p.end) < 0) hasNegative = true;
  }
  const crossesOrTouchesZero =
    hasNegative || list.some((p) => Number(p.end) === 0) ||
    (list.some((p) => Number(p.end) > 0) && list.some((p) => Number(p.end) < 0));
  return {
    ending: Number(endingPoint.end),
    endingDate: endingPoint.date,
    lowest: Number(lowestPoint.end),
    lowestDate: lowestPoint.date,
    hasNegative,
    crossesOrTouchesZero,
  };
}

function cffFormatMoney(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "—";
  const abs = Math.abs(v);
  const body = abs.toLocaleString(undefined, {
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
  return v < 0 ? `−$${body}` : `$${body}`;
}

function cffFormatAxisDate(iso) {
  const p = String(iso || "").split("-").map(Number);
  if (p.length < 3) return String(iso || "");
  const d = new Date(Date.UTC(p[0], p[1] - 1, p[2]));
  if (Number.isNaN(d.getTime())) return String(iso || "");
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
}

function cffFormatMetricDate(iso) {
  const p = String(iso || "").split("-").map(Number);
  if (p.length < 3) return "";
  const d = new Date(Date.UTC(p[0], p[1] - 1, p[2]));
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
}

function cffReadCollapsedPreference(storage) {
  try {
    const store = storage || (typeof localStorage !== "undefined" ? localStorage : null);
    if (!store) return false;
    return store.getItem(CFF_COLLAPSED_KEY) === "1";
  } catch (_) {
    return false;
  }
}

function cffWriteCollapsedPreference(collapsed, storage) {
  try {
    const store = storage || (typeof localStorage !== "undefined" ? localStorage : null);
    if (!store) return;
    store.setItem(CFF_COLLAPSED_KEY, collapsed ? "1" : "0");
  } catch (_) {}
}

/** Lowest-point marker: amber caution when >= 0; danger red only below zero. */
function cffLowestMarkerColor(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return "rgba(167, 55, 68, 0.95)";
  return "rgba(180, 120, 20, 0.95)";
}

/**
 * Ensure the period's final index appears on a category axis when space allows.
 * @param {number[]} tickValues existing tick indices (ascending)
 * @param {number} lastIdx final series index
 * @returns {number[]}
 */
function cffEnsureFinalAxisTick(tickValues, lastIdx) {
  const last = Number(lastIdx);
  if (!Number.isFinite(last) || last < 0) return Array.isArray(tickValues) ? tickValues.slice() : [];
  const ticks = Array.isArray(tickValues)
    ? tickValues.map((v) => Number(v)).filter((v) => Number.isFinite(v) && v >= 0)
    : [];
  if (!ticks.length) return [last];
  if (ticks[ticks.length - 1] === last) return ticks;
  const prev = ticks[ticks.length - 1];
  const gap = last - prev;
  const minGap = Math.max(2, Math.floor((last + 1) / 10));
  if (gap >= minGap) {
    ticks.push(last);
    return ticks;
  }
  if (gap > 0) {
    ticks[ticks.length - 1] = last;
  }
  return ticks;
}

/**
 * Draw / update the Chart.js instance. Caller owns lifecycle of `instanceRef.current`.
 * @returns chart instance or null
 */
function cffDrawChart(ChartCtor, canvas, points, summary, instanceRef) {
  if (!canvas || typeof ChartCtor !== "function") return null;
  const emptyEl = canvas.parentElement && canvas.parentElement.querySelector
    ? canvas.parentElement.querySelector(".cff-chart__empty, #cffChartEmpty")
    : null;

  if (instanceRef && instanceRef.current) {
    try {
      instanceRef.current.destroy();
    } catch (_) {}
    instanceRef.current = null;
  }

  if (!points || points.length < 1) {
    if (emptyEl) {
      emptyEl.hidden = false;
      emptyEl.textContent = "No forecast data for this range.";
    }
    return null;
  }
  if (emptyEl) {
    emptyEl.hidden = true;
    emptyEl.textContent = "";
  }

  const labels = points.map((p) => p.date);
  const values = points.map((p) => Number(p.end));
  const showZero = !!(summary && summary.crossesOrTouchesZero);
  let lowIdx = 0;
  for (let i = 1; i < values.length; i++) {
    if (values[i] < values[lowIdx]) lowIdx = i;
  }
  const lowColor = cffLowestMarkerColor(values[lowIdx]);
  const brandLine = "rgba(11, 61, 46, 0.96)";
  const brandNeg = "rgba(167, 55, 68, 0.9)";

  const datasets = [
    {
      label: "Projected balance",
      data: values,
      borderColor: brandLine,
      backgroundColor: (context) => {
        const chart = context.chart;
        const { ctx, chartArea, scales } = chart;
        if (!chartArea || !scales?.y) return "rgba(11, 61, 46, 0.08)";
        const y0 = scales.y.getPixelForValue(0);
        const top = chartArea.top;
        const bottom = chartArea.bottom;
        const g = ctx.createLinearGradient(0, top, 0, bottom);
        const span = bottom - top || 1;
        let t = (y0 - top) / span;
        if (!Number.isFinite(t)) t = 0.5;
        t = Math.max(0, Math.min(1, t));
        // Subtle brand green fill above zero; soft danger tint only below zero.
        g.addColorStop(0, "rgba(11, 61, 46, 0.16)");
        g.addColorStop(Math.max(0, t - 0.02), "rgba(11, 61, 46, 0.06)");
        g.addColorStop(t, "rgba(11, 61, 46, 0.04)");
        if (showZero && t < 1) {
          g.addColorStop(t, "rgba(167, 55, 68, 0.05)");
          g.addColorStop(1, "rgba(167, 55, 68, 0.1)");
        } else {
          g.addColorStop(1, "rgba(11, 61, 46, 0.03)");
        }
        return g;
      },
      borderWidth: 2.5,
      fill: true,
      tension: 0,
      pointRadius: values.map((_, i) => (i === lowIdx ? 3.75 : 0)),
      pointHoverRadius: 4.5,
      pointBackgroundColor: values.map((_, i) => (i === lowIdx ? lowColor : "rgba(11, 61, 46, 0)")),
      pointBorderColor: values.map((_, i) => (i === lowIdx ? "#fff" : "rgba(11, 61, 46, 0)")),
      pointBorderWidth: values.map((_, i) => (i === lowIdx ? 1.5 : 0)),
      segment: {
        borderColor: (ctx) => {
          const mid = (Number(ctx.p0.parsed.y) + Number(ctx.p1.parsed.y)) / 2;
          return mid >= 0 ? brandLine : brandNeg;
        },
      },
    },
  ];
  if (showZero) {
    datasets.push({
      label: "Zero",
      data: labels.map(() => 0),
      borderColor: "rgba(100, 116, 139, 0.5)",
      borderWidth: 1,
      borderDash: [4, 4],
      pointRadius: 0,
      fill: false,
      tension: 0,
    });
  }

  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const chart = new ChartCtor(ctx, {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      layout: { padding: { top: 4, right: 2, bottom: 0, left: 0 } },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: (items) => {
              const i = items[0]?.dataIndex ?? 0;
              return cffFormatAxisDate(labels[i]);
            },
            label: (item) => {
              if (item.dataset.label === "Zero") return " Zero";
              return ` ${cffFormatMoney(item.parsed.y)}`;
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false, drawTicks: false },
          afterBuildTicks(axis) {
            try {
              const lastIdx = labels.length - 1;
              const current = (axis.ticks || []).map((t) => Number(t.value));
              const next = cffEnsureFinalAxisTick(current, lastIdx);
              axis.ticks = next.map((value) => ({ value }));
            } catch (_) {}
          },
          ticks: {
            autoSkip: true,
            maxTicksLimit: 7,
            maxRotation: 0,
            font: { size: 11 },
            callback(tickValue) {
              const lbl = typeof tickValue === "number" ? labels[tickValue] : tickValue;
              return lbl ? cffFormatAxisDate(String(lbl)) : "";
            },
          },
        },
        y: {
          grid: { color: "rgba(0,0,0,0.04)", drawBorder: false },
          ticks: {
            maxTicksLimit: 4,
            font: { size: 11 },
            callback: (value) => cffFormatMoney(value),
          },
        },
      },
    },
  });
  if (instanceRef) instanceRef.current = chart;
  return chart;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    CFF_RANGE_PRESETS,
    CFF_DEFAULT_RANGE,
    CFF_COLLAPSED_KEY,
    cffAddDays,
    cffAddMonths,
    cffNormalizeRangeKey,
    cffLoadingMessage,
    cffCacheRangeToken,
    cffValidateCustomRange,
    cffFormatAppliedRange,
    cffRangeForPreset,
    cffPointsFromRows,
    cffSummarizePoints,
    cffFormatMoney,
    cffFormatAxisDate,
    cffFormatMetricDate,
    cffReadCollapsedPreference,
    cffWriteCollapsedPreference,
    cffLowestMarkerColor,
    cffEnsureFinalAxisTick,
    cffDrawChart,
  };
}

if (typeof window !== "undefined") {
  window.BalanceWhizCashFlowForecastChart = {
    CFF_RANGE_PRESETS,
    CFF_DEFAULT_RANGE,
    CFF_COLLAPSED_KEY,
    cffAddDays,
    cffAddMonths,
    cffNormalizeRangeKey,
    cffLoadingMessage,
    cffCacheRangeToken,
    cffValidateCustomRange,
    cffFormatAppliedRange,
    cffRangeForPreset,
    cffPointsFromRows,
    cffSummarizePoints,
    cffFormatMoney,
    cffFormatAxisDate,
    cffFormatMetricDate,
    cffReadCollapsedPreference,
    cffWriteCollapsedPreference,
    cffLowestMarkerColor,
    cffEnsureFinalAxisTick,
    cffDrawChart,
  };
}
