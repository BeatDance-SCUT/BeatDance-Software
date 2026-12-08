import {renderWav, type Beat} from "./audio.js";
import {binary, download, element, ready, request, timeLabel} from "./local.js";
import {navigationBack, type MotionMetrics, type MotionRow} from "./motion-data.js";
import {sportName, sports} from "./sport.js";
import {drawOverlay, effectiveAxis, rhythmCue, trendMessage, trendOverlay, type LiveRhythm, type RhythmTrend} from "./personal-rhythm.js";

type MusicVersion = {id: string; title: string; revision: string; duration: number; offset: number};
type Pair = {time: number; offset_seconds: number | null};
type Assessment = Record<"effort" | "comfort" | "difficulty", number | null> & {pace_feel?: "slow" | "just_right" | "fast" | null};
interface Guide {
  version: string;
  beats: {time_s: number; bpm: number | null; status: string; take_segment?: number; section: number}[];
  markers: {time_s: number; reason: string; from_bpm?: number; to_bpm?: number; first_number?: number;
    last_number?: number; start_s?: number; bpm?: number; number?: number;
    evidence?: {start_s: number; end_s: number; coverage: number}[]}[];
  recoveries: {start_s: number; end_s: number | null; actions_to_return?: number | null;
    beats_to_return?: number | null; verified: boolean}[];
  matches: Pair[];
  spans?: {axis: "motion" | "player"; state: string; start_s: number; end_s: number}[];
  phases?: {at_s: number; stage: LiveRhythm["stage"]; trigger: string; bpm: number | null; today_offset: number | null}[];
  forecasts?: {at_s: number; observed: number; forecast_next: {in_s: number; rate: number}[]; trend_note: string}[];
}
interface Detail extends MotionRow {
  origin: string;
  capture: string | null;
  include_in_baseline?: boolean;
  metrics: MotionMetrics | null;
  works: MusicVersion[];
  previous: {id: string; day: string} | null;
  baseline: {trend: RhythmTrend | null};
  take?: {id: string; duration: number; status: string; assessment: Assessment | null; guide: Guide | null;
    gaps: number[]; unknown: number; song: boolean; playback: Beat[]; output_delay_ms?: number | null};
}
interface Excerpt {start: number; end: number; title: string; text: string}

const query = new URLSearchParams(location.search);
const back = navigationBack(query);
const seek = element<HTMLInputElement>("review-seek");
const canvas = element<HTMLCanvasElement>("review-plot");
const chart = element("review-chart");
const axisSelect = element<HTMLSelectElement>("review-axis");
const overlaySelect = element<HTMLSelectElement>("review-overlay");
const ctx = canvas.getContext("2d")!;
const audio = element<HTMLAudioElement>("review-audio");
const play = element<HTMLButtonElement>("review-play");
const form = element<HTMLFormElement>("review-form");
const message = element("review-message");
const format = (time: number) => time.toFixed(2) + " 秒";
let record: Detail;
let duration = .05;
let axis = effectiveAxis<MotionMetrics["intervals"][number]>([]);
const progressMode = () => axisSelect.value === "relative";
const fractionAt = (time: number) => progressMode() ? axis.progress(time) : time / duration;
let start = 0, end = 0;
let audioUrl: string | undefined;
let wav: Promise<Blob> | undefined;
let playbackEnd: number | undefined;
let playTimer: number | undefined;

const evidenceLabels: Record<string, string> = {entry: "音乐首次入拍", reentry: "音乐重新入拍",
  change_start: "音乐逐渐换速", change_settled: "音乐来到新速度", hold_variation: "音乐保持原拍",
  hold_missing: "音乐保持原拍", phase: "音乐微调拍点", signal_gap: "腕带信号中断", motion_stopped: "运动停止",
  device_restart: "腕带重启", mute: "静音开始", unmute: "恢复声音", pause: "主动暂停", resume: "继续播放",
  audio_suspended: "浏览器音频中断", controller_disconnected: "控制页断开", change_hold: "保持已达到的速度"};
const spanLabels: Record<string, string> = {motion_stopped: "运动静止", signal_gap: "腕带缺测",
  device_restart: "腕带缺测", player_interrupted: "播放器中断", muted: "静音", paused: "主动暂停"};

