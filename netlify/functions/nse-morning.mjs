import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("nse_morning");
};

export const config = {
  schedule: "55 3 * * 1-5",
};
