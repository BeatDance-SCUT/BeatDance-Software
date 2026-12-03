import {drumOnset, type Beat} from "./audio.js";

type Kind = "steady" | "speed-up" | "slow-down";
interface Segment {
  label: string;
  kind: Kind;
  start_s: number;
  end_s: number;
  landings_s: number[];
  unclear: [number, number][];
  change_s?: number;
  target_bpm?: number;
}
export interface Marks {
  aligned: boolean;
  sync?: string;
  uncertainty_ms?: number;
  video_fps?: number;
  segments: Segment[];
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function object(value: unknown): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error("标注必须是包含分段的 JSON 对象。");
  }
  return value as Record<string, unknown>;
}

export function readMarks(text: string, duration: number): Marks {
  const data = object(JSON.parse(text) as unknown);
  const {aligned, sync, uncertainty_ms, video_fps} = data;
  if (typeof aligned !== "boolean" || !Array.isArray(data.segments) || !data.segments.length) {
    throw new Error("标注需要 aligned（true 或 false）与至少一个 segments 分段。");
  }
  if ((sync !== undefined && typeof sync !== "string")
      || (uncertainty_ms !== undefined && (!isNumber(uncertainty_ms) || uncertainty_ms < 0))
      || (video_fps !== undefined && (!isNumber(video_fps) || video_fps <= 0))) {
    throw new Error("请检查同步方法、对齐误差及视频帧率字段。");
  }
  const segments = data.segments.map((value: unknown, i: number): Segment => {
    const {label, kind, start_s, end_s, landings_s, change_s, target_bpm, unclear = []} = object(value);
    const invalid = () => new Error("第 " + (i + 1) + " 段的时间范围、落地标注或变速参数无效。");
    if (typeof label !== "string" || !label.trim() || (kind !== "steady" && kind !== "speed-up" && kind !== "slow-down")
        || !isNumber(start_s) || !isNumber(end_s) || start_s < 0 || start_s >= end_s || end_s > duration
        || !Array.isArray(landings_s) || !Array.isArray(unclear)) throw invalid();
    const landings = landings_s.map((at: unknown, j: number) => {
      if (!isNumber(at) || at < start_s || at >= end_s || (j && at <= landings_s[j - 1])) throw invalid();
      return at;
    });
    const gaps = unclear.map((pair: unknown): [number, number] => {
      if (!Array.isArray(pair) || pair.length !== 2 || !isNumber(pair[0]) || !isNumber(pair[1])
          || pair[0] < start_s || pair[0] >= pair[1] || pair[1] > end_s) throw invalid();
      return [pair[0], pair[1]];
    });
    if (kind !== "steady" && (!isNumber(change_s) || change_s < start_s || change_s >= end_s
        || !isNumber(target_bpm) || target_bpm <= 0)) throw invalid();
    return {label, kind, start_s, end_s, landings_s: landings, unclear: gaps,
      change_s: isNumber(change_s) ? change_s : undefined, target_bpm: isNumber(target_bpm) ? target_bpm : undefined};
  });
  return {aligned, sync, uncertainty_ms, video_fps, segments};
}

function median(values: number[]) {
  const sorted = values.slice().sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return !sorted.length ? null : sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function intervals(times: number[], gaps: [number, number][]) {
  return times.slice(1).flatMap((time, i) =>
    gaps.some(([start, end]) => times[i] < end && time >= start) ? [] : [time - times[i]]);
}

function audibleKicks(beats: Beat[]) {
  return beats.flatMap(beat => beat.cancelled_s === null
    ? beat.notes.filter(note => note.track === "kick").map(note => drumOnset(beat, note))
      .filter(at => at < (beat.cutoff_s ?? Infinity))
    : []).sort((a, b) => a - b);
}

function matchLandings(landings: number[], kicks: number[], typical: number | null) {
  const pairs: Array<{landing_s: number; kick_s: number; offset_s: number}> = [];
  const missed: number[] = [];
  const extra: number[] = [];
  let at = 0;
  landings.forEach((landing, i) => {
    const previous = i > 0 ? landing - landings[i - 1] : Infinity;
    const following = i + 1 < landings.length ? landings[i + 1] - landing : Infinity;
    // Keeping the window under half of both adjacent intervals prevents overlap.
    const half = Math.min(previous, following, (typical ?? 0.5) * 1.25) * .45;
    while (at < kicks.length && kicks[at] < landing - half) extra.push(kicks[at++]);
    const first = at;
    let best = -1;
    while (at < kicks.length && kicks[at] <= landing + half) {
      if (best < 0 || Math.abs(kicks[at] - landing) < Math.abs(kicks[best] - landing)) best = at;
      at++;
    }
    if (best < 0) missed.push(landing);
    else pairs.push({landing_s: landing, kick_s: kicks[best], offset_s: kicks[best] - landing});
    for (let j = first; j < at; j++) if (j !== best) extra.push(kicks[j]);
  });
  extra.push(...kicks.slice(at));
  const last = landings.at(-1);
  const trailing_kicks_s = last === undefined ? [] : extra.filter(kick => kick > last);
  return {pairs, missed, extra, trailing_kicks_s};
}

function settles(kicks: number[], start: number, bpm: number) {
  const period = 60 / bpm;
  const after = kicks.filter(time => time >= start);
  let streak = 0;
  for (let i = 1; i < after.length; i++) {
    streak = Math.abs((after[i] - after[i - 1]) / period - 1) <= .10 + 1e-9 ? streak + 1 : 0;
    if (streak === 3) return {intervals: i, elapsed_s: after[i] - start, at_s: after[i]};
  }
  return null;
}

export function compareTiming(marks: Marks, baseline: Beat[], candidate: Beat[]) {
  const tracks = {baseline: audibleKicks(baseline), candidate: audibleKicks(candidate)};
  return marks.segments.map(segment => {
    const inRange = (time: number) => time >= segment.start_s && time < segment.end_s;
    const clear = (time: number) => !segment.unclear.some(([start, end]) => start <= time && time < end);
    const landings = segment.landings_s.filter(clear);
    const landingIntervals = intervals(landings, segment.unclear);
    const typical = median(landingIntervals);
    const versions = (["baseline", "candidate"] as const).map(version => {
      const kicks = tracks[version].filter(inRange).filter(time => !marks.aligned || clear(time));
      const kickIntervals = intervals(kicks, marks.aligned ? segment.unclear : []);
      const match = marks.aligned ? matchLandings(landings, kicks, typical) : null;
      const offset = match ? median(match.pairs.map(pair => pair.offset_s)) : null;
      const change = segment.change_s;
      const target = segment.target_bpm;
      // A visually unclear interval cannot move the change marker.
      const response = marks.aligned && change !== undefined && target !== undefined
        ? settles(tracks[version].filter(inRange), change, target) : null;
      return {version, offset_s: offset, jitter_mad_s: offset === null ? null
        : median(match!.pairs.map(pair => Math.abs(pair.offset_s - offset))),
        settling: response, match, kick_intervals_s: kickIntervals,
        median_kick_interval_s: median(kickIntervals)};
    });
    return {label: segment.label, kind: segment.kind, start_s: segment.start_s, end_s: segment.end_s,
      landing_intervals_s: landingIntervals, median_landing_interval_s: typical, versions};
  });
}

export type TimingReport = ReturnType<typeof compareTiming>;
