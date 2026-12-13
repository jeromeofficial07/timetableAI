/* Drag-and-drop editing on the timetable grid (section view).
   On dragstart we ask the server which slots are legal; only those light up.
   On drop the server re-validates, so the browser is never trusted. */
(function () {
  const table = document.querySelector(".tt");
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (!table || !meta) return;
  const token = meta.content;
  let dragId = null;

  const toast = (msg) => {
    const t = document.createElement("div"); t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
    setTimeout(() => t.classList.add("show"), 10); setTimeout(() => { t.classList.remove("show"); setTimeout(() => t.remove(), 400); }, 3800);
  };
  const cell = (d, p) => table.querySelector(`td[data-d="${d}"][data-p="${p}"]`);
  const clear = () => {
    table.classList.remove("dragmode");
    table.querySelectorAll(".ok-move, .ok-swap, .dragging, .hover, .hover-bad").forEach((c) => c.classList.remove("ok-move", "ok-swap", "dragging", "hover", "hover-bad"));
  };

  table.querySelectorAll('td.slot[draggable="true"]').forEach((td) => {
    td.addEventListener("dragstart", async (e) => {
      dragId = td.dataset.id;
      e.dataTransfer.setData("text/plain", dragId); e.dataTransfer.effectAllowed = "move";
      setTimeout(() => { td.classList.add("dragging"); table.classList.add("dragmode"); }, 0);
      try {
        const r = await fetch(`/timetable/targets/${dragId}`, { credentials: "same-origin" });
        (await r.json()).targets.forEach((t) => { const c = cell(t.d, t.p); if (c) c.classList.add(t.kind === "swap" ? "ok-swap" : "ok-move"); });
      } catch (err) { toast("Could not check slots. Try again."); }
    });
    td.addEventListener("dragend", () => { clear(); dragId = null; });
  });

  table.querySelectorAll("td[data-d]").forEach((td) => {
    const legal = () => td.classList.contains("ok-move") || td.classList.contains("ok-swap");
    td.addEventListener("dragover", (e) => {
      if (!dragId) return;
      e.preventDefault();                                   // always allow the drop; the server decides
      td.classList.add(legal() ? "hover" : "hover-bad");
    });
    td.addEventListener("dragleave", () => td.classList.remove("hover", "hover-bad"));
    td.addEventListener("drop", async (e) => {
      e.preventDefault();
      if (!dragId) return;
      const res = await fetch("/timetable/move", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": token },
        body: JSON.stringify({ alloc_id: dragId, day: +td.dataset.d, start: +td.dataset.p }) });
      const data = await res.json().catch(() => ({ ok: false, message: "Unexpected error." }));
      if (data.ok) location.reload(); else { clear(); toast(data.message); }
    });
  });
})();