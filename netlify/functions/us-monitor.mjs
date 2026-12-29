import { dispatchWorkflow, getMarketClock } from "../lib/dispatch.mjs";

export default async (req) => {
  const clk = getMarketClock("America/New_York");
  if (!clk.isWeekday || clk.minutes < 10 * 60 || clk.minutes > 15 * 60 + 40) {
    console.log(`us-monitor skipped: ET time ${clk.hhmm}`);
    return;
  }
  await dispatchWorkflow("us_monitor");
};

export const config = {
  schedule: "0,30 14-20 * * 1-5",
};
