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
  const mobileArt = matchMedia(document.querySelector<HTMLLinkElement>('link[href="/onyx.css"]')?.media || "all");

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
      if (mobileArt.matches) {
        // Keep the live wave samples, printing them as cut paper instead of light trails.
        ctx.globalCompositeOperation = "source-over";
        const color = layer ? "#ffe4ad" : "#ff5935";
        const pitch = (col: number) => {
          const point = points[col];
          return height * (point.center + .23 * Math.sin(point.a) - point.spread * .12);
        };
        const step = Math.max(1, Math.floor(COLUMNS / 20));
        for (let col = 0; col < COLUMNS; col += step) {
          const next = Math.min(COLUMNS, col + step);
          const x = width * col / COLUMNS, end = width * next / COLUMNS;
          const y = pitch(col), tip = pitch(next);
          plane(ctx, color, [x, y], [end, tip], [end, height + 1], [x, height + 1]);
          plane(ctx, layer ? "#ffba2d" : "#dd321e", [x, y], [end, height], [x, height]);
        }
        continue;
      }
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

function disc(ctx: CanvasRenderingContext2D, x: number, y: number, radius: number, color: string) {
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, TAU);
  ctx.fill();
}

function stroke(ctx: CanvasRenderingContext2D, color: string, weight: number, points: number[][]) {
  ctx.beginPath();
  ctx.strokeStyle = color;
  ctx.lineWidth = weight;
  ctx.moveTo(points[0][0], points[0][1]);
  for (const [x, y] of points.slice(1)) ctx.lineTo(x, y);
  ctx.stroke();
}

// Split each moving limb into two triangular colour planes at the joint.
function plane(ctx: CanvasRenderingContext2D, ink: string, ...points: number[][]) {
  ctx.fillStyle = ink;
  ctx.beginPath();
  for (const [x,y] of points) ctx.lineTo(x,y);
  ctx.closePath();
  ctx.fill();
}

function facet(ctx: CanvasRenderingContext2D, from: number[], to: number[], width: number, face: string, side: string) {
  const dx = to[0] - from[0], dy = to[1] - from[1];
  const unit = width / Math.max(1, Math.hypot(dx, dy));
  const a = [from[0] - dy * unit, from[1] + dx * unit];
  const b = [from[0] + dy * unit, from[1] - dx * unit];
  const c = [to[0] + dy * unit * .55, to[1] - dx * unit * .55];
  const d = [to[0] - dy * unit * .55, to[1] + dx * unit * .55];
  plane(ctx, face, a, b, c, d);
  plane(ctx, side, b, c, d);
}

function stride(ctx: CanvasRenderingContext2D, phase: number, rest: boolean,
                palette: {ink: string; rope: string; hot: string; paper: string; grid: string}) {
  const {ink, rope, hot, paper, grid} = palette;
  const angular = ctx.lineJoin === "bevel";
  const swing = Math.cos(phase * Math.PI);
  const rise = rest ? 0 : Math.abs(Math.sin(phase * Math.PI)) * 9;
  const hip = [183, 136 - rise], shoulder = [208, 92 - rise];
  const rail = 213;
  for (const y of [rail, rail + 10, rail + 19]) stroke(ctx, grid, 1, [[30, y], [338, y]]);
  for (let i = 0; i < 6; i++) {
    const x = 50 + 43 * i;
    stroke(ctx, grid, 1, [[x, rail + 19], [x + 20, rail]]);
  }
  const limb = (sign: number, back: boolean) => {
    const direction = swing * sign;
    const lifted = Math.max(0, -direction);
    const knee = [hip[0] + 10 + 28 * direction, hip[1] + 33 - 10 * Math.max(0, direction)];
    const foot = [hip[0] + 46 * direction - 12 * lifted, rail - 6 - (rest ? 0 : 25 * lifted + rise / 2)];
    const elbow = [shoulder[0] - 15 + direction * -24, shoulder[1] + 29];
    const hand = [elbow[0] + 30, elbow[1] - 17 + 9 * direction];
    const color = back ? rope : ink;
    stroke(ctx, color, 12, [hip, knee, foot]);
    stroke(ctx, back ? rope : hot, 7, [foot, [foot[0] + 16, foot[1]]]);
    stroke(ctx, color, 8, [shoulder, elbow, hand]);
    if (angular) {
      facet(ctx, hip, knee, 13, color, back ? hot : paper);
      facet(ctx, knee, foot, 9, color, grid);
      facet(ctx, shoulder, elbow, 8, color, back ? hot : grid);
    }
    disc(ctx, hand[0], hand[1], 4, back ? rope : hot);
    if (!rest && Math.abs(direction) > .8 && direction > 0) {
      stroke(ctx, hot, 2, [[foot[0] - 12, rail - 4], [foot[0] - 17, rail - 11]]);
      stroke(ctx, hot, 2, [[foot[0] + 21, rail - 4], [foot[0] + 26, rail - 12]]);
    }
  };
  limb(-1, true);
  stroke(ctx, hot, 25, [hip, shoulder]);
  if (angular) facet(ctx, shoulder, hip, 26, hot, ink);
  stroke(ctx, paper, 2, [[hip[0] + 6, hip[1] - 9], [shoulder[0] + 3, shoulder[1] + 8]]);
  limb(1, false);
  disc(ctx, shoulder[0] + 14, shoulder[1] - 26, 14, ink);
  stroke(ctx, paper, 3, [[shoulder[0] + 9, shoulder[1] - 29], [shoulder[0] + 24, shoulder[1] - 32]]);
}

