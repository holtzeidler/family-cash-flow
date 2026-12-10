/**
 * What If? lays one hypothetical expense over the authoritative Forecast daily balances.
 *
 * Everything here is a pure function of its arguments: it never reads or writes the app, the network,
 * storage, transactions, balances or saved forecasts. The scenario exists only in memory.
 *
 * How the Forecast engine treats balances (calendar-month-daily rows):
 *   - each day's end balance = previous day's end + that day's flows,
 *   - except that a verified balance (checkpoint) replaces the end balance on its day.
 * A real expense paid on day P therefore lowers every end balance from P up to, but not including, the
 * next verified day; the verified balance on that day absorbs it and the carry restarts from the verified
 * amount. The scenario follows exactly the same rule, so it matches what the engine itself would show.
 * A verified balance on the payment day itself already sets that day's end balance, so an expense dated
 * that day changes nothing, exactly as a real transaction entered on that day would.
 *
 * Money is compared in whole cents. Dates are calendar days (YYYY-MM-DD), never elapsed hours.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.BwWhatIf = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Shortest first: automatic extension picks the first range that includes the payment date.
  var RANGES = [
    { id: "30", days: 30, label: "Next 30 days" },
    { id: "60", days: 60, label: "Next 60 days" },
    { id: "90", days: 90, label: "Next 90 days" },
    { id: "6m", months: 6, label: "Next 6 months" },
    { id: "12m", months: 12, label: "Next 12 months" },
  ];
  var DEFAULT_RANGE = "90";
  var MAX_AMOUNT_CENTS = 100000000000; // $1,000,000,000.00
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  // ---- calendar days -------------------------------------------------------------------------
  function dayNumber(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso == null ? "" : iso).slice(0, 10));
    if (!m) return NaN;
    var y = Number(m[1]);
    var mo = Number(m[2]);
    var d = Number(m[3]);
    var ms = Date.UTC(y, mo - 1, d);
    var chk = new Date(ms);
    if (chk.getUTCFullYear() !== y || chk.getUTCMonth() !== mo - 1 || chk.getUTCDate() !== d) return NaN;
    return Math.round(ms / 864e5);
  }

  function isoFromDayNumber(n) {
    return new Date(n * 864e5).toISOString().slice(0, 10);
  }

  function addDays(iso, delta) {
    var n = dayNumber(iso);
    return Number.isFinite(n) ? isoFromDayNumber(n + delta) : "";
  }

  function normalizeIso(raw) {
    var s = String(raw == null ? "" : raw).slice(0, 10);
    return Number.isFinite(dayNumber(s)) ? s : "";
  }

  // ---- money in whole cents --------------------------------------------------------------------
  /** A balance as returned by the API (string or number) to integer cents, or null when unusable. */
  function moneyToCents(v) {
    if (typeof v === "number") {
      if (!Number.isFinite(v)) return null;
      return Math.round(v * 100 + (v < 0 ? -1e-7 : 1e-7));
    }
    if (typeof v !== "string") return null;
    var m = /^\s*(-)?(\d+)(?:\.(\d+))?\s*$/.exec(v);
    if (!m) return null;
    var frac = (m[3] || "") + "000";
    var cents = Number(m[2]) * 100 + Number(frac.slice(0, 2));
    if (Number(frac.charAt(2)) >= 5) cents += 1;
    if (!Number.isSafeInteger(cents)) return null;
    return m[1] ? -cents : cents;
  }

  /** What the customer typed ("250", "$1,250.50") to positive whole cents. */
  function parseAmount(raw) {
    var s = String(raw == null ? "" : raw).replace(/[\s,$]/g, "");
    if (!s) return { ok: false, reason: "empty" };
    var m = /^(\d+)(?:\.(\d{0,2}))?$/.exec(s) || /^\.(\d{1,2})$/.exec(s);
    if (!m) return { ok: false, reason: "invalid" };
    var cents;
    if (s.charAt(0) === ".") cents = Number((m[1] + "0").slice(0, 2));
    else cents = Number(m[1]) * 100 + Number(((m[2] || "") + "00").slice(0, 2));
    if (!Number.isSafeInteger(cents) || cents <= 0) return { ok: false, reason: cents === 0 ? "zero" : "invalid" };
    if (cents > MAX_AMOUNT_CENTS) return { ok: false, reason: "toolarge" };
    return { ok: true, cents: cents };
  }

  function fmtCents(cents) {
    var abs = Math.abs(cents);
    var whole = Math.floor(abs / 100);
    var frac = String(abs % 100);
    if (frac.length < 2) frac = "0" + frac;
    var body = String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + frac;
    return (cents < 0 ? "\u2212$" : "$") + body;
  }

  /** Comma-group a valid amount once it has been entered ("1250.5" -> "1,250.50"); anything else is left as typed. */
  function formatAmountInput(raw) {
    var p = parseAmount(raw);
    if (!p.ok) return String(raw == null ? "" : raw);
    var body = fmtCents(p.cents).slice(1);
    return /\./.test(String(raw)) || p.cents % 100 !== 0 ? body : body.slice(0, -3);
  }

  /**
   * Comma-group the amount while it is typed, keeping the caret beside the same digit and the decimals exactly
   * as typed. `opts.prev` and `opts.inputType` let a Backspace or Delete that only removed a comma remove the
   * neighbouring digit instead, so a comma never blocks deletion. Returns null for anything that is not a plain
   * amount (letters, a minus sign, two decimal points), which is left exactly as typed.
   */
  function formatAmountTyping(value, caret, opts) {
    var raw = String(value == null ? "" : value);
    var pos = typeof caret === "number" && caret >= 0 ? Math.min(caret, raw.length) : raw.length;
    var sig = function (s) {
      return s.replace(/[^\d.]/g, "");
    };
    if (!/^[\d,.\s$]*$/.test(raw)) return null;
    var prev = opts && opts.prev != null ? String(opts.prev) : null;
    var kind = (opts && opts.inputType) || "";
    if (prev != null && prev !== raw && /^delete/.test(kind) && sig(prev) === sig(raw)) {
      var i;
      if (kind === "deleteContentForward") {
        for (i = pos; i < raw.length && !/[\d.]/.test(raw.charAt(i)); i++);
      } else {
        for (i = pos - 1; i >= 0 && !/[\d.]/.test(raw.charAt(i)); i--);
      }
      if (i >= 0 && i < raw.length) {
        raw = raw.slice(0, i) + raw.slice(i + 1);
        pos = i;
      }
    }
    var clean = sig(raw);
    if ((clean.match(/\./g) || []).length > 1) return null;
    var before = sig(raw.slice(0, pos)).length;
    var dot = clean.indexOf(".");
    var whole = dot === -1 ? clean : clean.slice(0, dot);
    var out = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (dot === -1 ? "" : clean.slice(dot));
    var n = 0;
    var at = 0;
    while (at < out.length && n < before) {
      if (out.charAt(at) !== ",") n++;
      at++;
    }
    return { value: out, caret: at };
  }

  function fmtDate(iso, refYear) {
    var n = dayNumber(iso);
    if (!Number.isFinite(n)) return String(iso || "");
    var y = Number(iso.slice(0, 4));
    var label = MONTHS[Number(iso.slice(5, 7)) - 1] + " " + Number(iso.slice(8, 10));
    return refYear != null && y !== refYear ? label + ", " + y : label;
  }

  // ---- forecast window -------------------------------------------------------------------------
  function rangeIndex(id) {
    for (var i = 0; i < RANGES.length; i++) if (RANGES[i].id === String(id)) return i;
    return -1;
  }

  function rangeOrDefault(id) {
    return rangeIndex(id) !== -1 ? String(id) : DEFAULT_RANGE;
  }

  /** Same day `n` months later, clamped to that month's last day (Jan 31 + 1 month = Feb 28). */
  function addMonths(iso, n) {
    if (!Number.isFinite(dayNumber(iso))) return "";
    var y = Number(iso.slice(0, 4));
    var m = Number(iso.slice(5, 7)) - 1 + n;
    var ty = y + Math.floor(m / 12);
    var tm = ((m % 12) + 12) % 12;
    var last = new Date(Date.UTC(ty, tm + 1, 0)).getUTCDate();
    var d = Math.min(Number(iso.slice(8, 10)), last);
    return ty + "-" + String(tm + 1).padStart(2, "0") + "-" + String(d).padStart(2, "0");
  }

  function rangeEndIso(startIso, id) {
    var r = RANGES[rangeIndex(rangeOrDefault(id))];
    return r.months ? addDays(addMonths(startIso, r.months), -1) : addDays(startIso, r.days - 1);
  }

  /** Forward range: starts today, or on the starting-balance date when that is still in the future. */
  function rangeFor(todayIso, earliestIso, id) {
    var today = normalizeIso(todayIso);
    var earliest = normalizeIso(earliestIso);
    var key = rangeOrDefault(id);
    var start = earliest && earliest > today ? earliest : today;
    var end = rangeEndIso(start, key);
    return {
      startIso: start,
      endIso: end,
      id: key,
      label: RANGES[rangeIndex(key)].label,
      days: dayNumber(end) - dayNumber(start) + 1,
    };
  }

  /** The shortest range starting at `startIso` that includes `payIso`, or "" when none does. */
  function shortestRangeIncluding(startIso, payIso) {
    var pay = normalizeIso(payIso);
    if (!pay || !normalizeIso(startIso) || pay < startIso) return "";
    for (var i = 0; i < RANGES.length; i++) {
      if (pay <= rangeEndIso(startIso, RANGES[i].id)) return RANGES[i].id;
    }
    return "";
  }

  function rangeLabel(id) {
    var i = rangeIndex(id);
    return i === -1 ? "" : RANGES[i].label;
  }

  /**
   * The authoritative baseline for [startIso, endIso] from calendar-month-daily rows.
   * Every day must have a real end balance. A missing day is never filled in or approximated.
   */
  function baselineFromRows(rows, startIso, endIso) {
    var s = dayNumber(startIso);
    var e = dayNumber(endIso);
    if (!Number.isFinite(s) || !Number.isFinite(e) || e < s) return { ok: false, reason: "invalid_range" };
    var byDate = {};
    var list = Array.isArray(rows) ? rows : [];
    for (var i = 0; i < list.length; i++) {
      var row = list[i];
      var iso = normalizeIso(row && row.date);
      if (iso) byDate[iso] = row;
    }
    var points = [];
    var present = 0;
    for (var n = s; n <= e; n++) {
      var d = isoFromDayNumber(n);
      var r = byDate[d];
      var cents = r ? moneyToCents(r.end) : null;
      if (cents == null) continue;
      present++;
      points.push({ date: d, cents: cents, verified: !!(r && r.verified === true) });
    }
    if (present === 0) return { ok: false, reason: "empty" };
    if (present !== e - s + 1) return { ok: false, reason: "incomplete" };
    return { ok: true, points: points };
  }

  // ---- the scenario ------------------------------------------------------------------------------
  /**
   * Lower the baseline by `amountCents` from the payment day until the next verified balance. A verified
   * balance on the payment day absorbs the expense there (cutoffDate === payIso) and nothing is lowered.
   * Returns new points; the baseline array and its rows are never modified.
   */
  function applyExpense(points, payIso, amountCents) {
    var cutoff = "";
    var out = [];
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (!cutoff && p.date >= payIso && p.verified) cutoff = p.date;
      var hit = !cutoff && p.date >= payIso;
      out.push({ date: p.date, base: p.cents, scenario: hit ? p.cents - amountCents : p.cents });
    }
    return { points: out, cutoffDate: cutoff };
  }

  function lowest(points, key) {
    var best = null;
    for (var i = 0; i < points.length; i++) {
      var v = points[i][key];
      if (best == null || v < best.cents) best = { cents: v, date: points[i].date };
    }
    return best;
  }

  /** "negative" | "below" | "at" | "above" with a buffer; "zero" | "above_zero" without one. */
  function bufferState(cents, bufferCents) {
    if (cents < 0) return "negative";
    var hasBuffer = bufferCents != null && bufferCents > 0;
    if (!hasBuffer) return cents === 0 ? "zero" : "above_zero";
    if (cents < bufferCents) return "below";
    return cents === bufferCents ? "at" : "above";
  }

  function bufferCentsFrom(bufferNumber) {
    if (bufferNumber == null || bufferNumber === "") return null;
    var c = moneyToCents(typeof bufferNumber === "number" ? bufferNumber : String(bufferNumber));
    return c != null && c > 0 ? c : null;
  }

  // ---- one concise takeaway ----------------------------------------------------------------------
  /**
   * Always names the amount, the payment date and the balance left that day, so the text follows every change
   * to the inputs even when the lowest balance doesn't move; then the consequence for the lowest balance. The
   * verified-balance reset is kept because it explains why the expense stops lowering the forecast on a later day.
   */
  function takeaway(ctx) {
    var B = ctx.bufferCents;
    var hasBuffer = B != null && B > 0;
    var base = ctx.baseLow;
    var scen = ctx.scenarioLow;
    var s0 = bufferState(base.cents, B);
    var s1 = bufferState(scen.cents, B);
    var floor = hasBuffer ? "your preferred buffer" : "$0";
    if (ctx.cutoffDate && ctx.cutoffDate === ctx.payIso) {
      var already =
        s0 === "negative"
          ? { t: " Your current forecast already projects a negative balance.", tone: "bad" }
          : s0 === "below"
            ? { t: " That\u2019s already below your preferred buffer.", tone: "warn" }
            : s0 === "at"
              ? { t: " That\u2019s exactly your preferred buffer.", tone: "warn" }
              : s0 === "zero"
                ? { t: " That\u2019s exactly $0.", tone: "warn" }
                : { t: "", tone: "good" };
      return {
        text:
          "Your verified balance on " + fmtDate(ctx.payIso, ctx.refYear) + " already sets that day\u2019s balance, so a " +
          fmtCents(ctx.amountCents) + " expense dated that day wouldn\u2019t change your forecast. Choose a later date to see its effect. Your lowest balance stays " +
          fmtCents(base.cents) + " on " + fmtDate(base.date, ctx.refYear) + "." + already.t,
        tone: already.tone,
      };
    }
    var lead =
      "A " + fmtCents(ctx.amountCents) + " expense on " + fmtDate(ctx.payIso, ctx.refYear) + " would leave " + fmtCents(ctx.afterPayCents) + " that day";
    var text;
    var tone;

    if (scen.cents === base.cents) {
      text = lead + "; your lowest balance stays " + fmtCents(base.cents) + " on " + fmtDate(base.date, ctx.refYear) + ".";
      if (s0 === "negative") {
        text += " Your current forecast already projects a negative balance.";
        tone = "bad";
      } else if (s0 === "below") {
        text += " That\u2019s already below your preferred buffer.";
        tone = "warn";
      } else if (s0 === "at") {
        text += " That\u2019s exactly your preferred buffer.";
        tone = "warn";
      } else if (s0 === "zero") {
        text += " That\u2019s exactly $0.";
        tone = "warn";
      } else {
        tone = "good";
      }
    } else {
      text = lead + ". ";
      if (s0 === "negative") {
        text += "Your current forecast already projects a negative balance, and this expense would increase the shortfall by " + fmtCents(base.cents - scen.cents) + ".";
        tone = "bad";
      } else if (s0 === "below") {
        if (s1 === "negative") {
          text += "Your forecast already dips below your preferred buffer, and this expense would make your balance negative.";
          tone = "bad";
        } else {
          text += "Your forecast already dips below your preferred buffer, and this expense would take it " + fmtCents(base.cents - scen.cents) + " further below.";
          tone = "warn";
        }
      } else if (s1 === "negative") {
        text += "This would make your balance negative.";
        tone = "bad";
      } else if (s1 === "below") {
        text += "This would take your balance below your preferred buffer.";
        tone = "warn";
      } else if (s1 === "at") {
        text += "This would bring your balance down to exactly your preferred buffer.";
        tone = "warn";
      } else if (s1 === "zero") {
        text += "This would bring your balance down to exactly $0.";
        tone = "warn";
      } else {
        text += "Your balance would stay above " + floor + ".";
        tone = "good";
      }
    }

    if (ctx.cutoffDate) {
      text += " Your verified balance on " + fmtDate(ctx.cutoffDate, ctx.refYear) + " resets the forecast, so this expense isn\u2019t carried past that day.";
    }
    return { text: text, tone: tone };
  }

  /** The evaluated window, stated once below the takeaway. */
  function horizonNote(range) {
    return "Based on your forecast through " + fmtDate(range.endIso, Number(range.startIso.slice(0, 4))) + ". Later activity isn\u2019t included.";
  }
  // ---- everything the report needs ---------------------------------------------------------------
  function hint(status, ctx) {
    var ref = ctx.range ? Number(ctx.range.startIso.slice(0, 4)) : null;
    switch (status) {
      case "needs_amount":
        return "Enter an amount to see how it would change your balance.";
      case "bad_amount":
        return ctx.amountReason === "toolarge" ? "That amount is too large to evaluate." : "Enter an amount greater than $0, like 250 or 1,250.50.";
      case "needs_date":
        return "Choose a payment date.";
      case "past_date":
        return "Choose today or a future date.";
      case "before_forecast":
        return "Your forecast starts on " + fmtDate(ctx.range.startIso, ref) + ". Choose that date or later.";
      case "after_range":
        return "That date is after this range, which ends " + fmtDate(ctx.range.endIso, ref) + ".";
      case "beyond_max":
        return "That date is beyond the 12 months this report evaluates. Choose a date through " + fmtDate(ctx.maxEndIso, ref) + ".";
      case "empty":
        return "No forecast yet. Add your account and starting balance to try a scenario.";
      default:
        return "";
    }
  }

  /**
   * @param {object} o
   *   rows        calendar-month-daily day rows ({date, end, verified})
   *   todayIso    today (local calendar day)
   *   earliestIso earliest starting-balance date, or null
   *   range       a RANGES id: "30" | "60" | "90" | "6m" | "12m" (anything else is "90")
   *   amountRaw   what the customer typed
   *   payIso      hypothetical payment date
   *   bufferNumber preferred buffer in dollars, or null
   */
  function evaluate(o) {
    var range = rangeFor(o.todayIso, o.earliestIso, o.range);
    var out = { range: range, status: "", hint: "", baseline: null, series: [], result: null, extendTo: "" };

    var base = baselineFromRows(o.rows, range.startIso, range.endIso);
    if (!base.ok) {
      out.status = base.reason === "empty" ? "empty" : "unavailable";
      out.hint = out.status === "empty" ? hint("empty", { range: range }) : "";
      return out;
    }
    var bufferCents = bufferCentsFrom(o.bufferNumber);
    var baseLow = lowest(
      base.points.map(function (p) {
        return { date: p.date, cents: p.cents };
      }),
      "cents"
    );
    out.baseline = { low: baseLow, bufferCents: bufferCents };
    out.series = base.points.map(function (p) {
      return { date: p.date, base: p.cents, scenario: null };
    });

    var amount = parseAmount(o.amountRaw);
    var pay = normalizeIso(o.payIso);
    var maxEndIso = rangeEndIso(range.startIso, RANGES[RANGES.length - 1].id);
    var ctx = { range: range, maxEndIso: maxEndIso, amountReason: amount.reason };

    if (!amount.ok) {
      out.status = amount.reason === "empty" ? "needs_amount" : "bad_amount";
    } else if (!pay) {
      out.status = "needs_date";
    } else if (pay < normalizeIso(o.todayIso)) {
      out.status = "past_date";
    } else if (pay < range.startIso) {
      out.status = "before_forecast";
    } else if (pay > maxEndIso) {
      out.status = "beyond_max";
    } else if (pay > range.endIso) {
      out.status = "after_range";
      out.extendTo = shortestRangeIncluding(range.startIso, pay);
    } else {
      out.status = "ok";
    }
    if (out.status !== "ok") {
      out.hint = hint(out.status, ctx);
      return out;
    }

    var applied = applyExpense(base.points, pay, amount.cents);
    var scenarioLow = lowest(
      applied.points.map(function (p) {
        return { date: p.date, cents: p.scenario };
      }),
      "cents"
    );
    out.series = applied.points;
    var gap = bufferCents != null ? scenarioLow.cents - bufferCents : null;
    var afterPay = null;
    for (var k = 0; k < applied.points.length; k++) {
      if (applied.points[k].date === pay) afterPay = applied.points[k].scenario;
    }
    out.result = {
      amountCents: amount.cents,
      payIso: pay,
      afterPayCents: afterPay,
      baseLow: baseLow,
      scenarioLow: scenarioLow,
      bufferCents: bufferCents,
      gapCents: gap, // above (+) or below (-) the preferred buffer at the lowest hypothetical balance
      baseState: bufferState(baseLow.cents, bufferCents),
      scenarioState: bufferState(scenarioLow.cents, bufferCents),
      cutoffDate: applied.cutoffDate,
      takeaway: takeaway({
        startIso: range.startIso,
        endIso: range.endIso,
        amountCents: amount.cents,
        payIso: pay,
        afterPayCents: afterPay,
        baseLow: baseLow,
        scenarioLow: scenarioLow,
        bufferCents: bufferCents,
        cutoffDate: applied.cutoffDate,
        refYear: Number(range.startIso.slice(0, 4)),
      }),
      horizonNote: horizonNote(range),
    };
    return out;
  }

  return {
    RANGES: RANGES,
    DEFAULT_RANGE: DEFAULT_RANGE,
    dayNumber: dayNumber,
    addDays: addDays,
    moneyToCents: moneyToCents,
    parseAmount: parseAmount,
    fmtCents: fmtCents,
    fmtDate: fmtDate,
    formatAmountInput: formatAmountInput,
    formatAmountTyping: formatAmountTyping,
    rangeOrDefault: rangeOrDefault,
    rangeIndex: rangeIndex,
    rangeLabel: rangeLabel,
    addMonths: addMonths,
    rangeFor: rangeFor,
    shortestRangeIncluding: shortestRangeIncluding,
    baselineFromRows: baselineFromRows,
    applyExpense: applyExpense,
    lowest: lowest,
    bufferState: bufferState,
    bufferCentsFrom: bufferCentsFrom,
    takeaway: takeaway,
    horizonNote: horizonNote,
    evaluate: evaluate,
  };
});
