import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("weekly_fundamentals");
};

export const config = {
  schedule: "30 4 * * 0",
};
