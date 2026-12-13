"use strict";

// One list of every URL under test: the fixed suites' inputs from the latest run, the session's
// short links and the manual stream rows, each with its expected and actual result.
(() => {
  const get = id => document.getElementById(id);
  const labels = {allowed: "Allowed", invalid: "Invalid format", disallowed: "Disallowed host"};
  let report = null;
  let stream = {links: [], rows: []};

  /**
   * Writes a URL into a cell or list item after an optional prefix. A URL over 72 characters becomes
   * an expandable preview of its first 64 characters; the full URL stays in the element. The context
   * names the row or link, so each expander has its own accessible name.
   */
  function writeUrl(element, prefix, url, context) {
    element.textContent = prefix + (url.length <= 72 ? url : "");
    if (url.length <= 72) return;
    const details = document.createElement("details");
    const preview = document.createElement("summary");
    preview.className = "url-preview";
    preview.setAttribute("aria-label", "Show or hide full URL" + (context ? ": " + context : ""));
    preview.textContent = url.slice(0, 64) + "…";
    const full = document.createElement("div");
    full.className = "full-url";
    full.textContent = url;
    details.append(preview, full);
    element.append(details);
  }
  window.reviewerWriteUrl = writeUrl;

  // HTTP status codes in plain words. The number stays visible; the words say what it means.
  const statusWords = {201: "created", 302: "redirect", 404: "not found", 410: "gone", 422: "rejected", 500: "server error"};
  /** "302" becomes "302 redirect". Any other value, such as a URL or a count, is returned unchanged. */
  function statusLabel(value) {
    const text = String(value);
    return /^\d{3}$/.test(text) ? text + (Object.hasOwn(statusWords, text) ? " " + statusWords[text] : " status") : text;
  }
  window.reviewerStatusLabel = statusLabel;

  function render() {
    const body = get("all-urls-body");
    const lines = [];
    if (report) for (const suite of report.suites) for (const check of suite.checks) {
      lines.push(["Fixed suite · " + suite.label, check.url || "(no URL: counts stored links)", statusLabel(check.expected) || "(empty)",
        statusLabel(check.actual) || "(empty)", check.passed ? "Pass" : "Fail", suite.label + " check " + check.name + ", every URL under test"]);
    }
    const outcomes = {passed: "Pass", failed: "Fail", unverified: "Unverified"};
    for (const link of stream.links) {
      lines.push(["Your short link", [link.url + " → ", link.destination], "302 redirect to recorded destination",
        link.result ? statusLabel(link.result.redirectStatus) + " · " + labels[link.result.verdict] :
          link.outcome === "unverified" ? "Unverified · run checks to retry" : "Not tested yet",
        outcomes[link.outcome] || "Pending", "short link " + link.url + ", every URL under test"]);
    }
    // A row whose reply was rejected or missing after a completed run is "unverified", not pending.
    stream.rows.forEach((row, index) => {
      const result = row.result;
      const unverified = !result && row.outcome === "unverified";
      lines.push(["Your URL row " + (index + 1), row.input || "(blank)", row.expected ? labels[row.expected] : "Observe only",
        result ? labels[result.verdict] + (result.destination ? " · local short link → " + result.destination : "") :
          unverified ? "Unverified · run checks to retry" : "Not tested yet",
        unverified ? "Unverified" : !result ? "Pending" : !row.expected ? "Observed" : result.matched ? "Pass" : "Fail", "URL row " + (index + 1) + ", every URL under test"]);
    });
    body.replaceChildren();
    const query = get("url-search").value.trim().toLowerCase();
    const filter = get("url-filter").value === "all" ? "" : get("url-filter").value;
    let shown = 0;
    for (const line of lines) {
      if ((filter && filter !== line[4]) || !line.slice(0,5).join(" ").toLowerCase().includes(query)) continue;
      shown++;
      const row = body.insertRow();
      line.slice(0, 5).forEach((value, column) => {
        const cell = row.insertCell();
        if (column !== 1) cell.textContent = value;
        else if (Array.isArray(value)) writeUrl(cell, value[0], value[1], line[5]);
        else writeUrl(cell, "", value, line[5]);
      });
      if (line[4] === "Fail") row.className = "failed";
    }
    const fixed = report ? lines.length - stream.links.length - stream.rows.length : 0;
    const count = (n, word) => n + " " + word + (n === 1 ? "" : "s");
    get("all-urls-summary").textContent = query || filter ? (shown ? "Showing " + shown + " of " + lines.length + " results." : "No matching results. Try a different search or filter.") : count(lines.length, "URL") + " under test: " +
      (report ? count(fixed, "fixed-suite check") : "fixed suites pending, run checks to list them") + ", " +
      count(stream.links.length, "short link") + " from this session, " + count(stream.rows.length, "URL row") + " of yours.";
  }

  get("url-search").addEventListener("input", render);
  get("url-filter").addEventListener("change", render);
  document.addEventListener("reviewer-run-report", event => { report = event.detail; render(); });
  document.addEventListener("reviewer-stream-state", event => { stream = event.detail; render(); });
  render();
})();
