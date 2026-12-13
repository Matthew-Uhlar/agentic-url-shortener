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
  lastReport = null;
  visibleGroups = [];
  byId("check-tools").hidden = true;
  byId("check-count").textContent = "";
  evidence.replaceChildren();
  summary.replaceChildren();
  summary.hidden = true;
  status.textContent = message;
  status.classList.remove("failed");
  document.dispatchEvent(new CustomEvent("reviewer-run-report", {detail: null}));
}

const suiteTitles = {
  "Redirect resolution": "When links open or expire",
  "Link creation": "Which addresses are allowed",
  "Create and resolve": "From creation to expiration"
};
const plainNames = {
  "Expired link omits the redirect location": "An expired link sends no destination",
  "Host suffix lookalike": "A different domain that starts with the allowed name",
  "Embedded credentials": "An address containing a username",
  "Unencrypted scheme": "HTTP instead of HTTPS",
  "Host matching ignores case": "Uppercase domain names work too",
  "Explicit default HTTPS port": "HTTPS with port 443 written out",
  "Relative URL": "A path without a domain",
  "Returned code resolves to the submitted URL": "The link opens the full original address",
  "Create refuses the other host": "Reject a link to a different domain",
  "Rejected creation leaves storage unchanged": "No extra link is saved after a rejection",
};
const resultWords = {201:"Link created",302:"Redirect",404:"Not found",410:"Expired",422:"Rejected",500:"Server error"};
function outcome(value) {
  if (value === "") return "No destination";
  return Object.hasOwn(resultWords,value) ? resultWords[value] + " (" + value + ")" : String(value);
}
const searchChecks = byId("check-search");
const filterChecks = byId("check-filter");
const toggleSuites = byId("toggle-suites");
let lastReport = null;
let visibleGroups = [];

function suiteDetails(suite, checks, searching) {
  const details = node("details");
  details.className = "suite";
  details.open = !suite.passed || searching;
  const heading = node("summary");
  const name = suiteTitles[suite.label] || suite.label;
  const failed = checks.filter(c => !c.passed).length;
  const origin = node("span", suite.status === "executed" ? "Ran this time" : "Reused from run " + suite.sourceRun);
  origin.className = "origin";
  const count = node("span", failed ? failed + " failed" : checks.length + " passed");
  count.className = failed ? "failed" : "good";
  heading.append(node("span", name), origin, count);
  const wrap = node("div");
  wrap.className = "table-wrap";
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", name);
  const table = node("table");
  table.setAttribute("aria-label", name);
  const columns = table.createTHead().insertRow();
  for (const label of ["What we tested", "Expected", "Actual", "Result"]) {
    const cell = node("th", label);
    cell.scope = "col";
    columns.append(cell);
  }
  const rows = table.createTBody();
  for (const check of checks) {
    const row = rows.insertRow();
    const title = row.insertCell();
    title.textContent = plainNames[check.name] || check.name.replace("Resolve the returned code", "Open the new link");
    if (check.url) title.append(node("small", check.url));
    for (const value of [outcome(check.expected), outcome(check.actual), check.passed ? "Pass" : "Fail"]) {
      row.insertCell().textContent = value;
    }
    if (!check.passed) row.className = "failed";
  }
  wrap.append(table);
  details.append(heading, wrap, node("p", suite.label + " · " +
    (suite.status === "executed" ? "Executed" : "Reused") + " · Source run " + suite.sourceRun + ", revision " + suite.sourceRevision));
  details.addEventListener("toggle", updateToggle);
  return details;
}

