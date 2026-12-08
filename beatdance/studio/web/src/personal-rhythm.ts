export interface RhythmTrend {
  status: "cold" | "warming" | "ready";
  history_count: number;
  target_eligible: boolean;
  broadened: boolean;
  grid: number[];
  band: {low: (number | null)[]; median: (number | null)[]; high: (number | null)[]};
  current_times: (number | null)[];
  current_runs: (number | null)[];
  phases: Record<string, number | null>;
  cohort?: {label: string; reference: (number | null)[]} | null;
}

export interface LiveRhythm {
  stage: "listening" | "settling" | "guiding" | "break_hold" | "ended" | null;
  prior_median: number | null;
  prior_source?: string;
  today_offset: number | null;
  trend_note: string;
}

export function rhythmCue(rhythm?: LiveRhythm | null) {
  const names = {listening: "起动跟拍", settling: "柔性磨合", guiding: "稳定引导",
    break_hold: "停顿保拍", ended: "已结束"};
  return [rhythm?.stage && names[rhythm.stage], rhythm?.trend_note].filter(Boolean).join(" · ");
}

export function trendMessage(data?: RhythmTrend | null) {
  if (!data) return "";
  if (!data.target_eligible) return "本次有效运动较短，积累足够动作后可与个人趋势比较。";
  if (data.status === "cold") return "再完成 2 次相近时长的运动，即可积累个人趋势基线。";
  if (data.status === "warming") return "个人趋势样本积累中（" + data.history_count + "/3）";
  return "个人趋势 · " + data.history_count + " 次相近时长记录 · 中间 50% 区间"
    + (data.broadened ? " · 含其他佩戴配置" : "");
}

type Interval = {start: number; end: number};
function firstEnding(count: number, predicate: (i: number) => boolean) {
  let low = 0, high = count;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (predicate(middle)) high = middle;
    else low = middle + 1;
  }
  return low;
}

export function effectiveAxis<T extends Interval>(intervals: T[]) {
  let elapsed = 0;
  const edges = intervals.map(i => {
    elapsed += i.end - i.start;
    return elapsed;
  });
  const total = elapsed;
  return {
    progress(time: number) {
      if (!total) return 0;
      const i = firstEnding(intervals.length, i => intervals[i].end >= time);
      if (i === intervals.length) return 1;
      const current = intervals[i];
      return ((edges[i - 1] ?? 0) + Math.max(0, time - current.start)) / total;
    },
    at(progress: number) {
      if (!total) return undefined;
      const at = Math.min(1, Math.max(0, progress)) * total;
      const i = firstEnding(edges.length, i => edges[i] >= at);
      return intervals[i].start + at - (edges[i - 1] ?? 0);
    },
  };
}

export interface OverlayPoint {
  x: number; rate: number | null; low: number | null; high: number | null; run: number | null;
}

export function trendOverlay(data: RhythmTrend | null | undefined, mode: "personal" | "cohort",
                            progress: boolean): OverlayPoint[] {
  if (!data || mode === "cohort" && !data.cohort) return [];
  const range = mode === "personal" ? data.band : null;
  return data.grid.map((position, i) => {
    const x = progress ? position * 100 : data.current_times[i];
    return {x: x ?? 0, rate: x == null ? null : range ? range.median[i] : data.cohort!.reference[i],
      low: x == null ? null : range?.low[i] ?? null, high: x == null ? null : range?.high[i] ?? null,
      run: progress ? 0 : data.current_runs[i]};
  });
}

export function drawOverlay(ctx: CanvasRenderingContext2D, points: OverlayPoint[],
                            x: (value: number) => number, y: (value: number) => number,
                            color: string, fill?: string) {
  ctx.save();
  if (fill) {
    ctx.fillStyle = fill;
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1], b = points[i];
      if (a.run !== b.run || a.low == null || a.high == null || b.low == null || b.high == null) continue;
      ctx.beginPath();
      ctx.moveTo(x(a.x), y(a.low)); ctx.lineTo(x(b.x), y(b.low));
      ctx.lineTo(x(b.x), y(b.high)); ctx.lineTo(x(a.x), y(a.high));
      ctx.closePath(); ctx.fill();
    }
  }
  ctx.strokeStyle = ctx.fillStyle = color;
  ctx.setLineDash([5, 4]);
  ctx.lineWidth = 2;
  let last: OverlayPoint | undefined;
  ctx.beginPath();
  for (const point of points) {
    if (point.rate == null) {last = undefined; continue;}
    const px = x(point.x), py = y(point.rate);
    if (!last || last.run !== point.run) {
      ctx.moveTo(px, py);
      ctx.fillRect(px - 1, py - 1, 2, 2);
    } else ctx.lineTo(px, py);
    last = point;
  }
  ctx.stroke();
  ctx.restore();
}
