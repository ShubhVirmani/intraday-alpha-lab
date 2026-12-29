import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("us_audit");
};

export const config = {
  schedule: "15 20 * * 1-5",
};
