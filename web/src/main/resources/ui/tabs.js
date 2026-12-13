"use strict";

(() => {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  const key = "reviewer.activeTab.v1";
  function select(tab, save = true) {
    for (const item of tabs) {
      const active = item === tab;
      item.setAttribute("aria-selected", String(active));
      item.tabIndex = active ? 0 : -1;
      document.getElementById(item.getAttribute("aria-controls")).hidden = !active;
    }
    if (!save) return;
    try { sessionStorage.setItem(key, tab.getAttribute("id")); } catch { /* storage unavailable */ }
  }
  try {
    const saved = tabs.find(item => item.getAttribute("id") === sessionStorage.getItem(key));
    if (saved) select(saved, false);
  } catch { /* storage unavailable */ }
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", event => {
      const keys = {Home: 0, End: tabs.length - 1, ArrowLeft: (index - 1 + tabs.length) % tabs.length,
        ArrowRight: (index + 1) % tabs.length};
      if (!Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      const target = tabs[keys[event.key]];
      select(target);
      target.focus();
    });
  }
  // A test view is independent of the two top-level tools.
  const get = id => document.getElementById(id);
  const views = ["rules", "links", "all", "history"];
  function show(view) {
    for (const name of views) {
      get("test-" + name).hidden = name !== view;
      get("view-" + name).setAttribute("aria-pressed", String(name === view));
    }
  }
  for (const view of views) get("view-" + view).addEventListener("click", () => show(view));
  if (location.hash === "#all-urls-title" || location.hash === "#stream-title") {
    select(get("rules-tab"));
    show(location.hash === "#all-urls-title" ? "all" : "links");
  }
})();