function markerLabel(marker: Guide["markers"][number]) {
  if (marker.bpm != null) return `${evidenceLabels[marker.reason]} · ${marker.bpm.toFixed(1)} BPM`;
  if (marker.from_bpm == null) return evidenceLabels[marker.reason];
  return `${marker.from_bpm.toFixed(1)} → ${marker.to_bpm!.toFixed(1)} BPM · 第 ${marker.first_number}–${marker.last_number} 拍`;
}

function markerEvidence(marker: Guide["markers"][number]) {
  return (marker.evidence ?? []).map(row =>
    `${format(row.start_s)}–${format(row.end_s)} · 动作覆盖 ${Math.round(row.coverage * 100)}%`).join(" / ");
}

function report(error: unknown, target = message) {
  target.textContent = error instanceof Error ? error.message : String(error);
}

function draw() {
  if (!record) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  ctx.scale(scale, scale);
  const theme = getComputedStyle(document.documentElement);
  const color = (name: string) => theme.getPropertyValue("--" + name).trim();
  const x = (seconds: number) => fractionAt(seconds) * w;
  const guide = record.take?.guide;
  const intervals = record.metrics?.intervals ?? [];
  const wide = record.sport === "running";
  const reference = overlaySelect.value === "off" ? [] : trendOverlay(record.baseline.trend,
    overlaySelect.value === "cohort" ? "cohort" : "personal", progressMode());
  const rates = [...intervals.map(i => i.rate), ...(guide?.beats.flatMap(b => b.bpm ? [b.bpm] : []) ?? []),
    ...reference.flatMap(point => point.rate == null ? [] : [point.rate])];
  const low = Math.min(wide ? 120 : 90, ...rates), high = Math.max(wide ? 190 : 150, ...rates);
  const y = (rate: number) => 14 + (high - rate) / (high - low) * (h - 55);
  for (const [a, b, state] of record.metrics?.timeline ?? []) {
    if (state === "active") continue;
    ctx.fillStyle = color(state === "gap" ? "warm" : "rest");
    ctx.globalAlpha = .42;
    ctx.fillRect(x(a), 0, x(b) - x(a), h);
  }
  ctx.globalAlpha = 1;
  for (const span of guide?.spans ?? []) {
    if (!spanLabels[span.state]) continue;
    ctx.fillStyle = color(span.axis === "player" ? "hat" : span.state === "motion_stopped" ? "rest" : "warm");
    ctx.fillRect(x(span.start_s), span.axis === "player" ? h - 18 : h - 24,
      Math.max(2, x(span.end_s) - x(span.start_s)), 4);
  }
  ctx.lineWidth = 1;
  ctx.strokeStyle = color("line");
  ctx.fillStyle = color("muted");
  ctx.font = "11px system-ui";
  for (const rate of [low, (low + high) / 2, high]) {
    ctx.beginPath(); ctx.moveTo(0, y(rate)); ctx.lineTo(w, y(rate)); ctx.stroke();
    ctx.fillText(Math.round(rate).toString(), 5, y(rate) + 12);
  }
  function curve(points: {time: number; rate: number; span: string}[], ink: string) {
    ctx.strokeStyle = color(ink);
    ctx.fillStyle = color(ink);
    ctx.lineWidth = 2;
    ctx.beginPath();
    let previous: typeof points[number] | undefined;
    for (const point of points) {
      if (!previous || point.span !== previous.span || point.time - previous.time > 1.3) {
        ctx.fillRect(x(point.time) - 1, y(point.rate) - 1, 3, 3);
        ctx.moveTo(x(point.time), y(point.rate));
      } else ctx.lineTo(x(point.time), y(point.rate));
      previous = point;
    }
    ctx.stroke();
  }
  curve(intervals.map(i => ({time: i.end, rate: i.rate, span: String(i.run)})), "melody");
  curve(guide?.beats.flatMap(beat => beat.bpm ? [{time: beat.time_s, rate: beat.bpm,
    span: `${beat.take_segment}/${beat.section}`}] : []) ?? [], "kick");
  drawOverlay(ctx, reference, progressMode() ? position => position * w / 100 : x, y,
    color(overlaySelect.value === "cohort" ? "warm" : "tint-line"));
  if (progressMode()) {
    ctx.fillStyle = color("muted");
    ctx.fillText("0%", 5, h - 27);
    ctx.textAlign = "center"; ctx.fillText("50%", w / 2, h - 27);
    ctx.textAlign = "right"; ctx.fillText("100%", w - 5, h - 27);
    ctx.textAlign = "left";
  }
  for (const mark of guide?.markers ?? []) {
    if (!(mark.reason in evidenceLabels) || mark.reason === "hold_variation") continue;
    ctx.fillStyle = color("hat");
    const at = x(mark.time_s);
    ctx.beginPath(); ctx.moveTo(at - 3, 0); ctx.lineTo(at + 3, 0); ctx.lineTo(at, 6); ctx.fill();
  }
  for (const beat of record.take?.playback ?? []) {
    ctx.fillStyle = color("kick"); ctx.fillRect(x(beat.target_s), h - 12, 2, 8);
  }
  for (const gap of record.take?.gaps ?? []) {
    ctx.fillStyle = color("hat"); ctx.fillRect(x(gap), h - 12, 2, 5);
  }
}

