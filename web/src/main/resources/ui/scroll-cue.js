"use strict";

// Results tables can be wider than their scroll region on a narrow screen. When one is, show a
// visible "scroll sideways" hint above it, tie the hint to the region for assistive technology and
// shade the edge that has more columns. The regions themselves keep their own labels and focus.
(() => {
  if (typeof ResizeObserver !== "function" || typeof MutationObserver !== "function") return;
  const hints = new WeakMap();
  const watched = new WeakSet();
  let next = 0;

  function update(wrap) {
    const hint = hints.get(wrap);
    if (!hint) return;
    const overflow = wrap.isConnected && wrap.scrollWidth > wrap.clientWidth + 1;
    wrap.classList.toggle("scrollable", overflow);
    if (hint.hidden === overflow) hint.hidden = !overflow;
    const described = (wrap.getAttribute("aria-describedby") || "").split(" ").filter(id => id && id !== hint.id);
    if (overflow) described.push(hint.id);
    if (described.length) wrap.setAttribute("aria-describedby", described.join(" "));
    else wrap.removeAttribute("aria-describedby");
  }

  const resize = new ResizeObserver(entries => {
    for (const entry of entries) {
      if (!entry.target.isConnected) {
        resize.unobserve(entry.target);
        continue;
      }
      const wrap = entry.target.closest(".table-wrap");
      if (wrap) update(wrap);
    }
  });

  function watch(element) {
    if (watched.has(element)) return;
    watched.add(element);
    resize.observe(element);
  }

  function scan() {
    for (const wrap of document.querySelectorAll(".table-wrap")) {
      if (!hints.has(wrap)) {
        const hint = document.createElement("p");
        hint.className = "scroll-hint";
        hint.id = "scroll-hint-" + ++next;
        hint.hidden = true;
        hint.textContent = "This table is wider than the screen. Scroll it sideways to see every column.";
        wrap.before(hint);
        hints.set(wrap, hint);
      }
      watch(wrap);
      const table = wrap.querySelector("table");
      if (table) watch(table);
      update(wrap);
    }
  }

  new MutationObserver(scan).observe(document.body, {childList: true, subtree: true});
  scan();
})();
