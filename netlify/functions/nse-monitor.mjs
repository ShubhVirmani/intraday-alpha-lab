import { dispatchWorkflow, getMarketClock } from "../lib/dispatch.mjs";

export default async (req) => {
  const clk = getMarketClock("Asia/Kolkata");
  if (!clk.isWeekday || clk.minutes < 9 * 60 + 35 || clk.minutes > 15 * 60 + 20) {
    console.log(`nse-monitor skipped: IST time ${clk.hhmm}`);
    return;
  }
  await dispatchWorkflow("nse_monitor");
};

export const config = {
  schedule: "15,45 4-9 * * 1-5",
};