function extent(time: number, length = 7) {
  const at = Math.max(0, Math.min(duration - .01, time));
  return [at, Math.min(duration, at + length)] as const;
}

function excerpt(at: number, title: string, text: string, length = 7): Excerpt {
  const [start, end] = extent(Math.max(0, at), length);
  return {start, end, title, text};
}

function evidence() {
  const guide = record.take?.guide;
  const rejoined = guide?.recoveries.find(episode => episode.beats_to_return != null && episode.end_s != null);
  if (rejoined) return excerpt(rejoined.start_s - 1.5, `复跳后第 ${rejoined.beats_to_return} 拍跟回`,
    "连续三次动作与相邻已排程主拍相差不超过 60 毫秒。", rejoined.end_s! - rejoined.start_s + 3);
  const shift = guide?.markers.find(marker => marker.from_bpm != null);
  if (shift) return excerpt(shift.start_s ?? shift.time_s, markerLabel(shift), markerEvidence(shift));
  const verified = guide?.recoveries.find(episode => episode.verified && episode.actions_to_return != null && episode.end_s != null);
  if (verified) return excerpt(verified.start_s - 1.5, `偏离后第 ${verified.actions_to_return} 跳回到参考范围`,
    "连续三次动作落回偏离前的参考拍线，且都与浏览器已排程主拍配对。", verified.end_s! - verified.start_s + 3);
  for (const reason of ["hold_variation", "change_start", "reentry", "entry"]) {
    const marker = guide?.markers.find(item => item.reason === reason);
    if (marker) return excerpt(marker.time_s - 1.4, evidenceLabels[reason],
      reason === "hold_variation" ? "动作间隔发生波动，音频排程保持当前速度。" : "这里有一条引导器的拍点决策，可查看对应动作与主拍。");
  }
  const runs = (record.metrics?.timeline ?? []).filter(item => item[2] === "active");
  const longest = runs.reduce<typeof runs[number] | undefined>((best, item) =>
    !best || item[1] - item[0] > best[1] - best[0] ? item : best, undefined);
  if (longest) return excerpt(longest[0], record.sport === "running" ? "最长连续跑段" : "最长连续跳段",
    `${format(longest[0])}开始 · 持续 ${format(longest[1] - longest[0])}`, Math.min(9, longest[1] - longest[0]));
}

function address(id: string, low: number, high: number) {
  const params = new URLSearchParams({id, back, t: low.toFixed(3), end: high.toFixed(3)});
  return "/review?" + params;
}

function workLink(version: MusicVersion) {
  const low = Math.max(0, Math.min(start - version.offset, version.duration - .04));
  const high = Math.max(low + .04, Math.min(end - version.offset, version.duration));
  return "/works?" + new URLSearchParams({id: version.id, revision: version.revision,
    start: low.toFixed(3), end: high.toFixed(3), back});
}

function cursor(time: number) {
  element("review-cursor").style.left = fractionAt(time) * 100 + "%";
  element("review-position").textContent = format(time) + " / " + format(duration);
}

