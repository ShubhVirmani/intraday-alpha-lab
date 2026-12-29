import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("nse_audit");
};

export const config = {
  schedule: "15 10 * * 1-5",
};
