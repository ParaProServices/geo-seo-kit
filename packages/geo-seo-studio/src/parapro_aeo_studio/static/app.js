"use strict";

const get = id => document.getElementById(id);
const threadId = crypto.randomUUID();
let token = "";
let original = null;
let proposal = null;
let approvedPatch = null;
let busy = false;

function status(message, error = false) {
  get("status").textContent = message;
  get("status").classList.toggle("error", error);
}

function controls() {
  for (const id of ["file", "filename", "html"]) get(id).disabled = busy;
  get("session").querySelector("button").disabled = busy;
  get("audit").disabled = busy || !token;
  get("approve").disabled = get("reject").disabled = busy || !proposal;
  get("download").disabled = busy || !approvedPatch;
}

function reset() {
  proposal = approvedPatch = null;
  get("diff").textContent = "Your diff will appear here.";
  get("issues").textContent = "Only robots noindex and none directives can change.";
  controls();
}

async function request(path, body) {
  const headers = {Authorization: "Bearer " + token};
  const options = {headers, credentials: "omit", redirect: "error"};
  if (body) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = await response.json();
    if (response.status === 422) {
      const lint = error.post_patch_lint;
      get("issues").textContent = lint?.robots_restricted_in_lint
        ? "Another robots restriction remains. Check bot-specific tags and snippet rules before reviewing again."
        : "The proposed patch could not be verified. Check that Git is installed and review the source again.";
    }
    throw new Error(error.status || error.error || "Request failed");
  }
  return response;
}

get("session").onsubmit = async event => {
  event.preventDefault();
  if (busy) return;
  busy = true;
  reset();
  token = get("token").value;
  get("token").value = "";
  get("tools").replaceChildren();
  get("count").textContent = "";
  try {
    const {tools} = await (await request("/api/tools")).json();
    for (const tool of tools) {
      const item = document.createElement("details");
      const title = document.createElement("summary");
      const description = document.createElement("p");
      const schema = document.createElement("pre");
      title.textContent = tool.name;
      description.textContent = tool.description;
      schema.textContent = JSON.stringify(tool.inputSchema, null, 2);
      item.append(title, description, schema);
      get("tools").append(item);
    }
    get("count").textContent = "(" + tools.length + ")";
    status("Connected. Open a file or paste HTML.");
  } catch (error) {
    token = "";
    status(error.message, true);
  } finally {
    busy = false;
    controls();
  }
};

get("file").onclick = () => { get("file").value = ""; };
get("file").onchange = async () => {
  const file = get("file").files[0];
  if (!file) return;
  busy = true;
  reset();
  original = null;
  get("html").value = "";
  try {
    if (file.size > 4194304) throw new Error("File too large");
    // Textareas normalize CR and CRLF. Keep the untouched source separately.
    original = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(await file.arrayBuffer());
    get("html").value = original;
    get("filename").value = file.name;
    status("File loaded. Editing the text will normalize line endings.");
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    controls();
  }
};
get("html").oninput = () => {
  original = null;
  get("file").value = "";
  reset();
};
get("filename").oninput = reset;

async function* frames(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const {done, value} = await reader.read();
      buffer += decoder.decode(value, {stream: !done});
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop();
      for (const part of parts) {
        const data = part.split(/\r?\n/).filter(line => line.startsWith("data:"))
          .map(line => line.slice(5)).join("\n");
        if (data) yield JSON.parse(data);
      }
      if (done) break;
    }
    if (buffer.trim()) throw new Error("Incomplete stream");
  } finally {
    reader.releaseLock();
  }
}

function display(patch) {
  const diff = get("diff");
  diff.replaceChildren();
  for (const line of patch.split("\n")) {
    const span = document.createElement("span");
    if (line.startsWith("+")) span.className = "add";
    if (line.startsWith("-")) span.className = "remove";
    span.textContent = line + "\n";
    diff.append(span);
  }
}

async function run(decision) {
  busy = true;
  const body = {threadId, runId: crypto.randomUUID(), state: {}, messages: [], tools: [], context: [], forwardedProps: {}};
  if (decision) {
    body.forwardedProps.resume = {proposal_id: proposal.proposal_id, run_id: proposal.run_id, decision};
    proposal = approvedPatch = null;
    controls();
  } else {
    reset();
    body.state = {html: original ?? get("html").value, filename: get("filename").value};
  }
  status(decision ? "Recording decision…" : "Checking HTML…");
  try {
    let pending, result;
    for await (const event of frames(await request("/ag-ui", body))) {
      if (event.type === "RUN_ERROR") throw new Error(event.message);
      if (event.type === "CUSTOM" && event.name === "hitl_interrupt") {
        pending = event.value;
        display(pending.unified_diff);
      }
      if (event.type === "RUN_FINISHED") result = event.result;
    }
    if (!result) throw new Error("Incomplete run");
    if (result.issues) {
      const findings = result.issues.map(issue => issue.replaceAll("_", " "));
      get("issues").textContent = "Findings: " + (findings.join(", ") || "none");
    }
    if (result.status === "AWAITING_HUMAN_APPROVAL") proposal = pending;
    if (result.status === "APPROVED_PATCH_READY" && decision === "approve") approvedPatch = result.patch;
    if (result.status === "COMPLETED") get("diff").textContent = "No robots changes needed.";
    status(result.status.replaceAll("_", " "));
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    controls();
  }
}

get("audit").onclick = () => run();
get("approve").onclick = () => run("approve");
get("reject").onclick = () => run("reject");
get("download").onclick = () => {
  if (!approvedPatch) return;
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([approvedPatch], {type: "text/plain;charset=utf-8"}));
  link.download = get("filename").value.split("/").pop() + ".patch";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