function select(time: number, length = 7, save = true) {
  [start, end] = extent(time, length);
  seek.value = String(start);
  seek.setAttribute("aria-valuetext", format(start));
  cursor(start);
  const window = element("review-window");
  window.style.left = fractionAt(start) * 100 + "%";
  window.style.width = (fractionAt(end) - fractionAt(start)) * 100 + "%";
  const errors = (record.take?.guide?.matches ?? []).filter(pair => pair.time >= start && pair.time <= end && pair.offset_seconds != null);
  const average = errors.length ? Math.round(errors.reduce((sum, pair) => sum + pair.offset_seconds!, 0) / errors.length * 1000) : null;
  const guide = record.take?.guide;
  const states = new Set((guide?.spans ?? []).filter(span => span.start_s < end && span.end_s > start)
    .map(span => spanLabels[span.state]).filter(Boolean));
  const pulses = guide?.beats.filter(beat => beat.time_s >= start && beat.time_s < end && beat.status === "scheduled").length;
  const unknown = guide?.beats.filter(beat => beat.time_s >= start && beat.time_s < end && beat.status === "unknown").length;
  element("review-nearest").textContent = `选段 ${format(start)} – ${format(end)}` + (average == null ? ""
    : ` · ${errors.length} 个配对 · 平均动作偏差 ${average >= 0 ? "+" : ""}${average} ms`) +
    (guide?.spans ? [` · ${pulses} 个已排程主拍`, ...(unknown ? [` · ${unknown} 拍回执未知`] : []),
      ...[...states].map(state => " · " + state)].join("") : "");
  for (const anchor of element("review-versions").querySelectorAll<HTMLAnchorElement>("a")) {
    const version = record.works.find(item => item.revision === anchor.dataset.revision);
    if (version) anchor.href = workLink(version);
  }
  if (record.previous) element<HTMLAnchorElement>("review-compare").href = "/rhythms?" + new URLSearchParams({
    id: record.id, compare: record.previous.id, t: start.toFixed(3), end: end.toFixed(3)});
  if (save) history.replaceState(null, "", address(record.id, start, end));
}

const scrollBehavior = (): ScrollBehavior => document.documentElement.dataset.motion === "reduce" ||
  matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth";

function navigateExcerpt(item: Excerpt) {
  audio.pause();
  select(item.start, item.end - item.start);
  element("score-title").focus({preventScroll: true});
  element("score-panel").scrollIntoView({behavior: scrollBehavior(), block: "start"});
}

