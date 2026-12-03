import type {Beat} from "./audio.js";

const TAU = Math.PI * 2;
const STRANDS = 34;
const COLUMNS = 112;

// Layers of parallel filaments cross and fan out as their phase changes.
// Audio time drives the shape directly, so a seek reproduces the same image.
export function createLightField(canvas: HTMLCanvasElement) {
  const ctx = canvas.getContext("2d");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let width = 0, height = 0, pixelRatio = 1;
  let visible = true;
  let preview = true;
  let time = 0;
  let beat: Beat | undefined;
  let withMelody = true;
  let dirty = true;
  let frame = 0;
  let lastDraw = -Infinity;
  const previewStart = performance.now();

  function draw(now: number) {
    frame = 0;
    if (!ctx || !visible || document.hidden || !width || !height) return;
    const still = reduced.matches;
    const idle = preview && !still;
    if (!dirty && !idle) return;
    if (now - lastDraw < 1000 / 32) {
      requestDraw();
      return;
    }
    dirty = false;
    lastDraw = now;
    const phase = still ? 0 : idle ? (now - previewStart) * .00019 : time * .32;
    const elapsed = beat ? Math.max(0, time - beat.target_s) : 0;
    const pulse = beat && !still ? Math.exp(-elapsed * 8) * (beat.beat === 1 ? 1 : .72) : 0;
    const brightness = still ? .5 : beat?.brightness ?? .48;
    const note = withMelody && !still ? beat?.music?.notes.find(n =>
      n.track === "melody" && n.start_s <= time && time < Math.min(n.end_s, beat?.music?.cutoff_s ?? Infinity)
    ) : undefined;
    // A smooth attack and release keep the crest continuous between pitches.
    const lift = note ? (note.midi - 67) / 16 *
      Math.min(1, (time - note.start_s) / .08, (note.end_s - time) / .08) : 0;

    ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.globalCompositeOperation = "screen";
    for (let layer = 0; layer < 2; layer++) {
      const ink = ctx.createLinearGradient(0, 0, width, height * .3);
      ink.addColorStop(0, "transparent");
      ink.addColorStop(.17, layer ? "#886cf2" : "#3066c8");
      ink.addColorStop(.46, layer ? "#ce8aea" : "#56b9ff");
      ink.addColorStop(.72, layer
        ? `hsl(17 100% ${68 + 15 * brightness}%)`
        : `hsl(168 92% ${62 + 18 * brightness}%)`);
      ink.addColorStop(1, layer ? "#ad799b" : "#6397e9");
      const shimmer = ctx.createLinearGradient(0, 0, width, 0);
      const center = .51 + .34 * Math.sin(phase * 1.1 + layer * 2.4);
      shimmer.addColorStop(center - .12, "transparent");
      shimmer.addColorStop(center, layer ? "#ffe1cc" : "#c0fff5");
      shimmer.addColorStop(center + .12, "transparent");
      ctx.strokeStyle = ink;
      for (let row = 0; row < STRANDS; row++) {
        const f = row / (STRANDS - 1);
        const s = f - .5;
        const rim = Math.pow(Math.abs(s) * 2, 4);
        const glint = (1 + Math.cos(f * 14 - phase)) * .5;
        ctx.globalAlpha = .22 + rim * .48 + glint * (.10 + brightness * .15);
        ctx.lineWidth = (.6 + .36 * glint + .4 * rim) * Math.min(1, height / 140);
        ctx.beginPath();
        for (let col = 0; col <= COLUMNS; col++) {
          const x = col / COLUMNS;
          const a = x * TAU * .87 - phase + layer * 2.15;
          const fold = Math.sin(a + s * 1.85);
          const twist = Math.cos(x * 3.8 + phase * .48 - layer * 1.3);
          const spine = .51 + .085 * Math.sin(x * 3.4 + phase * .57) - .11 * x;
          const y = spine + (.19 + pulse * .055) * fold
            + .089 * Math.sin(a * 1.65 + s * .84) + s * (.28 + .26 * twist)
            - lift * .09 * Math.sin(Math.PI * x);
          if (col === 0) ctx.moveTo(0, height * y);
          else ctx.lineTo(width * x, height * y);
        }
        ctx.stroke();
        if (row === 6 || row === STRANDS - 4) {
          ctx.save();
          ctx.strokeStyle = shimmer;
          ctx.globalAlpha = .75 + pulse * .25;
          ctx.lineWidth *= 2.2;
          ctx.shadowColor = layer ? "#ffa6ba" : "#63ffe2";
          ctx.shadowBlur = 5;
          ctx.stroke();
          ctx.restore();
        }
      }
    }
    ctx.globalAlpha = 1;
    if (idle) requestDraw();
  }

  function requestDraw() {
    if (!frame && visible && !document.hidden) frame = requestAnimationFrame(draw);
  }

  function invalidate() {
    dirty = true;
    requestDraw();
  }

  new ResizeObserver(([entry]) => {
    ({width, height} = entry.contentRect);
    pixelRatio = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    invalidate();
  }).observe(canvas);

  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible) invalidate();
  }).observe(canvas);
  reduced.addEventListener("change", invalidate);
  document.addEventListener("visibilitychange", invalidate);

  return (playhead: number, currentBeat: Beat | undefined, melody: boolean, idle: boolean) => {
    if (time === playhead && beat === currentBeat && withMelody === melody && preview === idle) return;
    time = playhead;
    beat = currentBeat;
    withMelody = melody;
    preview = idle;
    if (!reduced.matches) invalidate();
  };
}
