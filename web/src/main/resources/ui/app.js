"use strict";

const byId = id => document.getElementById(id);
const form = byId("draft");
const status = byId("status");
const evidence = byId("evidence");
const controls = byId("controls");
const refresh = byId("refresh");
const summary = byId("run-summary");
const defaults = {cutoff: "12:00:00", boundary: "at", host: "docs.example"};
const ruleNames = {cutoff: "UTC cutoff", boundary: "cutoff behavior", host: "destination host"};
let tag = null;
// The latest state of Test your URLs (session short links and URL rows). These are tested by the
// stream checker, not by the fixed suites, so the run summary reports them on a separate line.
let streamState = null;
const streamLine = node("p");

function node(name, value) {
  const item = document.createElement(name);
  if (value !== undefined) item.textContent = String(value);
  return item;
}

function setDraft(rules) {
  const draftChanged = Object.keys(defaults).some(field => byId(field).value !== rules[field]);
  for (const field of Object.keys(defaults)) byId(field).value = rules[field];
  if (draftChanged) document.dispatchEvent(new Event("draft-rules-updated"));
}

function clearEvidence(message) {
  evidence.replaceChildren();
  summary.replaceChildren();
  summary.hidden = true;
  status.textContent = message;
  status.classList.remove("failed");
  document.dispatchEvent(new CustomEvent("reviewer-run-report", {detail: null}));
}

function suiteDetails(suite) {
  const details = node("details");
  details.className = "suite";
  details.open = !suite.passed;
  const heading = node("summary");
  const origin = node("span", (suite.status === "executed" ? "Executed" : "Reused") +
    " · source run " + suite.sourceRun + " · revision " + suite.sourceRevision);
  origin.className = "origin";
  heading.append(node("span", suite.label + " (" + suite.checkCount + ")"), origin);
  const wrap = node("div");
  wrap.className = "table-wrap";
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", suite.label + " checks, scrollable");
  const table = node("table");
  table.setAttribute("aria-label", suite.label + " checks");
  const columns = table.createTHead().insertRow();
  for (const label of ["Check", "Expected", "Actual", "Result"]) {
    const cell = node("th", label);
    cell.scope = "col";
    columns.append(cell);
  }
  const rows = table.createTBody();
  for (const check of suite.checks) {
    const row = rows.insertRow();
    // A bare HTTP status such as "302" is shown with its meaning ("302 redirect"); see url-list.js.
    for (const value of [check.name, window.reviewerStatusLabel(check.expected), window.reviewerStatusLabel(check.actual), check.passed ? "Pass" : "Fail"]) {
      row.insertCell().textContent = String(value);
    }
    if (!check.passed) row.className = "failed";
  }
  wrap.append(table);
  details.append(heading, wrap);
  return details;
}

function render(result) {
  const change = result.changed.map(key => ruleNames[key]).join(", ");
  const metrics = node("div");
  metrics.className = "metrics";
  for (const [count, label] of [[result.executedChecks, "Executed checks"], [result.reusedChecks, "Reused checks"],
    [result.totalChecks, "Fixed-suite checks"]]) {
    const metric = node("div");
    metric.className = "metric";
    metric.append(node("strong", count), node("span", label));
    metrics.append(metric);
  }
  const detail = result.previousRevision === 0 ? "First verification in this session." :
    change ? "Changed since the previous run: " + change + "." : "Same rules as the previous run.";
  const suites = result.suites.map(suiteDetails);
  evidence.replaceChildren(node("p", detail + " These counts cover the fixed suites only; your short links and URL rows are " +
    "counted in Test your URLs. Each check's URL is listed under Every URL under test."), metrics, ...suites);
  const failedSuites = result.suites.filter(suite => !suite.passed).length;
  const jumps = node("div");
  jumps.className = "actions";
  result.suites.forEach((suite, index) => {
    if (suite.status !== "executed" && suite.passed) return;
    const jump = node("button", (suite.passed ? "" : "Failed: ") + suite.label + (suite.status === "executed" ? " (executed)" : " (reused)"));
    jump.type = "button";
    jump.addEventListener("click", () => {
      suites[index].open = true;
      suites[index].querySelector("summary").focus();
    });
    jumps.append(jump);
  });
  summary.replaceChildren(node("p", "Executed " + result.executedChecks + " · Reused " + result.reusedChecks + " · Fixed-suite checks " +
    result.totalChecks + ". " + (failedSuites ? failedSuites + " fixed suite" + (failedSuites > 1 ? "s" : "") + " failed. " :
    "All fixed suites passed. ") + detail), streamLine, ...(jumps.children.length ? [node("p", "Jump to executed or failed checks:"), jumps] : []));
  writeStreamLine();
  summary.className = failedSuites ? "run-summary failed" : "run-summary";
  summary.hidden = false;
  status.textContent = "Run " + result.run + " · revision " + result.revision +
    (result.passed ? " · Fixed suites: All checks passed." : " · Fixed-suite verification failed.");
  status.classList.toggle("failed", !result.passed);
  document.dispatchEvent(new CustomEvent("reviewer-run-report", {detail: result}));
}

