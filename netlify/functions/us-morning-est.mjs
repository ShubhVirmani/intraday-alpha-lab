import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("us_morning");
};

export const config = {
  schedule: "40 14 * * 1-5",
};
