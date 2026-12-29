const OWNER = "ShubhVirmani";
const REPO = "intraday-alpha-lab";
const WORKFLOW = "intraday-loop.yml";

export async function dispatchWorkflow(jobName) {
  const token = process.env.GH_WORKFLOW_TOKEN;
  if (!token) {
    console.error("GH_WORKFLOW_TOKEN env var is not set on Netlify; skipping dispatch for:", jobName);
    return;
  }

  const url = `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "intraday-alpha-lab-scheduler",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: { job: jobName },
    }),
  });

  if (resp.ok) {
    console.log(`Dispatched ${jobName} -> HTTP ${resp.status}`);
  } else {
    const text = await resp.text();
    console.error(`Failed dispatching ${jobName} -> HTTP ${resp.status}: ${text}`);
  }
}