async function initialize() {
  await ready;
  const id = query.get("id");
  if (!id || !/^[a-f\d-]{32,36}$/i.test(id)) throw new Error("请从运动记录或节律画像打开一次运动。");
  element<HTMLAnchorElement>("review-back").href = back;
  record = await request<Detail>("/api/records/" + encodeURIComponent(id));
  duration = Math.max(.05, record.take?.duration ?? 0, record.metrics?.duration ?? 0);
  const sport = record.sport ? sports[record.sport] : null;
  element("review-title").firstChild!.textContent = sportName(record.sport) + "复盘";
  const origin = {capture: "历史采集", import: "导入记录", synthetic: "合成示例"}[record.origin] ?? "";
  element("review-meta").textContent = [new Date(record.started).toLocaleString(), origin,
    record.take?.status === "recoverable" ? "待恢复草稿" : ""].filter(Boolean).join(" · ");
  const metrics = record.metrics;
  axis = effectiveAxis(metrics?.intervals ?? []);
  element("review-axis-label").hidden = !metrics?.intervals.length;
  if (!metrics?.intervals.length) axisSelect.value = "time";
  const trend = record.baseline.trend;
  overlaySelect.options[1].disabled = !trend?.history_count;
  overlaySelect.options[2].hidden = !trend?.cohort;
  element("review-overlay-label").hidden = !trend?.history_count && !trend?.cohort;
  if (overlaySelect.selectedOptions[0]?.disabled || overlaySelect.selectedOptions[0]?.hidden) overlaySelect.value = "off";
  const phases = [["start", "前段"], ["cruise", "中段"], ["finish", "后段"]];
  const differences = phases.flatMap(([key, name]) => {
    const delta = trend?.phases[key + "_delta"];
    if (delta == null || !sport) return [];
    if (Math.abs(delta) < .5) return [name + "接近平时"];
    return [name + (delta > 0 ? "快 " : "慢 ") + Math.abs(delta).toFixed(1) + " " + sport.unit];
  });
  element("review-trend-note").textContent = trend?.status === "ready" && differences.length
    ? "与相近时长的个人基线相比，" + differences.join("，") + "。" : trendMessage(trend);
  element("review-summary").dataset.sport = record.sport ?? "unknown";
  element("review-count-label").textContent = sport?.count ?? "动作数";
  element("review-count").textContent = metrics ? String(metrics.count) : "—";
  element("review-count-unit").textContent = sport?.countUnit ?? "";
  element("review-effective").textContent = metrics ? timeLabel(metrics.effective) : "—";
  element("review-duration").textContent = metrics ? "总时长 " + timeLabel(metrics.duration) : "";
  element("review-rate-label").textContent = sport ? "典型" + (record.sport === "running" ? "步频" : "跳频") : "典型频率";
  element("review-rate").textContent = metrics?.frequency == null ? "—" : String(Math.round(metrics.frequency));
  element("review-rate-unit").textContent = sport?.unit ?? "";
  syncBaselineControl();
  element("curve-caption").textContent = record.sport === "running" ? "步频" : "跳频";
  const guide = record.take?.guide;
  const triggers: Record<string, string> = {start: "等待连续动作", cadence_fit: "已拟合首拍", cadence_converged: "速度趋稳",
    settling_limit: "磨合满两个乐句", motion_stopped: "动作暂停", signal_gap: "腕带断流", device_restart: "腕带重启",
    motion_paused: "主动暂停", motion_returned: "动作恢复", motion_ended: "运动结束"};
  const guideLog = [
    ...(guide?.phases ?? []).map(row => ({at: row.at_s,
      text: [rhythmCue({stage: row.stage, prior_median: null, today_offset: null, trend_note: ""}),
        triggers[row.trigger], row.bpm == null ? "" : row.bpm.toFixed(1) + " BPM"].filter(Boolean).join(" · ")})),
    ...(guide?.forecasts ?? []).map(row => {
      const next = row.forecast_next[0];
      return {at: row.at_s, text: [
        "实测 " + row.observed.toFixed(1) + " " + (sport?.unit ?? ""),
        next ? "预计 " + next.in_s + " 秒后 " + next.rate.toFixed(1) + " " + (sport?.unit ?? "") : "",
        row.trend_note].filter(Boolean).join(" · ")};
    }),
  ].sort((a, b) => a.at - b.at);
  element("review-guide-log").hidden = !guideLog.length;
  element("review-guide-events").replaceChildren(...guideLog.map(row => {
    const item = document.createElement("li"), go = document.createElement("button");
    go.type = "button";
    go.textContent = format(row.at) + " · " + row.text;
    go.onclick = () => {audio.pause(); select(row.at);};
    item.append(go);
    return item;
  }));
  const blocked = !metrics?.intervals.length && !guide;
  const focus = evidence();
  element("spotlight-title").textContent = focus?.title ?? "运动记录已保存";
  element("spotlight-detail").textContent = focus?.text ?? (record.sport ? "这次的连续动作较少，可以查看已记录的运动信息。" : "确认运动项目后，可查看动作间隔与分段曲线。");
  const jump = element<HTMLButtonElement>("review-focus");
  jump.hidden = !focus;
  jump.onclick = () => {if (focus) navigateExcerpt(focus);};
  const compare = element<HTMLAnchorElement>("review-compare");
  compare.hidden = !record.previous || blocked;
  const music = record.take;
  play.hidden = !music?.playback.length;
  element("review-wav").hidden = play.hidden;
  element("review-edit").hidden = !music?.playback.length || record.works.length !== 0;
  element("review-music-jump").hidden = !music?.playback.length && !record.works.length && !record.capture;
  element("guide-legend").hidden = !guide;
  element("gap-legend").hidden = !music?.gaps.length;
  element("score-panel").hidden = blocked;
  element("review-assessment").hidden = !music;
  element("review-raw").hidden = !record.capture;
  element("review-export").hidden = !music;
  element("review-classify").hidden = Boolean(record.sport) || !record.capture;
  const arrange = element<HTMLAnchorElement>("review-arrange");
  arrange.hidden = !record.capture || !record.sport || Boolean(music?.playback.length);
  if (record.capture) arrange.href = "/studio?" + new URLSearchParams({material: record.capture});
  element("music-evidence").textContent = music?.playback.length
    ? (music.gaps.length ? `${music.gaps.length} 个拍点缺少可回听的排程，曲线上标出了这些位置。` : "按现场浏览器的排程回执回听。")
      + (music.output_delay_ms ? `浏览器估计现场设备还有约 ${music.output_delay_ms} 毫秒的输出延迟。` : "")
    : record.works.length ? "可打开下方的相关音乐版本。" : "本次没有可回听的现场排程。";
  if (record.sport === "running" && metrics) element("review-pairing").textContent =
    `${metrics.runs.length} 个连续跑段 · ${metrics.arm_count} 次完整摆臂`
    + (metrics.arm_frequency == null ? "" : ` · 摆臂频率 ${Math.round(metrics.arm_frequency)} 次/分`);
  else if (record.sport === "jump-rope") element("review-pairing").textContent = guide ?
    `动作估计与${guide.spans ? "最近的计划主拍" : "±100 ms 内的主拍目标"}一对一配对 · ${guide.matches.filter(item => item.offset_seconds != null).length} 次配对` : "本次未记录引导数据。";
  const versions = record.works.map(version => {
    const link = document.createElement("a");
    link.className = "movement-link";
    link.dataset.revision = version.revision;
    link.textContent = version.title + " · " + version.revision.slice(0, 6) + " ↗";
    return link;
  });
  element("review-versions").replaceChildren(...versions);
  const markers: Excerpt[] = [];
  if (focus) markers.push(focus);
  for (const marker of guide?.markers ?? []) {
    if (!evidenceLabels[marker.reason] || markers.some(item => Math.abs(item.start - Math.max(0, marker.time_s - 1.4)) < 1.4)) continue;
    markers.push(excerpt(marker.start_s ?? marker.time_s - 1.4, markerLabel(marker), markerEvidence(marker)));
  }
  if (!markers.length || !guide) for (const part of (record.metrics?.timeline ?? []).filter(part => part[2] === "active").slice(0, 12)) {
    if (markers.some(marker => Math.abs(marker.start - part[0]) < .06)) continue;
    markers.push(excerpt(part[0], sportName(record.sport) + "片段", "", Math.min(9, part[1] - part[0])));
  }
  element("review-cues").replaceChildren(...markers.map(item => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = format(item.start) + " · " + item.title;
    if (item.text) button.title = item.text;
    button.onclick = () => {audio.pause(); select(item.start, item.end - item.start);};
    return button;
  }));
  for (const field of ["effort", "comfort", "difficulty"] as const)
    (form.elements.namedItem(field) as HTMLInputElement).value = music?.assessment?.[field]?.toString() ?? "";
  seek.max = String(duration);
  element("review-content").hidden = false;
  const low = query.has("t") ? Number(query.get("t")) : focus?.start ?? 0;
  const high = query.has("end") ? Number(query.get("end")) : focus?.end ?? low + 7;
  select(Number.isFinite(low) ? low : 0, Number.isFinite(high - low) && high > low ? high - low : 7, record.id !== id);
  draw();
}

