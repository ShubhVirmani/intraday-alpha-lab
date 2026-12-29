import { dispatchWorkflow, getMarketClock } from "../lib/dispatch.mjs";

export default async (req) => {
  const clk = getMarketClock("America/New_York");
  if (!clk.isWeekday || clk.minutes < 16 * 60 + 5 || clk.minutes > 16 * 60 + 45) {
    console.log(`us-audit-edt skipped: ET time ${clk.hhmm}`);
    return;
  }
  await dispatchWorkflow("us_audit");
};

export const config = {
  schedule: "15 20 * * 1-5",
};
