/** Choreography for the mobile shell. No animation owns a navigation or audio callback. */
const root = document.documentElement;
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const snap = "cubic-bezier(.16,1,.3,1)";

function install() {
  const abort = new AbortController();
  const {signal} = abort;
  const effects = new Set<Animation>();
  const visible = () => !document.hidden && !reduced.matches && root.dataset.motion !== "reduce";
  function animate(target: Element, frames: Keyframe[], duration: number, delay = 0) {
    const effect = target.animate(frames, {duration, delay, easing: snap, fill: "backwards"});
    effects.add(effect);
    effect.onfinish = effect.oncancel = () => effects.delete(effect);
    return effect;
  }

  // A small fan of paper cuts responds to touch, keyboard activation and stylus.
  function strike(event: MouseEvent) {
    if (!visible() || !(event.target instanceof Element)) return;
    const target = event.target.closest("a,button,summary,[role=radio],input[type=checkbox]");
    if (!target || target.matches(":disabled,[aria-disabled=true],[data-close]")) return;
    const box = target.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const x = event.detail ? event.clientX : box.left + box.width / 2;
    const y = event.detail ? event.clientY : box.top + box.height / 2;
    const fan = document.createElement("span");
    fan.className = "art-burst";
    fan.setAttribute("aria-hidden", "true");
    const host = target.closest<HTMLElement>("dialog[open], :fullscreen") ?? document.body;
    if (host !== document.body) {
      const bounds = host.getBoundingClientRect();
      fan.style.position = "absolute";
      fan.style.left = x - bounds.left + "px";
      fan.style.top = y - bounds.top + host.scrollTop + "px";
    } else {
      fan.style.left = x + "px";
      fan.style.top = y + "px";
    }
    host.append(fan);
    for (let i = 0; i < 6; i++) {
      const cut = document.createElement("i");
      fan.append(cut);
      const angle = i * 60 + (i % 2 ? 7 : 0);
      const distance = 27 + (i % 3) * 9;
      animate(cut, [
        {transform: `rotate(${angle}deg) translateY(8px) scaleY(.4)`, opacity: .86},
        {transform: `rotate(${angle}deg) translateY(${distance}px) scaleY(1)`, opacity: .7, offset: .44},
        {transform: `rotate(${angle}deg) translateY(${distance + 11}px) scaleY(.05)`, opacity: 0}
      ], 390 + i * 22);
    }
    setTimeout(() => fan.remove(), 535);
  }
  document.addEventListener("click", strike, {capture: true, signal});

  // Reveal below-the-fold blocks once, without hiding the page while waiting for JS.
  const sections = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      if (!isIntersecting) continue;
      sections.unobserve(target);
      if (visible()) animate(target, [
        {opacity: .25, translate: "0 18px", scale: ".98"},
        {opacity: 1, translate: "0 0", scale: "1"}
      ], 570);
    }
  }, {rootMargin: "0px 0px -68px"});
  for (const item of document.querySelectorAll(
    ".session-grid > section, .desk .panel, .library-grid section, .rhythm-panel, .guide-review .panel, .guide li"
  )) sections.observe(item);

  // React to changes of state, not the high frequency of incoming telemetry.
  const changes = new MutationObserver(records => {
    if (!visible()) return;
    for (const record of records) {
      const target = record.target as HTMLElement;
      const name = record.attributeName!;
      if (target.getAttribute(name) === record.oldValue) continue;
      if (name === "data-sport") {
        animate(target, [{clipPath: "inset(0 62% 0 0 round 26px)"}, {clipPath: "inset(0 round 26px)"}], 490);
      } else if (name === "data-playing" && target.dataset.playing === "true") {
        const art = target.querySelector(".sample-print");
        if (art) animate(art, [{scale: "1"}, {scale: ".974", offset: .16}, {scale: "1"}], 680);
      } else if (name === "aria-pressed" && target.getAttribute(name) === "true") {
        animate(target, [{scale: ".94"}, {scale: "1.025", offset: .4}, {scale: "1"}], 435);
      } else if (name === "hidden" && !target.hidden) {
        animate(target, [{opacity: .15, translate: "0 10px"}, {opacity: 1, translate: "0 0"}], 420);
      }
    }
  });
  for (const node of document.querySelectorAll(
    "#portrait-hero, #motion-primer, #sample-strip, #jump-plan, #running-plan, #record-metrics, #comparison-table, " +
    "#rhythm-dates, #records-dates, #device-choice, #main button[aria-pressed]:not(.glass-root *, .segmented *)"
  )) changes.observe(node, {attributes: true, attributeOldValue: true,
    attributeFilter: ["data-sport", "data-playing", "aria-pressed", "hidden"]});

  for (const counter of document.querySelectorAll("#live-count, #stage-count")) {
    let value = counter.textContent;
    const pulse = new MutationObserver(() => {
      if (counter.textContent === value) return;
      value = counter.textContent;
      if (visible() && root.dataset.lamps !== "off" && counter.getClientRects().length) {
        animate(counter, [{scale: "1.07", translate: "0 -2px"}, {scale: "1", translate: "0 0"}], 170);
      }
    });
    pulse.observe(counter, {childList: true});
    signal.addEventListener("abort", () => pulse.disconnect());
  }
  function sync() {
    root.toggleAttribute("data-suspended", document.hidden);
    if (!visible()) effects.forEach(effect => effect.cancel());
  }
  const preference = new MutationObserver(sync);
  preference.observe(root, {attributes: true, attributeFilter: ["data-motion"]});
  document.addEventListener("visibilitychange", sync, {signal});
  reduced.addEventListener("change", sync, {signal});
  sync();
  return () => {
    abort.abort();
    changes.disconnect();
    sections.disconnect();
    preference.disconnect();
    effects.forEach(effect => effect.cancel());
    root.removeAttribute("data-suspended");
  };
}

export function attach(layout: MediaQueryList) {
  let dispose: (() => void) | undefined;
  function switchLayout() {
    dispose?.();
    dispose = layout.matches ? install() : undefined;
  }
  layout.addEventListener("change", switchLayout);
  switchLayout();
}