chart.onclick = event => {
  audio.pause();
  const box = chart.getBoundingClientRect();
  const fraction = (event.clientX - box.left) / box.width;
  select(progressMode() ? axis.at(fraction) ?? 0 : fraction * duration);
};
axisSelect.onchange = () => {draw(); select(start, end - start, false); if (!audio.paused) cursor(audio.currentTime);};
overlaySelect.onchange = draw;
seek.oninput = () => {audio.pause(); select(seek.valueAsNumber);};
audio.ontimeupdate = () => {
  cursor(audio.currentTime);
  if (playbackEnd !== undefined && audio.currentTime >= playbackEnd) audio.pause();
};
audio.onplay = () => {play.textContent = "暂停回听"; play.setAttribute("aria-pressed", "true");};
audio.onpause = () => {
  clearTimeout(playTimer);
  playbackEnd = undefined;
  play.textContent = "回听选段";
  play.setAttribute("aria-pressed", "false");
};
function playbackWav() {
  const take = record.take!;
  wav ??= renderWav(take.playback, Math.max(.05, take.duration), take.song).catch(error => {
    wav = undefined;
    throw error;
  });
  return wav;
}

element<HTMLButtonElement>("review-wav").onclick = async () => {
  try {download(await playbackWav(), `BeatDance-${record.id}-live.wav`);}
  catch (error) {report(error, element("review-audio-status"));}
};

