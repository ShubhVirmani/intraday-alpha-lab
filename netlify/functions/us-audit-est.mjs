import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("us_audit");
};

export const config = {
  schedule: "15 21 * * 1-5",
};
