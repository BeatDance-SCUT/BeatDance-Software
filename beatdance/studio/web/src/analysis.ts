import {sports, type Sport} from "./sport.js";
import {type Beat} from "./audio.js";

interface Marker {at_s: number; kind: string; label: string}
export interface Bar {key: string; label: string; begin: number; end: number; beats: Beat[]}

export function groupBars(beats: Beat[], duration: number): Bar[] {
  const bars: Bar[] = [];
  for (const beat of beats) {
    if (beat.cancelled_s !== null) continue;
    const key = beat.span + "." + beat.bar;
    const previous = bars.at(-1);
    const end = Math.min(duration, beat.target_s + 60 / beat.drum_bpm);
    if (previous?.key === key) {
      previous.beats.push(beat);
      previous.end = end;
    } else bars.push({key, label: "第 " + (bars.length + 1) + " 小节", begin: beat.target_s, end, beats: [beat]});
  }
  return bars;
}

export function describe(bar: Bar, sport?: Sport | null) {
  const average = (values: number[]) => values.length
    ? Math.round(values.reduce((a, b) => a + b, 0) / values.length).toString() : "—";
  const cadence = sport ? " · " + average(bar.beats.flatMap(beat =>
    (sport === "running" ? beat.step_spm : beat.jump_spm) ?? [])) + " " + sports[sport].unit : "";
  const tone = bar.beats.some(beat => beat.gyro_dps != null) ? " · 音色 "
    + average(bar.beats.map(beat => beat.brightness * 100)) + "% · 角速度 "
    + average(bar.beats.flatMap(beat => beat.gyro_dps ?? [])) + " °/s" : "";
  return bar.label + cadence + " · " + average(bar.beats.map(beat => beat.drum_bpm)) + " BPM" + tone;
}

export function nearestBar(bars: Bar[], at: number) {
  let best: Bar | undefined;
  let distance = Infinity;
  for (const bar of bars) {
    const delta = Math.max(bar.begin - at, at - bar.end, 0);
    if (delta < distance) {
      distance = delta;
      best = bar;
    }
  }
  return best;
}

export function drawChart(canvas: HTMLCanvasElement, bars: Bar[], duration: number,
                          markers: Marker[], selection: [number, number], cursor: number) {
  const rect = canvas.getBoundingClientRect();
  if (!rect.width) return;
  const pixelRatio = window.devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * pixelRatio);
  canvas.height = Math.round(rect.height * pixelRatio);
  const ctx = canvas.getContext("2d")!;
  ctx.scale(pixelRatio, pixelRatio);
  const {width, height} = rect;
  const style = getComputedStyle(canvas);
  const color = (name: string) => style.getPropertyValue(name);
  const x = (time: number) => time * width / duration;
  const maxSpeed = Math.max(160, ...bars.flatMap(bar => bar.beats.map(beat => Math.max(beat.drum_bpm, beat.step_spm ?? beat.jump_spm ?? 0))));
  const y = (level: number) => height - 15 - level * (height - 30);
  ctx.fillStyle = color("--tint");
  ctx.fillRect(x(selection[0]), 0, Math.max(0, x(selection[1]) - x(selection[0])), height);
  ctx.strokeStyle = color("--line");
  for (const line of [.25, .5, .75]) {
    ctx.beginPath();
    ctx.moveTo(0, y(line));
    ctx.lineTo(width, y(line));
    ctx.stroke();
  }
  for (const marker of markers) {
    ctx.fillStyle = marker.kind === "mark" ? color("--accent") : color("--line");
    ctx.fillRect(x(marker.at_s), 0, 2, height);
  }

  function draw(metric: (beat: Beat) => number | null, stroke: string, dashed = false) {
    ctx.strokeStyle = stroke;
    ctx.fillStyle = stroke;
    ctx.lineWidth = 2;
    ctx.setLineDash(dashed ? [4, 3] : []);
    ctx.beginPath();
    let previous: Beat | undefined;
    for (const bar of bars) {
      for (const beat of bar.beats) {
        const value = metric(beat);
        if (value === null) {
          previous = undefined;
          continue;
        }
        const xpos = x(beat.target_s), ypos = y(value);
        if (previous?.span !== beat.span || beat.target_s - previous.target_s > 90 / previous.drum_bpm) {
          ctx.moveTo(xpos, ypos);
          ctx.lineTo(xpos + 2, ypos);
        } else ctx.lineTo(xpos, ypos);
        previous = beat;
      }
    }
    ctx.stroke();
    ctx.setLineDash([]);
  }
  draw(beat => (beat.step_spm ?? beat.jump_spm) == null ? null : (beat.step_spm ?? beat.jump_spm)! / maxSpeed, color("--accent"));
  draw(beat => beat.drum_bpm / maxSpeed, color("--kick"), true);
  draw(beat => beat.gyro_dps == null ? null : beat.brightness, color("--hat"));
  ctx.fillStyle = color("--ink");
  ctx.fillRect(Math.min(width - 1, x(cursor)), 0, 1, height);
}