play.onclick = async () => {
  if (!record.take) return;
  if (!audio.paused) {audio.pause(); return;}
  const feedback = element("review-audio-status");
  try {
    if (!audioUrl) {
      play.disabled = true;
      audioUrl = URL.createObjectURL(await playbackWav());
      audio.src = audioUrl;
      audio.hidden = false;
    }
    clearTimeout(playTimer);
    audio.currentTime = start;
    playbackEnd = end;
    await audio.play();
    playTimer = window.setTimeout(() => {audio.pause(); cursor(end);}, Math.max(0, (end - audio.currentTime) * 1000));
    feedback.textContent = "回听选段 · " + format(start) + " – " + format(end);
  } catch (error) {report(error, feedback);}
  finally {play.disabled = false;}
};
element<HTMLAnchorElement>("review-music-jump").onclick = event => {
  if (play.hidden) return;
  event.preventDefault();
  element("review-music").scrollIntoView({behavior: scrollBehavior(), block: "start"});
  play.focus({preventScroll: true});
  play.click();
};
element<HTMLButtonElement>("review-edit").onclick = async () => {
  if (!record.take) return;
  try {
    const work = await request<{id: string}>("/api/works/from-take", {id: record.take.id});
    location.assign("/works?" + new URLSearchParams({id: work.id, start: String(start), end: String(end), back}));
  } catch (error) {report(error, element("review-audio-status"));}
};
element<HTMLButtonElement>("review-export").onclick = async () => {
  if (!record.take) return;
  try {
    const events = await request(`/api/takes/${record.take.id}`);
    download(new Blob([JSON.stringify({events, guide: record.take.guide}, null, 2)], {type: "application/json"}), `BeatDance-${record.id}-review.json`);
  } catch (error) {report(error);}
};
element<HTMLButtonElement>("review-raw").onclick = async () => {
  try {download(await binary(`/api/rhythms/${record.id}/raw`), `BeatDance-${record.id}-motion.csv`);}
  catch (error) {report(error);}
};
element<HTMLButtonElement>("review-delete").onclick = async () => {
  if (!confirm("从运动记录和节律画像删除这次运动？")) return;
  try {await request("/api/rhythms/delete", {id: record.id}); location.assign(back);}
  catch (error) {report(error);}
};
element<HTMLFormElement>("review-classify").onsubmit = async event => {
  event.preventDefault();
  try {
    await request("/api/rhythms/classify", {id: record.id, sport: element<HTMLSelectElement>("review-classify-sport").value});
    location.reload();
  } catch (error) {report(error);}
};
function syncBaselineControl() {
  const included = record.include_in_baseline !== false;
  element("baseline-inclusion-badge").textContent = included ? "当前状态：已纳入个人基线" : "当前状态：仅保存记录（未纳入基线）";
  element("toggle-baseline-inclusion").textContent = included ? "移出个人基线" : "纳入个人基线";
  const feelGroup = element("pace-feel-group");
  feelGroup.hidden = !record.take;
  const activeFeel = record.take?.assessment?.pace_feel;
  for (const button of feelGroup.querySelectorAll<HTMLButtonElement>("[data-pace-feel]")) {
    button.setAttribute("aria-pressed", String(button.dataset.paceFeel === activeFeel));
  }
}

element<HTMLButtonElement>("toggle-baseline-inclusion").onclick = async () => {
  const next = record.include_in_baseline === false;
  const status = element("baseline-control-status");
  try {
    await request("/api/rhythms/baseline-inclusion", {id: record.id, include_in_baseline: next});
    record.include_in_baseline = next;
    syncBaselineControl();
    status.textContent = next ? "已将本轮纳入个人基线。" : "已将本轮移出个人基线，原始数据仍保留。";
  } catch (error) {report(error, status);}
};

for (const button of document.querySelectorAll<HTMLButtonElement>("[data-pace-feel]")) {
  button.onclick = async () => {
    if (!record.take) return;
    const feel = button.dataset.paceFeel as "slow" | "just_right" | "fast";
    const status = element("baseline-control-status");
    try {
      await request("/api/takes/assessment", {id: record.take.id, pace_feel: feel});
      record.take.assessment = {...(record.take.assessment ?? {effort: null, comfort: null, difficulty: null}), pace_feel: feel};
      syncBaselineControl();
      status.textContent = "已记录本次节奏反馈。";
    } catch (error) {report(error, status);}
  };
}

form.onsubmit = async event => {
  event.preventDefault();
  if (!record.take) return;
  const values = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value === "" ? null : Number(value)]));
  const status = element("assessment-message");
  try {await request("/api/takes/assessment", {id: record.take.id, ...values}); status.textContent = "运动感受已保存。";}
  catch (error) {report(error, status);}
};
new ResizeObserver(draw).observe(canvas);
window.addEventListener("studio-theme", draw);
window.addEventListener("studio-session-ended", () => {if (audioUrl) URL.revokeObjectURL(audioUrl);});
void initialize().catch(report);