/** One pose cycle per beat. Repeated status packets leave the pose alone. */
export function jumpPrint(canvas: HTMLCanvasElement, running = false) {
  const ctx = canvas.getContext("2d")!;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let beat: number | undefined;
  let tone = 0;
  let started = 0;
  let period = 500;
  let frame = 0;
  let width = 0, height = 0;
  let angular = false;
  const palette = {ink: "", paper: "", rope: "", field: "", hot: "", grid: ""};

  function draw(now: number) {
    cancelAnimationFrame(frame);
    if (!width || !height) return;
    const quiet = reduced.matches || document.documentElement.dataset.motion === "reduce";
    const lamps = document.documentElement.dataset.lamps !== "off";
    const elapsed = (now - started) / period;
    const jumping = beat !== undefined && lamps && !quiet && elapsed >= 0 && elapsed < 1;
    const lift = jumping ? Math.sin(elapsed * Math.PI) ** 1.4 : 0;
    ctx.clearRect(0, 0, width, height);
    const scale = Math.min(width / 370, height / 258);
    ctx.save();
    ctx.translate((width - 370 * scale) / 2, (height - 258 * scale) / 2);
    ctx.scale(scale, scale);
    const {ink, paper, rope, field, hot, grid} = palette;
    ctx.lineCap = angular ? "square" : "round";
    ctx.lineJoin = angular ? "bevel" : "round";
    // Offset colour plates and registration lines give the silhouette its depth.
    disc(ctx, 193, 117, 100, field);
    if (angular) {
      plane(ctx, hot, [193,17], [290,93], [193,117]);
      plane(ctx, paper, [43,191], [318,55], [152,184]);
      const shift = jumping ? 16 * Math.sin(elapsed * Math.PI) : 0;
      for (let i = 0; i < 3; i++) {
        const y = 97 + 13 * i;
        stroke(ctx, rope, 4, [[35 + shift, y], [108 + shift, y - 25]]);
      }
    }
    ctx.strokeStyle = grid;
    ctx.lineWidth = 1;
    for (let i = 0; i < 4; i++) {
      ctx.beginPath();
      ctx.ellipse(189, 120, 115 + 9 * i, 84 + 6 * i, -.31, 0, TAU);
      ctx.stroke();
    }
    for (const x of [31, 339]) for (const y of [27, 226]) {
      stroke(ctx, grid, 1, [[x - 4,y],[x + 4,y]]);
      stroke(ctx, grid, 1, [[x,y - 4],[x,y + 4]]);
    }
    if (running) {
      const phase = beat === undefined ? .3 : (beat - 1) + (jumping ? elapsed : 0);
      stride(ctx, phase, !jumping, palette);
    } else {
      const dy = lift * 32;
      const x = 182, y = 118 - dy;
      // The rope passes above the head, then beneath the feet during the jump.
      const sweep = jumping ? -Math.cos(elapsed * TAU) : -1;
      ctx.beginPath();
      ctx.moveTo(130, y + 16);
      ctx.bezierCurveTo(62, y + 16 + 142 * sweep, 285, y + 16 + 142 * sweep, 242, y + 10);
      ctx.strokeStyle = rope;
      ctx.lineWidth = 4 + (beat === undefined ? 0 : tone * 2);
      ctx.stroke();
      ctx.fillStyle = grid;
      ctx.beginPath();
      ctx.ellipse(188, 205, 39 - lift * 12, 3, 0, 0, TAU);
      ctx.fill();
      stroke(ctx, ink, 13, [[x-1,y+21],[x-14,y+50],[x+2+lift*8,y+79-lift*10]]);
      stroke(ctx, ink, 9, [[x+2+lift*8,y+79-lift*10],[x+15+lift*8,y+79-lift*10]]);
      stroke(ctx, ink, 13, [[x+11,y+19],[x+29,y+44],[x+19-lift*8,y+72-lift*13]]);
      stroke(ctx, ink, 9, [[x+19-lift*8,y+72-lift*13],[x+32-lift*8,y+72-lift*13]]);
      stroke(ctx, ink, 10, [[x-3,y-19],[x-25,y+11],[131,y+16]]);
      stroke(ctx, ink, 10, [[x+10,y-16],[x+35,y+11],[241,y+10]]);
      stroke(ctx, hot, 29, [[x+3,y-18],[x+4,y+15]]);
      if (angular) {
        facet(ctx, [x+3,y-19], [x+4,y+19], 25, hot, rope);
        facet(ctx, [x-1,y+21], [x-14,y+50], 12, ink, hot);
        facet(ctx, [x+11,y+19], [x+29,y+44], 11, ink, rope);
        facet(ctx, [x-3,y-19], [x-25,y+11], 9, ink, grid);
      }
      disc(ctx, x+7,y-47,14,ink);
      stroke(ctx, paper, 3, [[x-4,y-50],[x+18,y-54]]);
    }
    for (let i = 0; i < 4; i++) {
      const cx = 144 + 29 * i;
      ctx.fillStyle = beat === i + 1 && lamps ? hot : grid;
      ctx.fillRect(cx, 233, 20, beat === i + 1 && lamps ? 6 : 3);
    }
    ctx.restore();
    if (jumping) frame = requestAnimationFrame(draw);
  }

  function refresh() {
    const style = getComputedStyle(canvas);
    angular = !!style.getPropertyValue("--rope-card");
    for (const key of Object.keys(palette) as (keyof typeof palette)[])
      palette[key] = style.getPropertyValue("--print-" + key).trim();
    const rect = canvas.getBoundingClientRect();
    width = rect.width; height = rect.height;
    const ratio = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    draw(performance.now());
  }
  new ResizeObserver(refresh).observe(canvas);
  new MutationObserver(refresh).observe(document.documentElement,
    {attributes: true, attributeFilter: ["data-theme", "data-motion", "data-lamps"]});
  reduced.addEventListener("change", refresh);
  return (next?: number, bpm = 120, brightness = 0) => {
    if (next === beat && tone === brightness) return;
    if (next !== beat) started = performance.now();
    beat = next; tone = brightness;
    period = Math.min(900, 60_000 / Math.max(1, bpm));
    draw(performance.now());
  };
}

