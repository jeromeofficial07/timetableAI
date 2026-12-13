/* Motion + interaction layer for the app screens.
   No dependencies. Everything degrades gracefully and respects reduced motion. */
(function () {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (s, el) => (el || document).querySelector(s);
  const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));

  /* ---- greeting by time of day ---- */
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  $$("[data-greet]").forEach((el) => (el.textContent = greeting));

  /* ---- count-up for dashboard stat tiles ---- */
  if (!reduce) $$(".stat b").forEach((el, i) => {
    const to = parseInt(el.textContent, 10);
    if (isNaN(to) || to === 0) return;
    const t0 = performance.now() + i * 70, dur = 900;
    el.textContent = "0";
    (function tick(t) {
      const p = Math.max(0, Math.min((t - t0) / dur, 1));
      el.textContent = Math.round(to * (1 - Math.pow(1 - p, 3)));
      if (p < 1) requestAnimationFrame(tick);
    })(performance.now());
  });

  /* ---- success messages fade away (errors stay) ---- */
  $$(".flash.ok").forEach((el) => setTimeout(() => {
    el.style.transition = "opacity .6s, transform .6s"; el.style.opacity = 0; el.style.transform = "translateY(-6px)";
    setTimeout(() => el.remove(), 650);
  }, 5000));

  /* ---- busy state for forms that opt in with data-busy="Text…" ---- */
  $$("form[data-busy]").forEach((f) => f.addEventListener("submit", () => {
    const b = f.querySelector("button"); if (b) { b.disabled = true; b.classList.add("busy"); b.textContent = f.dataset.busy; }
  }));

  /* ---- search box above long tables ---- */
  $$("table.data").forEach((table) => {
    const rows = Array.from(table.querySelectorAll("tr")).slice(1);
    if (rows.length < 8) return;
    const box = document.createElement("input");
    box.className = "tbl-search"; box.type = "search"; box.placeholder = "Search this list…";
    table.parentNode.insertBefore(box, table);
    box.addEventListener("input", () => {
      const q = box.value.trim().toLowerCase();
      rows.forEach((r) => { r.style.display = r.textContent.toLowerCase().includes(q) ? "" : "none"; });
    });
  });

  /* ---- cursor spotlight on cards ---- */
  $$(".card, .stat").forEach((c) => c.addEventListener("pointermove", (e) => {
    const b = c.getBoundingClientRect();
    c.style.setProperty("--mx", e.clientX - b.left + "px"); c.style.setProperty("--my", e.clientY - b.top + "px");
  }, { passive: true }));

  /* ---- sidebar: a highlight pill that glides to the hovered link ---- */
  const nav = $(".nav");
  if (nav && !matchMedia("(max-width: 960px)").matches) {
    const ind = document.createElement("span"); ind.className = "nav-ind"; nav.prepend(ind); nav.classList.add("has-ind");
    const links = $$("a", nav), active = links.find((a) => a.classList.contains("on"));
    const move = (a, instant) => {
      links.forEach((l) => l.classList.toggle("under", l === a));
      if (!a) { ind.style.opacity = 0; return; }
      if (instant) ind.style.transition = "none";
      ind.style.opacity = 1; ind.style.height = a.offsetHeight + "px"; ind.style.transform = `translateY(${a.offsetTop}px)`;
      if (instant) { void ind.offsetHeight; ind.style.transition = ""; }
    };
    move(active, true);
    links.forEach((a) => a.addEventListener("pointerenter", () => move(a)));
    nav.addEventListener("pointerleave", () => move(active));
  }

  /* ---- page wipe between screens ---- */
  const pt = $("#pt");
  const go = (url) => {
    if (!pt || reduce) { location.href = url; return; }
    pt.classList.add("cover"); setTimeout(() => { location.href = url; }, 420);
  };
  addEventListener("pageshow", (e) => { if (e.persisted && pt) pt.classList.remove("cover"); });
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if ((a.target && a.target !== "_self") || a.hasAttribute("download")) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || /export|template/.test(u.pathname)) return;
    if (u.pathname === location.pathname && u.search === location.search) return;
    e.preventDefault(); go(u.href);
  });

  /* ---- command palette: Ctrl/Cmd+K (or "/") ---- */
  const items = $$(".nav a").map((a) => ({ label: a.lastChild.textContent.trim(), href: a.href, hint: "Go to", dl: false }));
  if (items.length) {
    items.push({ label: "Export timetable as CSV", href: "/timetable/export.csv", hint: "Download", dl: true },
               { label: "Download Excel import template", href: "/import/template.xlsx", hint: "Download", dl: true });
    const root = document.createElement("div");
    root.className = "cmdk";
    root.innerHTML = '<div class="cmdk-box"><input placeholder="Jump to a page or action…" aria-label="Quick search"><ul></ul>' +
      '<div class="cmdk-foot">↑ ↓ to move · Enter to open · Esc to close</div></div>';
    document.body.appendChild(root);
    const input = $("input", root), list = $("ul", root);
    let shown = [], idx = 0;

    const render = () => {
      const q = input.value.trim().toLowerCase();
      shown = items.filter((i) => i.label.toLowerCase().includes(q));
      idx = Math.min(idx, Math.max(shown.length - 1, 0));
      list.innerHTML = shown.map((i, n) => `<li class="${n === idx ? "on" : ""}" data-n="${n}">${i.label}<small>${i.hint}</small></li>`).join("") ||
        '<li style="cursor:default">No matches</li>';
    };
    const open = () => { root.classList.add("open"); input.value = ""; idx = 0; render(); input.focus(); };
    const close = () => root.classList.remove("open");
    const choose = (i) => { if (!i) return; close(); i.dl ? (location.href = i.href) : go(i.href); };

    document.addEventListener("keydown", (e) => {
      const typing = /input|textarea|select/i.test(document.activeElement.tagName);
      if (((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") || (e.key === "/" && !typing)) { e.preventDefault(); open(); return; }
      if (!root.classList.contains("open")) return;
      if (e.key === "Escape") close();
      else if (e.key === "ArrowDown") { e.preventDefault(); idx = Math.min(idx + 1, shown.length - 1); render(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); idx = Math.max(idx - 1, 0); render(); }
      else if (e.key === "Enter") { e.preventDefault(); choose(shown[idx]); }
    });
    input.addEventListener("input", () => { idx = 0; render(); });
    list.addEventListener("click", (e) => { const li = e.target.closest("li[data-n]"); if (li) choose(shown[+li.dataset.n]); });
    root.addEventListener("mousedown", (e) => { if (e.target === root) close(); });
    const btn = $("#cmdBtn"); if (btn) btn.addEventListener("click", open);
  }
})();