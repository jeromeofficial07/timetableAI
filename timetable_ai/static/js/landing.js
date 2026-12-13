/* Landing page choreography: GSAP + ScrollTrigger + Lenis.
   If any library is missing, the page degrades to a normal static page. */
(function () {
  const root = document.documentElement;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (s, el) => (el || document).querySelector(s);
  const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));

  if (typeof gsap === "undefined" || typeof ScrollTrigger === "undefined") {
    root.classList.remove("js"); const l = $("#loader"); if (l) l.remove();
    if (window.GridArt) { GridArt($("#heroCanvas")); GridArt($("#ctaCanvas"), { interactive: false }); }
    return;
  }
  gsap.registerPlugin(ScrollTrigger);
  root.classList.add("anim");
  try { history.scrollRestoration = "manual"; } catch (e) {}
  window.scrollTo(0, 0);

  /* ---- smooth scroll ---- */
  let lenis = null;
  if (!reduce && typeof Lenis !== "undefined") {
    lenis = new Lenis({ lerp: 0.085, wheelMultiplier: 0.95 });
    lenis.on("scroll", ScrollTrigger.update);
    gsap.ticker.add((t) => lenis.raf(t * 1000));
    gsap.ticker.lagSmoothing(0);
    $$('a[href^="#"]').forEach((a) => a.addEventListener("click", (e) => {
      const t = $(a.getAttribute("href")); if (t) { e.preventDefault(); lenis.scrollTo(t, { offset: -10, duration: 1.4 }); }
    }));
  }

  /* ---- generative canvases ---- */
  GridArt($("#heroCanvas"));
  GridArt($("#ctaCanvas"), { interactive: true, maxAlpha: 0.4 });

  /* ---- cursor + magnetic buttons (fine pointers only) ---- */
  if (matchMedia("(pointer: fine)").matches && !reduce) {
    root.classList.add("js-cursor");
    const dot = $("#cursorDot"), ring = $("#cursorRing");
    const dx = gsap.quickTo(dot, "x", { duration: 0.05 }), dy = gsap.quickTo(dot, "y", { duration: 0.05 });
    const rx = gsap.quickTo(ring, "x", { duration: 0.5, ease: "power3" }), ry = gsap.quickTo(ring, "y", { duration: 0.5, ease: "power3" });
    window.addEventListener("pointermove", (e) => { root.classList.add("moved"); dx(e.clientX); dy(e.clientY); rx(e.clientX); ry(e.clientY); }, { passive: true });
    $$("a, button, .fcard, .rule-list li").forEach((el) => {
      el.addEventListener("pointerenter", () => ring.classList.add("big"));
      el.addEventListener("pointerleave", () => ring.classList.remove("big"));
    });
    $$("[data-magnetic]").forEach((el) => {
      const mx = gsap.quickTo(el, "x", { duration: 0.6, ease: "elastic.out(1,.6)" });
      const my = gsap.quickTo(el, "y", { duration: 0.6, ease: "elastic.out(1,.6)" });
      el.addEventListener("pointermove", (e) => {
        const b = el.getBoundingClientRect();
        mx((e.clientX - (b.left + b.width / 2)) * 0.3); my((e.clientY - (b.top + b.height / 2)) * 0.4);
      });
      el.addEventListener("pointerleave", () => { mx(0); my(0); });
    });
  }

  /* ---- loader -> hero reveal ---- */
  const seen = (() => { try { return sessionStorage.getItem("tt-seen"); } catch (e) { return null; } })();
  const heroIn = () => {
    const tl = gsap.timeline({ defaults: { ease: "expo.out" } });
    tl.to(".mega .ln > span", { yPercent: 0, y: 0, duration: 1.5, stagger: 0.14 })
      .to("[data-hero]", { opacity: 1, y: 0, duration: 1.1, stagger: 0.1 }, "-=1.1")
      .from(".topbar", { yPercent: -180, opacity: 0, duration: 1, ease: "expo.out", clearProps: "transform,opacity" }, "-=1.2");
  };
  const loader = $("#loader");
  if (seen || reduce) {
    loader.remove(); heroIn();
  } else {
    const num = $("#loaderNum"), bar = $("#loaderBar"), counter = { v: 0 };
    gsap.timeline({ onComplete: () => { loader.remove(); try { sessionStorage.setItem("tt-seen", "1"); } catch (e) {} } })
      .to(counter, { v: 100, duration: 1.7, ease: "power2.inOut",
        onUpdate: () => { const v = Math.round(counter.v); num.textContent = v; bar.style.width = v + "%"; } })
      .to(".loader-num, .loader-top", { opacity: 0, y: -30, duration: 0.5, ease: "power2.in" }, "+=0.1")
      .to(loader, { yPercent: -100, duration: 1.1, ease: "expo.inOut" }, "-=0.2")
      .add(heroIn, "-=0.7");
  }

  /* ---- top bar theme + hide on scroll down ---- */
  const bar = $("#topbar");
  ScrollTrigger.create({ trigger: ".sheet", start: "top 80", onEnter: () => bar.classList.add("solid"), onLeaveBack: () => bar.classList.remove("solid") });
  let lastY = 0;
  ScrollTrigger.create({ start: 0, end: "max", onUpdate: (self) => {
    const y = self.scroll(); bar.classList.toggle("hide", y > lastY && y > 400); lastY = y; } });

  /* ---- hero parallax out ---- */
  if (!reduce) gsap.to(".hero-inner", { yPercent: -12, opacity: 0.2, ease: "none",
    scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: true } });

  /* ---- statement: words light up with scroll ---- */
  $$("[data-words]").forEach((el) => {
    el.innerHTML = el.textContent.trim().split(/\s+/).map((w) => `<span class="w">${w}</span>`).join(" ");
    gsap.fromTo($$(".w", el), { opacity: 0.14 }, { opacity: 1, ease: "none", stagger: 0.12,
      scrollTrigger: { trigger: el, start: "top 82%", end: "bottom 48%", scrub: true } });
  });

  /* ---- pinned timetable build ---- */
  const board = $("#board");
  const BLOCKED = [[0, 3], [1, 0], [2, 5], [3, 1], [4, 6]];
  // 0 = empty, 1-5 = subject colour, negative = first half of a lab (next cell is the second)
  const PATTERN = [
    [1, 2, 3, 0, 0, 0, 0],
    [0, 2, 1, 4, 0, -5, 5],
    [3, 4, 2, 1, 0, 0, 0],
    [4, 0, 1, 3, 0, -5, 5],
    [2, 3, 4, 2, 0, 1, 0],
  ];
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];
  const cells = [];
  PATTERN.forEach((row, d) => row.forEach((v, p) => {
    if (p === 4) { const g = document.createElement("div"); g.className = "cell lunch-gap"; board.appendChild(g); }
    const c = document.createElement("div"); c.className = "cell";
    c.dataset.d = d; c.dataset.p = p; c.dataset.v = v; c.textContent = p === 0 ? DAYS[d] : "";
    board.appendChild(c); cells.push(c);
  }));
  const apply = (c) => {
    const v = +c.dataset.v;
    if (v) { c.classList.add("f" + Math.abs(v)); c.textContent = ["", "DS", "DBMS", "OS", "MA", "LAB"][Math.abs(v)]; if (v < 0) c.classList.add("lab"); }
  };

  const steps = $$(".step");
  const LABELS = ["", "DS", "DBMS", "OS", "MA", "LAB"];
  const isBlocked = (c) => BLOCKED.some(([d, p]) => +c.dataset.d === d && +c.dataset.p === p);
  const fillers = cells.filter((c) => +c.dataset.v !== 0);

  /* Every cell's look is a pure function of scroll progress, so it reverses perfectly. */
  function render(progress) {
    cells.forEach((c) => {
      const v = +c.dataset.v, d = +c.dataset.d, p = +c.dataset.p;
      const showBlocked = progress > 0.36 && progress <= 0.64 && isBlocked(c);
      const filled = v !== 0 && progress > 0.66 + (fillers.indexOf(c) / fillers.length) * 0.28;
      c.className = "cell" + (showBlocked ? " blocked" : "") + (filled ? " f" + Math.abs(v) : "") + (filled && v < 0 ? " lab" : "");
      c.textContent = filled ? LABELS[Math.abs(v)] : showBlocked ? "×" : p === 0 ? DAYS[d] : "";
    });
  }

  if (reduce) {                       // static final state, no pinning
    render(1); steps.forEach((s) => (s.style.cssText = "position:static;opacity:1;visibility:visible;margin-bottom:28px"));
    $(".steps").style.minHeight = "0"; $(".pin-progress").remove(); $(".pin-copy").style.minHeight = "0";
  } else {
    render(0);
    const tl = gsap.timeline({ defaults: { ease: "power2.out" }, scrollTrigger: {
      trigger: ".pin", start: "top top", end: "+=260%", pin: true, scrub: 0.8, anticipatePin: 1,
      onUpdate: (self) => { render(self.progress); $("#pinBar").style.width = self.progress * 100 + "%"; } } });
    tl.from(cells, { scale: 0.7, opacity: 0, duration: 0.35, stagger: { each: 0.01 } }, 0)
      .to(steps[0], { autoAlpha: 0, y: -40, duration: 0.25 }, 0.95)
      .fromTo(steps[1], { autoAlpha: 0, y: 40 }, { autoAlpha: 1, y: 0, duration: 0.25 }, 1.1)
      .to(steps[1], { autoAlpha: 0, y: -40, duration: 0.25 }, 1.95)
      .fromTo(steps[2], { autoAlpha: 0, y: 40 }, { autoAlpha: 1, y: 0, duration: 0.25 }, 2.1)
      .to({}, { duration: 0.6 });     // hold the finished timetable for a beat
  }

  /* ---- rules + cards reveal ---- */
  gsap.from(".rule-list li", { opacity: 0, y: 50, duration: 1, ease: "expo.out", stagger: 0.1,
    scrollTrigger: { trigger: ".rule-list", start: "top 82%" } });
  gsap.from(".rules-head > *, .features > .kicker, .features > .h-xl", { opacity: 0, y: 40, duration: 1.1, ease: "expo.out", stagger: 0.12,
    scrollTrigger: { trigger: ".rules-head", start: "top 85%" } });
  gsap.from(".fcard", { opacity: 0, y: 70, duration: 1.1, ease: "expo.out", stagger: 0.09,
    scrollTrigger: { trigger: ".cards", start: "top 85%" } });
  $$(".fcard").forEach((c) => c.addEventListener("pointermove", (e) => {
    const b = c.getBoundingClientRect(); c.style.setProperty("--mx", e.clientX - b.left + "px"); c.style.setProperty("--my", e.clientY - b.top + "px");
  }));
  gsap.from(".cta-inner > *", { opacity: 0, y: 60, duration: 1.2, ease: "expo.out", stagger: 0.15,
    scrollTrigger: { trigger: ".cta", start: "top 70%" } });

  window.addEventListener("load", () => ScrollTrigger.refresh());
})();
