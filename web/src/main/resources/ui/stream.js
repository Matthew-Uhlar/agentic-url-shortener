"use strict";

(() => {
  const get = id => document.getElementById(id);
  const rows = get("stream-rows");
  const status = get("stream-status");
  const results = get("stream-results");
  const run = get("stream-run");
  const add = get("add-row");
  const sessionStatus = get("session-links-status");
  const storageKey = "reviewer.streamCases.v1";
  const linksKey = "reviewer.sessionLinks.v1";
  const expectations = ["", "allowed", "invalid", "disallowed"];
  const labels = {allowed: "Allowed", invalid: "Invalid format", disallowed: "Disallowed host"};
  // Short links created in this browser tab: code -> recorded destination. They are tested with
  // every stream run and never count against the 32 manual rows.
  const links = new Map();
  // code -> "pending", "passed", "failed" or "unverified" for the latest stream run.
  const outcomes = new Map();
  // This server's short links pasted into the URL rows: code -> outcome of their live redirect, which
  // passes only on a 302. A row expecting "Invalid format" is a deliberate negative check (an expired
  // or missing link), graded by its expectation alone and kept out of the redirect summary.
  const pasted = new Map();
  let version = 0;
  let restoring = true;
  let storageWarning = "";
  let latest = null;
  // True when the last stream request failed before any reply, so its URL rows are unverified, not pending.
  let rowsUnverified = false;
  // Combined redirect counts (session links and pasted short links, a duplicate code once), shared with the run summary.
  let redirects = {total: 0, passed: 0, failed: 0, unverified: 0, pending: 0};

  function save() {
    if (restoring) return;
    try {
      const cases = Array.from(rows.children, row => ({value: row.querySelector("input").value,
        expected: row.querySelector("select").value}));
      sessionStorage.setItem(storageKey, JSON.stringify(cases));
    } catch { /* storage full or unavailable; rows stay on the page */ }
  }

  function saved() {
    try {
      const cases = JSON.parse(sessionStorage.getItem(storageKey));
      if (!Array.isArray(cases) || cases.length > 32 || !cases.every(item => item && typeof item.value === "string" &&
          item.value.length <= 8192 && expectations.includes(item.expected))) return null;
      return cases;
    } catch {
      return null;
    }
  }

  function item(tag, text) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function hostPolicy() {
    return get("stream-policy").value === "any" ? "" : get("host").value;
  }

  function shortUrl(code) {
    return location.origin + "/s/" + code;
  }

  /** One of the three verdict strings. A non-string (such as ["invalid"]) is never looked up as a key. */
  function knownVerdict(verdict) {
    return typeof verdict === "string" && Object.hasOwn(labels, verdict);
  }

  /** A session link's entry in the stream report is used only when every field it needs is present. */
  function complete(result) {
    return !!result && typeof result === "object" && knownVerdict(result.verdict) && typeof result.reason === "string" &&
      Number.isInteger(result.redirectStatus) && result.redirectStatus >= 100 && result.redirectStatus <= 599 &&
      typeof result.destination === "string";
  }

  /** The live redirect of a session link, graded against the destination recorded when it was created. */
  function redirectGrade(result, recorded, host) {
    if (!complete(result) || !coherentRedirect(result, host)) return {pass: false, outcome: "unverified", text: "Unverified · run checks to retry"};
    if (result.redirectStatus === 302 && result.destination === recorded) {
      return {pass: true, outcome: "passed", text: "Pass · 302 redirect to recorded destination"};
    }
    return {pass: false, outcome: "failed", text: result.redirectStatus === 302 ? "Fail · 302 redirect to " + result.destination :
      result.redirectStatus === 410 ? "Fail · 410 gone: expired, the link is no longer served" :
      result.redirectStatus === 404 ? "Fail · 404 not found: the server no longer has this link" : "Fail · " + statusLabel(result.redirectStatus)};
  }

  /** The code of a short link on this server in a URL row, or null for any other input. */
  function pastedCode(input) {
    const prefix = shortUrl("");
    if (typeof input !== "string" || !input.startsWith(prefix)) return null;
    const code = input.slice(prefix.length);
    return /^[a-zA-Z0-9]{8}$/.test(code) ? code : null;
  }

  /** A '.' or '..' path segment, plain or percent-encoded, as Destinations.hasDotSegment finds it. */
  function hasDotSegment(path) {
    return path.replace(/%2e/gi, ".").split("/").some(segment => segment === "." || segment === "..");
  }

  // Mirrors Destinations.isCanonical in Java: the exact string the resolver may send in Location.
  // The raw text is checked, never a browser-parsed URL, which would fold case, drop :443 or decode.
  // Canonical means lower-case "https", a lower-case ASCII DNS host with no port or user, java.net.URI
  // path, query and fragment characters only (all ASCII: the resolver percent-encodes the rest),
  // well-formed escapes, no encoded control character and no dot segment.
  const DNS_NAME = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
  const URI_PATH = /^(?:[A-Za-z0-9\-_.!~*'();:@&=+$,/]|%[0-9A-Fa-f]{2})*$/;
  const URI_QUERY = /^(?:[A-Za-z0-9\-_.!~*'();:@&=+$,/?[\]]|%[0-9A-Fa-f]{2})*$/;
  const ENCODED_CONTROL = /%(?:[01][0-9a-f]|7f)/i;
  function canonicalTarget(target) {
    if (typeof target !== "string" || target.length > 2048 || ENCODED_CONTROL.test(target)) return false;
    const parts = /^https:\/\/([^/?#]*)([^?#]*)(?:\?([^#]*))?(?:#([\s\S]*))?$/.exec(target);
    if (!parts) return false;
    const [, host, path, query, fragment] = parts;
    return host.length <= 253 && DNS_NAME.test(host) && URI_PATH.test(path) && !hasDotSegment(path) &&
      (query === undefined || URI_QUERY.test(query)) && (fragment === undefined || URI_QUERY.test(fragment));
  }

  /** ASCII-only lower case, as Destinations.asciiEqualsIgnoreCase compares hosts. */
  function asciiLower(text) {
    return text.replace(/[A-Z]/g, letter => letter.toLowerCase());
  }

  /**
   * A redirect is evidence only if its status, destination and verdict together are something Java
   * can return for the submitted host policy (UrlStream.test): a 302 to a canonical target, with the
   * verdict that target gets under the policy ("disallowed" only for another host under a host rule),
   * or a 404, 410 or 500 with no destination and the verdict "invalid". Anything else is
   * contradictory and graded unverified: never passed, never failed, never counted.
   */
  function coherentRedirect(result, host) {
    if (!knownVerdict(result.verdict) || typeof result.destination !== "string") return false;
    if (result.reasonCode !== redirectReasonCode(result)) return false;
    if (result.redirectStatus === 302) {
      if (!canonicalTarget(result.destination)) return false;
      const target = result.destination.slice("https://".length).split(/[/?#]/)[0];
      return result.verdict === (!host || target === asciiLower(host) ? "allowed" : "disallowed");
    }
    return [404, 410, 500].includes(result.redirectStatus) && result.destination === "" && result.verdict === "invalid";
  }

  /** The reason code Java's UrlStream.test gives a local short link with this status and verdict. */
  function redirectReasonCode(result) {
    switch (result.redirectStatus) {
      case 302: return result.verdict === "allowed" ? "allowed" : result.verdict === "disallowed" ? "host_policy" : null;
      case 404: return "short_link_missing";
      case 410: return "short_link_expired";
      case 500: return "stored_destination";
      default: return null;
    }
  }

  /**
   * The explanation shown for a local short link, written here from the validated status, verdict
   * and destination (the same words Java uses), so a reply's own text can never contradict its grade.
   */
  function redirectReason(result, host) {
    switch (result.redirectStatus) {
      case 302: return "Local short link → " + result.destination + ". " + (result.verdict === "disallowed" ?
        "The URL is valid HTTPS but the rule allows only " + host + "." : !host ?
        "The URL satisfies the HTTPS destination rules." : "The URL satisfies the HTTPS destination rules and matches " + host + ".");
      case 404: return "This server has no short link with this code (404).";
      case 410: return "This local short link has expired (410), so it no longer points to a destination.";
      default: return "The stored destination failed validation and was not sent.";
    }
  }

  function setOutcomes(outcome) {
    for (const code of links.keys()) outcomes.set(code, outcome);
    pasted.clear();
    for (const row of rows.children) {
      const code = pastedCode(row.querySelector("input").value);
      if (code && row.querySelector("select").value !== "invalid") pasted.set(code, outcome);
    }
  }

  // When a link is checked twice (created here and pasted into a row), the worse outcome counts once.
  const rank = {passed: 0, pending: 1, unverified: 2, failed: 3};
  function worse(a, b) {
    return a === undefined ? b : b === undefined ? a : rank[b] > rank[a] ? b : a;
  }

  /**
   * "All live redirects passed" only once every requested redirect check has completed and passed:
   * each session link and each short link pasted into a URL row, a duplicate counted once.
   */
  function sessionSummary() {
    const checks = new Map();
    for (const code of links.keys()) checks.set(code, outcomes.get(code));

    let additional = 0;
    for (const [code, outcome] of pasted) {
      if (!links.has(code)) additional++;
      checks.set(code, worse(checks.get(code), outcome));
    }
    const total = checks.size;
    redirects = {total, passed: 0, failed: 0, unverified: 0, pending: 0};
    for (const outcome of checks.values()) redirects[Object.hasOwn(redirects, outcome) ? outcome : "pending"]++;
    const failed = redirects.failed;
    const checked = redirects.passed + failed;
    const messages = [!total ? (location.pathname==="/rules" ? "Choose Add to Tests after shortening a URL, or paste a link below." : "Create a short link in this tab to add it here automatically.") :
      additional ? checked + " of " + total + " short links checked, " + additional + " additional from URL rows." :
      checked + " of " + total + " session links checked."];
    if (failed) messages.push(failed + " failed the live redirect.");
    if (checked < total) messages.push((total - checked) + " remaining to verify.");
    if (total > 0 && checked === total && failed === 0) messages.push("All live redirects passed.");
    sessionStatus.textContent = messages.join(" ") + storageWarning;
    sessionStatus.className = failed ? "failed" : "";
  }

  // Shared with url-list.js, which loads first: long URLs become an expandable preview.
  const writeUrl = window.reviewerWriteUrl;
  const statusLabel = window.reviewerStatusLabel;

  /** A long URL quoted inside a reason or result is shortened there; the URL cell keeps it in full. */
  function brief(text, url) {
    return typeof url === "string" && url.length > 72 ? text.split(url).join(url.slice(0, 64) + "…") : text;
  }

  /** Tells the Every URL under test list what this stream holds and its latest results. */
  function publish() {
    // display() replaces every reply entry that failed validation with null, so only checked results are shown.
    const linkList = Array.from(links, ([code, destination], index) => {
      const result = latest && latest.links[index];
      return {url: shortUrl(code), destination, result: result || null, outcome: outcomes.get(code)};
    });
    const rowList = Array.from(rows.children, (row, index) => {
      const result = latest ? latest.results[index] : null;
      return {input: row.querySelector("input").value, expected: row.querySelector("select").value, result,
        outcome: result ? "tested" : latest || rowsUnverified ? "unverified" : "pending"};
    });
    document.dispatchEvent(new CustomEvent("reviewer-stream-state", {detail: {links: linkList, rows: rowList, redirects}}));
  }

  function invalidate(message = "Addresses changed. Choose Test URLs to update results.") {
    version++;
    latest = null;
    rowsUnverified = false;
    results.replaceChildren();
    get("session-policy").textContent = hostPolicy() || "Any valid HTTPS host";
    const empty = rows.children.length === 0 && links.size === 0;
    status.textContent = empty ? "Add a URL row to start." : message;
    run.disabled = empty;
    add.disabled = rows.children.length >= 32;
    setOutcomes("pending");
    sessionSummary();
    save();
    publish();
  }

  function enroll(record) {
    if (!record || typeof record.code !== "string" || !/^[a-zA-Z0-9]{8}$/.test(record.code) || typeof record.destination !== "string" ||
        record.destination.length > 2048 || !record.destination.startsWith("https://") || links.has(record.code)) return false;
    links.set(record.code, record.destination);
    outcomes.set(record.code, "pending");
    const entry = item("li");
    writeUrl(entry, "Short link " + shortUrl(record.code) + " → ", record.destination, "short link " + shortUrl(record.code) + ", your short links");
    get("session-links").append(entry);
    return true;
  }

  /** Rows are numbered by position, so an input's label matches "URL row N" in both result tables after a removal. */
  function renumber() {
    Array.from(rows.children).forEach((row, index) => {
      const n = index + 1;
      row.controls.caption.textContent = "URL " + n;
      row.controls.select.setAttribute("aria-label", "Expected result for URL " + n);
      row.controls.remove.setAttribute("aria-label", "Remove URL " + n);
    });
  }

  function addRow(value = "", focus = false, expected = "") {
    if (rows.children.length >= 32) return;
    const row = item("div");
    row.className = "stream-row";
    const label = item("label");
    const caption = item("span");
    const input = item("input");
    input.type = "text";
    input.maxLength = 8192;
    input.value = value;
    input.autocomplete = "off";
    input.spellcheck = false;
    label.append(caption, input);
    const expectation = item("label", "Expected result");
    const select = item("select");
    for (const [value, name] of [["", "Observe only"], ["allowed", "Allowed"], ["invalid", "Invalid format"], ["disallowed", "Disallowed host"]]) {
      const option = item("option", name);
      option.value = value;
      select.append(option);
    }
    select.value = expected;
    expectation.append(select);
    const remove = item("button", "Remove");
    remove.type = "button";
    remove.addEventListener("click", () => {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      renumber();
      invalidate();
      (next ? next.querySelector("input") : add).focus();
    });
    row.append(label, expectation, remove);
    row.controls = {caption, select, remove};
    rows.append(row);
    renumber();
    invalidate();
    if (focus) input.focus();
  }

  function display(report, host) {
    const table = item("table");
    table.className = "result-table";
    table.setAttribute("aria-label", "URL test results");
    const header = table.createTHead().insertRow();
    for (const title of ["URL under test", "Result", "Why", "Expectation"]) {
      const cell = item("th", title);
      cell.scope = "col";
      header.append(cell);
    }
    const body = table.createTBody();
    let passed = 0;
    // Counts shown to the reviewer come only from rows that passed validation, never the server's totals.
    const counts = {allowed: 0, invalid: 0, disallowed: 0, matched: 0, graded: 0, unverified: 0};
    Array.from(links).forEach(([code, destination], index) => {
      const result = report.links[index];
      const grade = redirectGrade(result, destination, host);
      outcomes.set(code, grade.outcome);
      if (grade.outcome === "unverified") report.links[index] = null;
      if (grade.pass) passed++;
      if (grade.outcome !== "unverified") counts[result.verdict]++;
      const row = body.insertRow();
      writeUrl(row.insertCell(), "Your short link " + shortUrl(code) + " → ", destination, "short link " + shortUrl(code) + ", URL test results");
      const usable = grade.outcome !== "unverified";
      for (const value of [usable ? labels[result.verdict] : "Unverified",
        usable ? brief(redirectReason(result, host), result.destination) : "The check reply was incomplete.", brief(grade.text, usable ? result.destination : "")]) {
        row.insertCell().textContent = value;
      }
      if (grade.outcome === "failed") row.className = "failed";
    });
    const graded = new Map();
    // One code has one stored destination, so two 302 rows naming different targets for the same
    // pasted code contradict each other: every row of that code is unverified. A 302 followed by a
    // 404 or 410 (the link expired or was removed between checks) is not a conflict.
    const targets = new Map();
    Array.from(rows.children).forEach((inputRow, index) => {
      const code = pastedCode(inputRow.querySelector("input").value);
      const result = report.results[index];
      if (!code || !result || typeof result !== "object" || result.redirectStatus !== 302) return;
      if (!targets.has(code)) targets.set(code, new Set());
      targets.get(code).add(result.destination);
    });
    const conflicting = code => !!code && targets.has(code) && targets.get(code).size > 1;
    // The server returns manual checks in submission order. Grade every requested row before
    // combining duplicate codes so a missing reply can never inherit another row's success.
    Array.from(rows.children).forEach((inputRow, index) => {
      const input = inputRow.querySelector("input").value;
      const expected = inputRow.querySelector("select").value;
      const code = pastedCode(input);
      const result = report.results[index];
      const targetKnown = links.has(code);
      const usable = !!result && typeof result === "object" && result.input === input && (result.expected ?? "") === expected &&
        knownVerdict(result.verdict) && (!expected || result.matched === (result.verdict === expected)) &&
        typeof result.reason === "string" &&
        // Java sends redirect fields only for this server's short links; on any other input they are contradictory.
        (code ? complete(result) && coherentRedirect(result, host) && !conflicting(code) :
          result.redirectStatus === undefined && result.destination === undefined);
      if (code && expected !== "invalid") {
        let outcome = "unverified";
        if (usable) {
          const correctTarget = !targetKnown || result.destination === links.get(code);
          outcome = result.redirectStatus === 302 && correctTarget ? "passed" : "failed";
        }
        graded.set(code, worse(graded.get(code), outcome));
      }
      const row = body.insertRow();
      if (expected) counts.graded++;
      if (!usable) {
        if (expected) counts.unverified++;
        report.results[index] = null;
        writeUrl(row.insertCell(), "", input || "(blank)", "URL row " + (index + 1) + ", URL test results");
        for (const value of ["Unverified", "The check reply was incomplete.", "Unverified"]) row.insertCell().textContent = value;
        return;
      }
      const grade = (result.expected ? (result.matched ? "Pass" : "Fail") + " · expected " + labels[result.expected] : "Observed") +
        (result.redirectStatus === undefined ? "" : " · live check " + statusLabel(result.redirectStatus));
      counts[result.verdict]++;
      if (expected && result.matched) counts.matched++;
      writeUrl(row.insertCell(), "", result.input || "(blank)", "URL row " + (index + 1) + ", URL test results");
      const reason = code ? redirectReason(result, host) : result.reason;
      for (const value of [labels[result.verdict], brief(reason, result.destination), grade]) row.insertCell().textContent = value;
      if (result.matched === false) row.className = "failed";
    });
    for (const code of pasted.keys()) pasted.set(code, graded.get(code) || "unverified");
    results.replaceChildren(table);
    status.textContent = "Host policy: " + (host || "any valid HTTPS host") + ". " + counts.allowed + " allowed, " +
      counts.invalid + " invalid, " + counts.disallowed + " disallowed. " + counts.matched + " of " + counts.graded + " expectations matched." +
      (counts.unverified ? " " + counts.unverified + " unverified." : "") +
      (links.size ? " " + passed + " of " + links.size + " short links redirect to their recorded destination." : "");
    latest = report;
    sessionSummary();
    publish();
  }

  add.addEventListener("click", () => addRow("", true));
  get("stream-form").addEventListener("input", () => invalidate());
  get("draft").addEventListener("input", () => invalidate());
  document.addEventListener("draft-rules-updated", () => invalidate());
  document.addEventListener("reviewer-checks-starting", () => invalidate("URL rows are pending verification."));
  async function testInputs() {
    if (!rows.children.length && !links.size) {
      // Nothing to send, but the run summary may have loaded after this script's first publication:
      // tell it the stream is empty rather than leave it without counts.
      publish();
      return;
    }
    const ticket = ++version;
    const host = hostPolicy();
    const form = new URLSearchParams({host});
    for (const row of rows.children) {
      form.append("url", row.querySelector("input").value);
      form.append("expected", row.querySelector("select").value);
    }
    const codes = Array.from(links.keys());
    run.disabled = true;
    latest = null;
    rowsUnverified = false;
    results.replaceChildren();
    setOutcomes("pending");
    sessionSummary();
    publish();
    status.textContent = "Checking your URLs…";
    let combined;
    try {
      // The server bounds each request. Send the manual rows only in the first batch.
      const batchSize = 1024;
      for (let start = 0; start === 0 || start < codes.length; start += batchSize) {
        const batch = codes.slice(start, start + batchSize);
        const body = start === 0 ? form : new URLSearchParams({host});
        for (const code of batch) body.append("link", code);
        const response = await fetch("/api/stream", {method: "POST", body});
        if (!response.ok) throw new Error("Stream rejected");
        const report = await response.json();
        if (version !== ticket) return;
        if (!report || !Array.isArray(report.results)) throw new Error("Unexpected report");
        if (report.links === undefined) report.links = [];
        if (!Array.isArray(report.links) || report.links.length !== batch.length) throw new Error("Unexpected links");
        report.links = report.links.map((entry, i) => entry?.input === shortUrl(batch[i]) ? entry : null);
        if (start === 0) {
          combined = report;
        } else {
          combined.links.push(...report.links);
          for (const key of ["allowed", "disallowed", "invalid", "total"]) combined[key] += report[key];
        }
      }
      display(combined, host);
    } catch {
      if (version !== ticket) return;
      status.textContent = "Could not check these URLs. Check the connection and try again.";
      if (combined) {
        display(combined, host);
        status.textContent = "Some checks did not finish. Choose Test URLs to retry.";
      } else {
        rowsUnverified = true;
        setOutcomes("unverified");
        sessionSummary();
        publish();
      }
    } finally {
      if (version === ticket) run.disabled = false;
    }
  }

  document.addEventListener("reviewer-check-session", testInputs);
  document.addEventListener("reviewer-link-created", event => {
    if (!enroll(event.detail)) return;
    try {
      sessionStorage.setItem(linksKey, JSON.stringify(Array.from(links, ([code, destination]) => ({code, destination}))));
      storageWarning = "";
    } catch {
      storageWarning = " Browser storage is full or unavailable. Keep this page open to retain all links.";
    }
    invalidate("Your new short link was added. Checking your URLs…");
    return testInputs();
  });
  get("stream-form").addEventListener("submit", event => {
    event.preventDefault();
    return testInputs();
  });

  try {
    const stored = JSON.parse(sessionStorage.getItem(linksKey) || "[]");
    if (!Array.isArray(stored)) throw new Error("Invalid session");
    for (const record of stored) enroll(record);
  } catch {
    storageWarning = " Saved session links could not be loaded.";
  }
  const restored = saved();
  if (restored) for (const item of restored) addRow(item.value, false, item.expected);
  else for (const value of ["https://docs.example/guide", "https://support.example/guide", "not a URL"]) addRow(value);
  restoring = false;
  invalidate(restored ? "Restored your test URLs. Test them again." : "Edit the sample URLs or test them as written.");
})();