function updateToggle() {
  toggleSuites.textContent = visibleGroups.every(group => group.open) ? "Collapse all" : "Expand all";
  toggleSuites.disabled = !visibleGroups.length;
}
function listChecks() {
  if (!lastReport) return;
  const text = searchChecks.value.trim().toLowerCase();
  const filter = filterChecks.value;
  visibleGroups = [];
  let count = 0;
  for (const suite of [...lastReport.suites].sort((a,b) => Number(a.passed) - Number(b.passed))) {
    const checks = suite.checks.filter(c => {
      const fields = [suite.label, suiteTitles[suite.label], c.name, plainNames[c.name], c.url, outcome(c.expected), outcome(c.actual)];
      return (!filter || (filter === "failed" ? !c.passed : suite.status === filter)) &&
        fields.join(" ").toLowerCase().includes(text);
    }).sort((a,b) => Number(a.passed) - Number(b.passed));
    if (!checks.length) continue;
    visibleGroups.push(suiteDetails(suite, checks, Boolean(text || filter)));
    count += checks.length;
  }
  evidence.replaceChildren(...visibleGroups);
  byId("check-count").textContent = !count ? (filter === "failed" && !text ? "No failed checks in this run." : "No matching checks. Try another search or filter.") :
    text || filter ? "Showing " + count + " of " + lastReport.totalChecks + " checks." : "Open a group to see what we expected and what happened.";
  updateToggle();
}
searchChecks.addEventListener("input", listChecks);
filterChecks.addEventListener("change", listChecks);
toggleSuites.addEventListener("click", () => {
  const open = visibleGroups.some(group => !group.open);
  for (const group of visibleGroups) group.open = open;
  updateToggle();
});

function render(result) {
  const changes = result.changed.map(key => ruleNames[key]).join(", ");
  const detail = result.previousRevision === 0 ? "First run." : changes ? "You changed the " + changes + "." : "The rules stayed the same.";
  const failed = result.suites.flatMap(suite => suite.checks).filter(check => !check.passed).length;
  const title = node("strong", (result.totalChecks - failed) + " of " + result.totalChecks + " checks passed");
  const counts = node("p", result.executedChecks + " ran this time · " + result.reusedChecks + " reused from previous runs. " + detail);
  const jump = node("button", failed ? "Review failures" : "See results");
  jump.type = "button";
  jump.addEventListener("click", () => {
    searchChecks.value = "";
    filterChecks.value = failed ? "failed" : "";
    listChecks();
    if (visibleGroups.length) {
      visibleGroups[0].open = true;
      visibleGroups[0].querySelector("summary").focus();
    }
  });
  summary.replaceChildren(title, counts, jump, streamLine);
  writeStreamLine();
  summary.className = failed ? "run-summary failed" : "run-summary";
  summary.hidden = false;
  status.textContent = "Run " + result.run + (result.passed ? " · All checks passed." : " · " + failed + " failed. Review these first.");
  status.classList.toggle("failed", !result.passed);
  lastReport = result;
  byId("check-tools").hidden = false;
  searchChecks.value = filterChecks.value = "";
  listChecks();
  document.dispatchEvent(new CustomEvent("reviewer-run-report", {detail: result}));
}

function plural(count, word) {
  return count + " " + word + (count === 1 ? "" : "s");
}

/** One line for the session short links and URL rows, counted apart from the fixed-suite checks. */
function writeStreamLine() {
  const prefix = "Your URLs · ";
  streamLine.className = "url-counts";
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
  streamLine.textContent = prefix + linkText + ". " + rowText + ".";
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
    else clearEvidence("Choose Run checks above to see your first results.");
    document.dispatchEvent(new Event("reviewer-check-session"));
    controls.disabled = false;
  } catch {
    tag = null;
    clearEvidence("Could not load the current run. Check that the local server is running.");
    refresh.hidden = false;
  }
}

form.addEventListener("input", () => clearEvidence("Rules changed. Run checks again to update results."));
byId("baseline").addEventListener("click", () => {
  setDraft(defaults);
  clearEvidence("Default rules restored. Run checks to see updated results.");
});
refresh.addEventListener("click", loadCurrent);

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (controls.disabled || !tag) return;
  const values = new URLSearchParams();
  for (const field of Object.keys(defaults)) values.set(field, byId(field).value);
  controls.disabled = true;
  clearEvidence("Checking sample links…");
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
