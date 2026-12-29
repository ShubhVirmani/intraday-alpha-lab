import { dispatchWorkflow } from "../lib/dispatch.mjs";

export default async (req) => {
  await dispatchWorkflow("us_morning");
};

export const config = {
  schedule: "40 13 * * 1-5",
};
