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
 * A verified balance on the payment day itself is treated as taken before the payment.
 *
 * Money is compared in whole cents. Dates are calendar days (YYYY-MM-DD), never elapsed hours.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.BwWhatIf = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var HORIZONS = [30, 60, 90];
  var DEFAULT_HORIZON = 90;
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

  function fmtDate(iso, refYear) {
    var n = dayNumber(iso);
    if (!Number.isFinite(n)) return String(iso || "");
    var y = Number(iso.slice(0, 4));
    var label = MONTHS[Number(iso.slice(5, 7)) - 1] + " " + Number(iso.slice(8, 10));
    return refYear != null && y !== refYear ? label + ", " + y : label;
  }

  // ---- forecast window -------------------------------------------------------------------------
  function horizonOrDefault(days) {
    var n = Number(days);
    return HORIZONS.indexOf(n) !== -1 ? n : DEFAULT_HORIZON;
  }

  /** Forward range: starts today, or on the starting-balance date when that is still in the future. */
  function rangeFor(todayIso, earliestIso, days) {
    var today = normalizeIso(todayIso);
    var earliest = normalizeIso(earliestIso);
    var n = horizonOrDefault(days);
    var start = earliest && earliest > today ? earliest : today;
    return { startIso: start, endIso: addDays(start, n - 1), days: n };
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
   * Lower the baseline by `amountCents` from the payment day until the next verified balance.
   * Returns new points; the baseline array and its rows are never modified.
   */
  function applyExpense(points, payIso, amountCents) {
    var cutoff = "";
    var out = [];
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (!cutoff && p.date > payIso && p.verified) cutoff = p.date;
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
  function takeaway(ctx) {
    // Everything is within 90 days of today, so month and day are unambiguous.
    var D = function (iso) {
      return fmtDate(iso);
    };
    var B = ctx.bufferCents;
    var hasBuffer = B != null && B > 0;
    var base = ctx.baseLow;
    var scen = ctx.scenarioLow;
    var s0 = bufferState(base.cents, B);
    var s1 = bufferState(scen.cents, B);
    var through = "through " + D(ctx.endIso);
    var text;
    var tone;

    if (scen.cents === base.cents) {
      // The expense does not lower the lowest point, so it adds no new risk to it.
      if (s0 === "negative") {
        text = "Your forecast already goes negative (lowest " + fmtCents(base.cents) + " on " + D(base.date) + "). This expense doesn\u2019t lower that point.";
        tone = "bad";
      } else if (s0 === "below") {
        text = "Your forecast already dips below your preferred buffer (lowest " + fmtCents(base.cents) + " on " + D(base.date) + "). This expense doesn\u2019t lower that point.";
        tone = "warn";
      } else if (s0 === "at" || s0 === "zero") {
        text = "Your balance already reaches " + (hasBuffer ? "your preferred buffer" : "$0") + " on " + D(base.date) + ". This expense doesn\u2019t lower that point.";
        tone = "warn";
      } else {
        text = "Your balance stays above " + (hasBuffer ? "your preferred buffer" : "$0") + " " + through + ". This expense doesn\u2019t change your lowest point.";
        tone = "good";
      }
    } else if (s0 === "negative") {
      text =
        "Your forecast already goes negative (lowest " + fmtCents(base.cents) + " on " + D(base.date) + "). This expense would lower the lowest point by " +
        fmtCents(base.cents - scen.cents) + ", to " + fmtCents(scen.cents) + " on " + D(scen.date) + ".";
      tone = "bad";
    } else if (s0 === "below") {
      if (s1 === "negative") {
        text =
          "Your forecast already dips below your preferred buffer (lowest " + fmtCents(base.cents) + " on " + D(base.date) + "). This expense would make your balance negative on " +
          D(scen.date) + ", " + fmtCents(-scen.cents) + " below $0.";
        tone = "bad";
      } else {
        text =
          "Your forecast already dips " + fmtCents(B - base.cents) + " below your preferred buffer (" + D(base.date) + "). This expense would take it " +
          fmtCents(B - scen.cents) + " below on " + D(scen.date) + ".";
        tone = "warn";
      }
    } else if (s1 === "negative") {
      text = "This expense would make your balance negative on " + D(scen.date) + ", " + fmtCents(-scen.cents) + " below $0.";
      tone = "bad";
    } else if (s1 === "below") {
      text = "This expense would take your balance " + fmtCents(B - scen.cents) + " below your preferred buffer on " + D(scen.date) + ".";
      tone = "warn";
    } else if (s1 === "at") {
      text = "This expense would bring your balance exactly to your preferred buffer on " + D(scen.date) + ".";
      tone = "warn";
    } else if (s1 === "zero") {
      text = "This expense would bring your balance to exactly $0 on " + D(scen.date) + ".";
      tone = "warn";
    } else if (hasBuffer) {
      text =
        "Your balance stays above your preferred buffer " + through + ". The lowest point is " + fmtCents(scen.cents) + " on " + D(scen.date) + ", " +
        fmtCents(scen.cents - B) + " above it.";
      tone = "good";
    } else {
      text = "Your balance stays above $0 " + through + ". The lowest point is " + fmtCents(scen.cents) + " on " + D(scen.date) + ".";
      tone = "good";
    }

    if (ctx.cutoffDate) {
      text += " Your verified balance on " + D(ctx.cutoffDate) + " resets the forecast, so this expense isn\u2019t carried past that day.";
    }
    return { text: text, tone: tone };
  }

  // ---- everything the report needs ---------------------------------------------------------------
  function hint(status, ctx) {
    var ref = null;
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
        return ctx.extendToDays
          ? "That date is after this range, which ends " + fmtDate(ctx.range.endIso, ref) + ". Extend to the next " + ctx.extendToDays + " days to include it."
          : "That date is beyond the " + HORIZONS[HORIZONS.length - 1] + " days this report evaluates. Choose a date through " +
            fmtDate(ctx.maxEndIso, ref) + ".";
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
   *   days        30 | 60 | 90 (anything else is 90)
   *   amountRaw   what the customer typed
   *   payIso      hypothetical payment date
   *   bufferNumber preferred buffer in dollars, or null
   */
  function evaluate(o) {
    var range = rangeFor(o.todayIso, o.earliestIso, o.days);
    var out = { range: range, status: "", hint: "", baseline: null, series: [], result: null, extendToDays: null };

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
    var maxEndIso = addDays(range.startIso, HORIZONS[HORIZONS.length - 1] - 1);
    var ctx = { range: range, maxEndIso: maxEndIso, amountReason: amount.reason };

    if (!amount.ok) {
      out.status = amount.reason === "empty" ? "needs_amount" : "bad_amount";
    } else if (!pay) {
      out.status = "needs_date";
    } else if (pay < normalizeIso(o.todayIso)) {
      out.status = "past_date";
    } else if (pay < range.startIso) {
      out.status = "before_forecast";
    } else if (pay > range.endIso) {
      out.status = "after_range";
      for (var i = 0; i < HORIZONS.length; i++) {
        if (HORIZONS[i] > range.days && pay <= addDays(range.startIso, HORIZONS[i] - 1)) {
          out.extendToDays = HORIZONS[i];
          break;
        }
      }
      ctx.extendToDays = out.extendToDays;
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
    out.result = {
      amountCents: amount.cents,
      payIso: pay,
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
        baseLow: baseLow,
        scenarioLow: scenarioLow,
        bufferCents: bufferCents,
        cutoffDate: applied.cutoffDate,
      }),
    };
    return out;
  }

  return {
    HORIZONS: HORIZONS,
    DEFAULT_HORIZON: DEFAULT_HORIZON,
    dayNumber: dayNumber,
    addDays: addDays,
    moneyToCents: moneyToCents,
    parseAmount: parseAmount,
    fmtCents: fmtCents,
    fmtDate: fmtDate,
    horizonOrDefault: horizonOrDefault,
    rangeFor: rangeFor,
    baselineFromRows: baselineFromRows,
    applyExpense: applyExpense,
    lowest: lowest,
    bufferState: bufferState,
    bufferCentsFrom: bufferCentsFrom,
    takeaway: takeaway,
    evaluate: evaluate,
  };
});