export interface SleeveStats {bars: number; beats: number; bpm: number | null; tone: [number, number] | null}

/** Print the average pace into the grooves and actual beat positions into the outer rim. */
export function recordSleeve(canvas: HTMLCanvasElement, stats: SleeveStats, beats?: Beat[], duration = 0) {
  const ctx = canvas.getContext("2d")!;
  const size = 192;
  canvas.width = canvas.height = size;
  const tones = ["#ccaaff", "#ff9872", "#a9d9b5", "#e5ce70"];
  const paper = tones[Math.abs(Math.round(stats.bpm ?? 0) + stats.bars) % tones.length];
  ctx.fillStyle = paper;
  ctx.fillRect(0, 0, size, size);
  ctx.save();
  if (getComputedStyle(canvas).getPropertyValue("--rope-card")) {
    plane(ctx, "#f04228", [0, 0], [192, 0], [0, 133]);
    plane(ctx, "#174789", [24, 192], [192, 51], [192, 192]);
    plane(ctx, "#ffcc32", [0, 141], [192, 17], [0, 158]);
  }
  ctx.translate(85, 101);
  disc(ctx, 0, 0, 76, "#262635");
  const grooves = 4 + Math.min(7, Math.floor(stats.bars / 2));
  for (let i = 0; i < grooves; i++) {
    ctx.beginPath();
    ctx.strokeStyle = i % 3 === 0 ? paper : "#656370";
    ctx.lineWidth = i % 3 === 0 ? 2 : 1;
    const offset = (stats.tone?.[1] ?? .5) * i * .34;
    ctx.arc(0, 0, 34 + 38 * i / grooves, offset, offset + TAU * .86);
    ctx.stroke();
  }
  disc(ctx, 0, 0, 24, paper);
  disc(ctx, 0, 0, 5, "#262635");
  if (beats && duration > 0) {
    const rim = new Float32Array(96);
    for (const b of beats) {
      if (b.cancelled_s != null) continue;
      const i = Math.max(0, Math.min(95, Math.floor(96 * b.target_s / duration)));
      rim[i] = Math.max(rim[i], .18 + b.brightness * .82);
    }
    rim.forEach((strength, i) => {
      if (!strength) return;
      const a = TAU * i / rim.length;
      stroke(ctx, "#262635", 2, [[78*Math.cos(a),78*Math.sin(a)],
        [(79 + strength*8)*Math.cos(a),(79 + strength*8)*Math.sin(a)]]);
    });
  }
  ctx.restore();
  ctx.fillStyle = "#262635";
  for (let i = 0; i < Math.min(12, stats.beats); i++) ctx.fillRect(157 + (i % 4) * 5, 7 + Math.floor(i/4)*4, 3, 2);
}
