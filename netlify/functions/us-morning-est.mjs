import { dispatchWorkflow, getMarketClock } from "../lib/dispatch.mjs";

export default async (req) => {
  const clk = getMarketClock("America/New_York");
  if (!clk.isWeekday || clk.minutes < 9 * 60 + 35 || clk.minutes > 10 * 60 + 15) {
    console.log(`us-morning-est skipped: ET time ${clk.hhmm}`);
    return;
  }
  await dispatchWorkflow("us_morning");
};

export const config = {
  schedule: "40 14 * * 1-5",
};