function plural(count, word) {
  return count + " " + word + (count === 1 ? "" : "s");
}

/** One line for the session short links and URL rows, counted apart from the fixed-suite checks. */
function writeStreamLine() {
  const prefix = "Your URLs (separate from the fixed suites): ";
  if (!streamState) {
    streamLine.textContent = prefix + "your short links and URL rows are tested under Test your URLs.";
    return;
  }
  // Redirect counts come from stream.js, which combines session links and short links pasted into
  // URL rows (a duplicate code once), so this line and the session summary always agree.
  const redirects = streamState.redirects;
  const extra = (count, words) => count ? ", " + count + " " + words : "";
  const linkText = !redirects.total ? "no short links" : redirects.passed + " of " + plural(redirects.total, "short link") +
    " passed the live redirect" + extra(redirects.failed, "failed") + extra(redirects.unverified, "unverified") +
    extra(redirects.pending, "not checked yet");
  // Expectations count every submitted row; matches count only rows with a validated reply.
  const rows = streamState.rows;
  const count = outcome => rows.filter(row => row.outcome === outcome).length;
  const expected = rows.filter(row => row.expected).length;
  const matched = rows.filter(row => row.outcome === "tested" && row.expected && row.result.matched === true).length;
  const rowText = !rows.length ? "no URL rows" : count("tested") + " of " + plural(rows.length, "URL row") + " tested" +
    extra(count("unverified"), "unverified") + extra(count("pending"), "not tested yet") +
    (expected ? ", " + matched + " of " + plural(expected, "expectation") + " matched" : ", all observe only");
  streamLine.textContent = prefix + linkText + "; " + rowText + ".";
}

document.addEventListener("reviewer-stream-state", event => {
  streamState = event.detail;
  writeStreamLine();
});

function remember(response) {
  tag = response.headers.get("ETag");
  if (!tag) throw new Error("The server did not return a run identifier.");
}

async function loadCurrent() {
  controls.disabled = true;
  refresh.hidden = true;
  clearEvidence("Loading the current run.");
  try {
    const response = await fetch("/api/state", {cache: "no-store"});
    if (!response.ok) throw new Error("Could not load the current run.");
    const result = await response.json();
    remember(response);
    setDraft(result ? result.rules : defaults);
    if (result) render(result);
    else clearEvidence("Ready for the baseline. Click Run checks.");
    document.dispatchEvent(new Event("reviewer-check-session"));
    controls.disabled = false;
  } catch {
    tag = null;
    clearEvidence("Could not load the current run. Check that the local server is running.");
    refresh.hidden = false;
  }
}

form.addEventListener("input", () => clearEvidence("Draft changed. Run checks to verify these rules."));
byId("baseline").addEventListener("click", () => {
  setDraft(defaults);
  clearEvidence("Baseline draft restored. Run checks to verify it.");
});
refresh.addEventListener("click", loadCurrent);

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (controls.disabled || !tag) return;
  const values = new URLSearchParams();
  for (const field of Object.keys(defaults)) values.set(field, byId(field).value);
  controls.disabled = true;
  clearEvidence("Running Java checks.");
  document.dispatchEvent(new Event("reviewer-checks-starting"));
  try {
    const response = await fetch("/api/run", {method: "POST", headers: {"If-Match": tag}, body: values});
    if (response.status === 400) {
      clearEvidence("Check the UTC time, cutoff behavior and allowed host before running again.");
      controls.disabled = false;
      byId("run-checks").focus();
      return;
    }
    if (response.status === 412) {
      clearEvidence("A newer run or server session exists. Reload the current run, then reapply your edit.");
      tag = null;
      refresh.hidden = false;
      refresh.focus();
      return;
    }
    if (!response.ok) throw new Error("Run unavailable.");
    const result = await response.json();
    remember(response);
    setDraft(result.rules);
    render(result);
    document.dispatchEvent(new Event("reviewer-check-session"));
    controls.disabled = false;
    summary.focus();
  } catch {
    tag = null;
    clearEvidence("Could not confirm the run. Check the local server and reload the current run.");
    refresh.hidden = false;
    refresh.focus();
  }
});

loadCurrent();
