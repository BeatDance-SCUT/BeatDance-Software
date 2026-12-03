import {MIN_PITCH_DURATION, type Beat} from "./audio.js";

import {drumOnset, pitchTiming, type Cue, type PitchedNote} from "./audio.js";

const TAU = Math.PI * 2;
const STRANDS = 34;
const COLUMNS = 112;
const RIPPLE_ORIGIN = .25;
const RIPPLE_CROSSING_S = .255;
const LAYER_DELAY_S = .014;
const RIPPLE_DECAY_S = .36;
const DRUM_WINDOW_S = (1 - RIPPLE_ORIGIN) * RIPPLE_CROSSING_S + LAYER_DELAY_S + RIPPLE_DECAY_S;
const MELODY_GLIDE_S = .15;
const MELODY_RELEASE_S = .22;

interface DrumHit {
  at: number;
  kick: number;
  hat: number;
}

interface MelodyCrest {
  start: number;
  end: number;
  glide: number;
  from: number;
  to: number;
  releaseAt: number;
}

function smoothStep(value: number) {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}

function liftAt(crest: MelodyCrest, time: number) {
  const pitch = crest.from + (crest.to - crest.from) * smoothStep((time - crest.start) / crest.glide);
  return pitch * (1 - smoothStep((time - crest.releaseAt) / MELODY_RELEASE_S));
}

function melodyCrests(beats: readonly Beat[], cues: readonly Cue[], duration: number) {
  const crests: MelodyCrest[] = [];
  function add(note: PitchedNote, cutoff: number, release?: number) {
    if (note.track !== "melody") return;
    const {end} = pitchTiming(note, cutoff, duration, release);
    const start = note.start_s;
    const length = end - start;
    if (length < MIN_PITCH_DURATION) return;
    crests.push({start, end, glide: Math.min(MELODY_GLIDE_S, length * .8),
      from: 0, to: (note.midi - 72) / 12, releaseAt: end});
  }
  for (const beat of beats) {
    if (!beat.music) continue;
    for (const note of beat.music.notes) {
      add(note, beat.music.cutoff_s ?? duration, beat.music.release_s?.melody);
    }
  }
  for (const cue of cues) {
    if (cue.note) add(cue.note, cue.cutoff_s ?? duration, 0.10);
  }
  crests.sort((a, b) => a.start - b.start);
  for (let i = 1; i < crests.length; i++) {
    const previous = crests[i - 1];
    const next = crests[i];
    // Carry the last pitch through the short gaps between articulated notes.
    if (next.start - previous.end <= .11) previous.releaseAt = Math.max(previous.end, next.start);
    next.from = liftAt(previous, next.start);
  }
  return crests;
}

