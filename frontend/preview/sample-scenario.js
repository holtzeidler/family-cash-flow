/**
 * Shared fictional sample. Both public previews load this file.
 * Dates are offsets from the visitor's local today. Nothing is saved.
 */
(function (root) {
  "use strict";

  var TODAY_BALANCE = 12400;
  var BUFFER = 2500;
  root.BW_SAMPLE_SCENARIO = {
    TODAY_BALANCE: TODAY_BALANCE,
    BUFFER: BUFFER,
    TRANSFER_OFFSET: 5,
    LOW_OFFSET: 17,
    PAY_OFFSET: 6,
    FINAL_PAY_OFFSET: 20,
    DEMO_OFFSET: -4,
    RECONCILED_OFFSET: -3,
    ADJUSTED_OFFSET: -6,
    DEMO_BANK_DELTA: -150,
    ADJUSTED_BANK: TODAY_BALANCE,
    SERIES: [
      { offset: 2, name: "Credit card payment", amount: -1650, note: "Card payment" },
      { offset: 4, name: "Auto insurance", amount: -1200, note: "Auto insurance premium" },
      {
        offset: 5,
        name: "Transfer to savings",
        amount: -4000,
        note: "Planned transfer entered in this sample. BalanceWhiz does not move the money.",
      },
      { offset: 6, name: "Paycheck", amount: 3400, note: "Payday" },
      { offset: 8, name: "Vacation payment", amount: -1800, note: "Vacation payment" },
      { offset: 12, name: "Mortgage", amount: -2400, note: "Monthly mortgage" },
      { offset: 14, name: "Utilities", amount: -250, note: "Electric and water" },
      { offset: 17, name: "Annual subscription", amount: -120, note: "Annual subscription" },
      { offset: 20, name: "Paycheck", amount: 3400, note: "Payday" },
    ],
  };
})(typeof window !== "undefined" ? window : globalThis);
