"use strict";

(() => {
  const get = id => document.getElementById(id);
  const form = get("custom-link");
  const controls = get("link-controls");
  const destination = get("destination");
  const button = get("create-link");
  const status = get("link-status");
  const result = get("link-result");

  function setError(message) {
    status.textContent = message;
    status.classList.add("failed");
    destination.setAttribute("aria-invalid", "true");
    destination.setAttribute("aria-describedby", "host-preview link-status");
  }

  function clearError() {
    status.classList.remove("failed");
    destination.removeAttribute("aria-invalid");
    destination.setAttribute("aria-describedby", "host-preview");
  }

  async function reasonFor(response) {
    try {
      if (/json/i.test(response.headers.get("Content-Type") || "")) {
        const body = await response.json();
        if (body && typeof body.reason === "string" && body.reason && body.reason.length <= 300) return body.reason;
      }
    } catch { /* fall back to the generic message */ }
    return "";
  }

  function clearLink() {
    result.hidden = true;
    get("short-url").value = "";
    get("open-link").removeAttribute("href");
  }

  function proposedHost() {
    try {
      const text = destination.value;
      const url = new URL(text);
      if (!/^https:\/\//i.test(text) || !url.hostname || url.username || url.password || url.port) return "";
      return url.hostname;
    } catch {
      return "";
    }
  }

  function updateHost() {
    const host = proposedHost();
    // The preview is a polite live region tied to the input, so a screen reader hears which host it is
    // about to approve. Write it only when it changes, so each keystroke does not repeat the announcement.
    const preview = host || (destination.value ? "Enter a valid HTTPS destination" : "Enter a destination");
    if (get("approved-host").textContent !== preview) get("approved-host").textContent = preview;
    button.disabled = !host;
    status.textContent = "";
    clearError();
    clearLink();
  }

  destination.addEventListener("input", updateHost);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const approvedHost = proposedHost();
    if (controls.disabled || !approvedHost) return;
    controls.disabled = true;
    clearLink();
    clearError();
    let focusTarget = destination;
    status.textContent = "Creating the local short link.";
    try {
      const body = new URLSearchParams({destination: destination.value, approvedHost});
      const response = await fetch("/api/links", {method: "POST", body});
      if (response.status !== 201) {
        const tooLong = destination.value.length > 2048 || response.status === 413;
        setError(await reasonFor(response) || (tooLong ? "That URL is longer than 2,048 characters. Use a shorter URL." :
          response.status === 422 ? "Use an HTTPS URL with a DNS host, no credentials and the default port."
          : response.status === 503 ? "The session is full. Try again after a link expires."
          : "Could not create a short link. Check the URL and local server."));
        return;
      }
      const path = response.headers.get("Location");
      if (!/^\/s\/[a-zA-Z0-9]{8}$/.test(path)) throw new Error("Invalid local path");
      const expires = new Date(response.headers.get("Link-Expires-At"));
      const recordedDestination = await response.text();
      document.dispatchEvent(new CustomEvent("reviewer-link-created", {
        detail: {code: path.slice(3), destination: recordedDestination}
      }));
      const href = new URL(path, window.location.origin).href;
      get("short-url").value = href;
      get("open-link").href = href;
      result.hidden = false;
      focusTarget = get("short-url");
      status.textContent = "Added to Test your URLs in Rules & Tests. Open this short link to visit " + approvedHost + ". Expires at " +
        expires.toLocaleTimeString(undefined, {hour: "2-digit", minute: "2-digit", timeZoneName: "short"}) + ".";
    } catch {
      setError("Could not confirm the short link. Check the local server and try again.");
    } finally {
      controls.disabled = false;
      focusTarget.focus();
    }
  });

  get("view-session-tests").addEventListener("click", () => {
    get("rules-tab").click();
    get("view-links").click();
    get("stream-title").focus();
  });
  get("copy-link").addEventListener("click", async () => {
    const shortUrl = get("short-url");
    const current = shortUrl.value;
    if (!current) return;
    try {
      await navigator.clipboard.writeText(current);
      if (shortUrl.value === current) status.textContent = "Short link copied.";
    } catch {
      if (shortUrl.value !== current) return;
      shortUrl.focus();
      shortUrl.select();
      status.textContent = "The short URL is selected. Use your browser’s Copy command.";
    }
  });
  updateHost();
})();