// Layers of parallel filaments cross and fan out as their phase changes.
// Audio time drives the shape directly, so a seek reproduces the same image.
export function createLightField(canvas: HTMLCanvasElement) {
  const ctx = canvas.getContext("2d");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const reducedMotion = () => reduced.matches || document.documentElement.dataset.motion === "reduce";
  let width = 0, height = 0, pixelRatio = 1;
  let visible = true;
  let preview = true;
  let time = 0;
  let drums: DrumHit[] = [];
  let crests: MelodyCrest[] = [];
  let dirty = true;
  let frame = 0;
  let lastDraw = -Infinity;
  const previewStart = performance.now();

  function draw(now: number) {
    frame = 0;
    if (!ctx || !visible || document.hidden || !width || !height) return;
    const still = reducedMotion();
    const idle = preview && !still;
    if (!dirty && !idle) return;
    if (now - lastDraw < (idle ? 1000 / 30 : 1000 / 60) - 1) {
      requestDraw();
      return;
    }
    dirty = false;
    lastDraw = now;
    const phase = still ? 0 : idle ? (now - previewStart) * .00019 : time * .32;
    const recentDrums: DrumHit[] = [];
    if (!still && !idle) {
      for (let i = drums.findLastIndex(hit => hit.at <= time); i >= 0; i--) {
        const hit = drums[i];
        if (time - hit.at >= DRUM_WINDOW_S) break;
        recentDrums.push(hit);
      }
    }
    const crest = still || idle ? undefined : crests.findLast(crest => crest.start <= time);
    const lift = crest ? liftAt(crest, time) : 0;

    ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.globalCompositeOperation = "screen";
    for (let layer = 0; layer < 2; layer++) {
      const ink = ctx.createLinearGradient(0, 0, width, height * .3);
      ink.addColorStop(0, "transparent");
      ink.addColorStop(.17, layer ? "#886cf2" : "#3066c8");
      ink.addColorStop(.46, layer ? "#ce8aea" : "#56b9ff");
      ink.addColorStop(.72, layer ? "hsl(17 100% 75%)" : "hsl(168 92% 71%)");
      ink.addColorStop(1, layer ? "#ad799b" : "#6397e9");
      const shimmer = ctx.createLinearGradient(0, 0, width, 0);
      const center = .51 + .34 * Math.sin(phase * 1.1 + layer * 2.4);
      const edgeColor = layer ? "255 225 204" : "192 255 245";
      shimmer.addColorStop(center - .12, "transparent");
      shimmer.addColorStop(center, `rgb(${edgeColor})`);
      shimmer.addColorStop(center + .12, "transparent");
      const hatLight = recentDrums.length ? ctx.createLinearGradient(0, 0, width, 0) : undefined;
      const points = Array.from({length: COLUMNS + 1}, (_, col) => {
        const x = col / COLUMNS;
        const distance = Math.abs(x - RIPPLE_ORIGIN);
        const travel = distance * RIPPLE_CROSSING_S + layer * LAYER_DELAY_S;
        let wave = 0;
        let flash = 0;
        for (const hit of recentDrums) {
          const age = time - hit.at - travel;
          if (age < 0) continue;
          wave += hit.kick * smoothStep(age / .034) * Math.exp(-age / .13) * Math.cos(age * 15)
            * smoothStep((RIPPLE_DECAY_S - age) / .08);
          flash += hit.hat * smoothStep(age / .018) * Math.exp(-age / .05)
            * smoothStep((.15 - age) / .045);
        }
        if (hatLight && col % 4 === 0) {
          hatLight.addColorStop(x, `rgb(${edgeColor} / ${Math.min(.8, flash * 2.5)})`);
        }
        const ripple = wave * Math.exp(-distance * .72);
        return {
          a: x * TAU * .87 - phase + layer * 2.15,
          center: .51 + .085 * Math.sin(x * 3.4 + phase * .57) - .11 * x
            - lift * .09 * Math.sin(Math.PI * x) + .13 * ripple,
          spread: .28 + .26 * Math.cos(x * 3.8 + phase * .48 - layer * 1.3) + .055 * ripple,
        };
      });
      ctx.strokeStyle = ink;
      for (let row = 0; row < STRANDS; row++) {
        const f = row / (STRANDS - 1);
        const s = f - .5;
        const rim = Math.pow(Math.abs(s) * 2, 4);
        const glint = (1 + Math.cos(f * 14 - phase)) * .5;
        ctx.globalAlpha = .22 + rim * .48 + glint * .17;
        ctx.lineWidth = (.6 + .36 * glint + .4 * rim) * Math.min(1, height / 140);
        ctx.beginPath();
        for (let col = 0; col <= COLUMNS; col++) {
          const {a, center, spread} = points[col];
          const y = center + .19 * Math.sin(a + s * 1.85) + .089 * Math.sin(a * 1.65 + s * .84) + s * spread;
          if (col === 0) ctx.moveTo(0, height * y);
          else ctx.lineTo(width * col / COLUMNS, height * y);
        }
        ctx.stroke();
        if (row === 6 || row === STRANDS - 4) {
          ctx.save();
          ctx.strokeStyle = shimmer;
          ctx.globalAlpha = .64;
          ctx.lineWidth *= 2.2;
          ctx.shadowColor = layer ? "#ffa6ba" : "#63ffe2";
          ctx.shadowBlur = 5;
          ctx.stroke();
          if (hatLight && row === 6) {
            ctx.strokeStyle = hatLight;
            ctx.globalAlpha = 1;
            ctx.stroke();
          }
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
  new MutationObserver(invalidate).observe(document.documentElement, {attributes: true, attributeFilter: ["data-motion"]});
  document.addEventListener("visibilitychange", invalidate);

  return {
    setArrangement(beats: readonly Beat[], duration: number, includeMelody: boolean, cues: readonly Cue[] = []) {
      drums = beats.flatMap(beat => beat.notes.flatMap(note => {
        const at = drumOnset(beat, note);
        if (at >= (beat.cutoff_s ?? duration)) return [];
        return [{at, kick: note.track === "kick" ? note.velocity : 0,
          hat: note.track === "kick" ? 0 : note.velocity * (note.track === "hat" ? .25 + .75 * beat.brightness : .7)}];
      }));
      for (const cue of cues) {
        if (cue.drum) drums.push({at: cue.at_s, kick: 0, hat: cue.drum.velocity});
      }
      drums.sort((a, b) => a.at - b.at);
      crests = includeMelody ? melodyCrests(beats, cues, duration) : [];
      if (!reducedMotion()) invalidate();
    },
    setPlayhead(playhead: number, idle: boolean) {
      if (time === playhead && preview === idle) return;
      time = playhead;
      preview = idle;
      if (!reducedMotion()) invalidate();
    },
  };
}
