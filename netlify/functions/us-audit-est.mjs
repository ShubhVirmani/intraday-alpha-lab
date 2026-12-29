import { dispatchWorkflow, getMarketClock } from "../lib/dispatch.mjs";

export default async (req) => {
  const clk = getMarketClock("America/New_York");
  if (!clk.isWeekday || clk.minutes < 16 * 60 + 5 || clk.minutes > 16 * 60 + 45) {
    console.log(`us-audit-est skipped: ET time ${clk.hhmm}`);
    return;
  }
  await dispatchWorkflow("us_audit");
};

export const config = {
  schedule: "15 21 * * 1-5",
};
