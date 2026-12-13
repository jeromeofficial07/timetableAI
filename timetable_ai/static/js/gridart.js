/* GridArt: a generative "solver" animation. Timetable cells light up one by one (labs as
   double-width blocks), then fade out and start again. Pointer proximity adds a red glow.
   Pauses when off-screen or the tab is hidden; static when the user prefers reduced motion. */
window.GridArt = function (cv, opts) {
  opts = Object.assign({ gap: 5, radius: 8, maxAlpha: 0.5, interactive: true, cell: 0 }, opts || {});
  const ctx = cv.getContext("2d");
  const palette = ["246,233,220", "239,224,196", "233,198,187", "243,217,211", "214,92,78"];
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let W = 0, H = 0, cols = 0, rows = 0, size = 0, cells = [], filled = 0;
  let mouse = { x: -999, y: -999 }, raf = 0, last = 0, acc = 0, visible = true;

  function build() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = cv.clientWidth; H = cv.clientHeight;
    cv.width = W * dpr; cv.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    size = opts.cell || Math.max(70, Math.min(W, H) / 6.5);
    cols = Math.ceil(W / size) + 1; rows = Math.ceil(H / size) + 1;
    cells = Array.from({ length: cols * rows }, () => ({ a: 0, t: 0, col: palette[0], lab: 0 }));
    filled = 0;
    if (reduce) for (let i = 0; i < cells.length * 0.35; i++) spawn(true);
  }

  function spawn(instant) {
    const i = (Math.random() * cells.length) | 0, c = cells[i];
    if (c.t || (i % cols) === cols - 1) return;
    const col = palette[(Math.random() * palette.length) | 0];
    c.t = 1; c.col = col; filled++;
    if (Math.random() < 0.22 && !cells[i + 1].t) {           // a "lab": two periods in a row
      cells[i + 1].t = 1; cells[i + 1].col = col; cells[i].lab = 1; filled++;
    }
    if (instant) { c.a = 1; if (c.lab) cells[i + 1].a = 1; }
  }

  function clearSome() {
    for (let k = 0; k < 6; k++) {
      const c = cells[(Math.random() * cells.length) | 0];
      if (c.t) { c.t = 0; c.lab = 0; filled--; }
    }
  }

  function draw() {
    ctx.clearRect(0, 0, W, H);
    const g = opts.gap, r = opts.radius;
    const ox = (W - cols * size) / 2, oy = (H - rows * size) / 2;
    for (let i = 0; i < cells.length; i++) {
      const c = cells[i], x = ox + (i % cols) * size + g / 2, y = oy + ((i / cols) | 0) * size + g / 2;
      c.a += (c.t - c.a) * 0.07;
      const w = size - g, h = size - g;
      ctx.beginPath(); ctx.roundRect(x, y, w, h, r);
      ctx.strokeStyle = "rgba(246,233,220,0.07)"; ctx.lineWidth = 1; ctx.stroke();
      if (c.a > 0.01) {
        ctx.fillStyle = `rgba(${c.col},${(c.a * opts.maxAlpha).toFixed(3)})`; ctx.fill();
        if (c.lab) { ctx.fillStyle = `rgba(214,92,78,${(c.a * 0.9).toFixed(3)})`; ctx.fillRect(x, y + r, 3, h - 2 * r); }
      }
      if (opts.interactive) {
        const dx = x + w / 2 - mouse.x, dy = y + h / 2 - mouse.y, d = Math.hypot(dx, dy);
        if (d < 170) { ctx.fillStyle = `rgba(214,92,78,${((1 - d / 170) * 0.38).toFixed(3)})`; ctx.fill(); }
      }
    }
  }

  function loop(t) {
    raf = requestAnimationFrame(loop);
    acc += Math.min(t - last, 50); last = t;
    if (acc > 120) { acc = 0; filled > cells.length * 0.5 ? clearSome() : spawn(); }
    draw();
  }
  function start() { if (!raf && !reduce && visible && !document.hidden) { last = performance.now(); raf = requestAnimationFrame(loop); } }
  function stop() { cancelAnimationFrame(raf); raf = 0; }

  new ResizeObserver(() => { build(); draw(); }).observe(cv);
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; visible ? start() : stop(); }).observe(cv);
  document.addEventListener("visibilitychange", () => (document.hidden ? stop() : start()));
  if (opts.interactive) window.addEventListener("pointermove", (e) => {
    const b = cv.getBoundingClientRect(); mouse.x = e.clientX - b.left; mouse.y = e.clientY - b.top;
  }, { passive: true });
  build(); draw(); start();
};
