import {renderWav, type Beat} from "./audio.js";
import {guideLabel} from "./guidance.js";
import {download, element, ready, request} from "./local.js";

type Action = {time_s: number; motion_period_s: number | null; take_segment: number; section: number};
type MainBeat = {time_s: number; bpm: number | null; status: string; take_segment: number; section: number};
type Pair = {time: number; offset_seconds: number | null};
type Assessment = Record<"effort" | "comfort" | "difficulty", number | null>;
interface Review {
  version: string;
  actions: Action[];
  beats: MainBeat[];
  markers: {time_s: number; reason: string}[];
  matches: Pair[];
  recoveries: {start_s: number; end_s: number | null; actions_to_return: number | null}[];
  playback: Beat[];
}
interface TakeReview {id: string; started: string; duration: number; assessment: Assessment | null; review: Review | null}

const query = new URLSearchParams(location.search);
const id = query.get("id");
const seek = element<HTMLInputElement>("review-seek");
const chart = element("review-chart");
const canvas = element<HTMLCanvasElement>("review-plot");
const ctx = canvas.getContext("2d")!;
const audio = element<HTMLAudioElement>("review-audio");
const play = element<HTMLButtonElement>("review-play");
const form = element<HTMLFormElement>("review-form");
const message = element("review-message");
const format = (value: number) => value.toFixed(2) + " 秒";
const statusNames: Record<string, string> = {scheduled: "浏览器已排程", missed: "错过排程", muted: "静音",
  cancelled: "已取消", unknown: "回执未知", interrupted: "控制操作期间未奏"};
let take: TakeReview;
let review: Review;
let position = 0;
let audioUrl: string | undefined;

function draw() {
  if (!review) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const scale = devicePixelRatio || 1;
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  ctx.scale(scale, scale);
  const theme = getComputedStyle(document.documentElement);
  const color = (name: string) => theme.getPropertyValue("--" + name).trim();
  const x = (seconds: number) => seconds / take.duration * w;
  const rates = [...review.actions.flatMap(a => a.motion_period_s ? [60 / a.motion_period_s] : []),
    ...review.beats.flatMap(b => b.bpm ? [b.bpm] : [])];
  const low = Math.min(95, ...rates), high = Math.max(145, ...rates);
  const y = (bpm: number) => 12 + (high - bpm) / (high - low) * (h - 61);
  ctx.lineWidth = 1;
  ctx.strokeStyle = color("line");
  ctx.fillStyle = color("muted");
  ctx.font = "11px system-ui";
  for (const bpm of [low, (low + high) / 2, high]) {
    ctx.beginPath(); ctx.moveTo(0, y(bpm)); ctx.lineTo(w, y(bpm)); ctx.stroke();
    ctx.fillText(Math.round(bpm).toString(), 4, y(bpm) + 12);
  }
  for (const mark of review.markers.filter(m => !["hold_variation", "change_step"].includes(m.reason))) {
    const at = x(mark.time_s);
    ctx.fillStyle = color("hat");
    ctx.globalAlpha = .30;
    ctx.fillRect(at, 0, 1, h);
    ctx.globalAlpha = 1;
    ctx.beginPath(); ctx.moveTo(at - 3, 0); ctx.lineTo(at + 3, 0); ctx.lineTo(at, 7); ctx.fill();
  }
  function curve(points: {time: number; rate: number; span: string}[], ink: string) {
    ctx.beginPath();
    let previous = {time: -100, span: ""};
    for (const point of points) {
      if (point.span !== previous.span || point.time - previous.time > 1.15) ctx.moveTo(x(point.time), y(point.rate));
      else ctx.lineTo(x(point.time), y(point.rate));
      previous = point;
    }
    ctx.lineWidth = 2; ctx.strokeStyle = color(ink); ctx.stroke();
  }
  curve(review.actions.flatMap(a => a.motion_period_s ? [{time: a.time_s, rate: 60 / a.motion_period_s,
    span: `${a.take_segment}/${a.section}`}] : []), "melody");
  curve(review.beats.flatMap(b => b.bpm ? [{time: b.time_s, rate: b.bpm, span: `${b.take_segment}/${b.section}`}] : []), "kick");
  for (const beat of review.beats) {
    ctx.fillStyle = color(beat.status === "scheduled" ? "kick" : "muted");
    ctx.fillRect(x(beat.time_s), h - 16, 2, beat.status === "scheduled" ? 11 : 5);
  }
  for (const pair of review.matches) {
    if (pair.offset_seconds == null) continue;
    ctx.fillStyle = color(Math.abs(pair.offset_seconds) > .060 ? "hat" : "melody");
    ctx.fillRect(x(pair.time), h - 29 - pair.offset_seconds * 90, 2, 3);
  }
}

function locate(time: number, save = true) {
  if (!take) return;
  position = Math.min(take.duration, Math.max(0, Number.isFinite(time) ? time : 0));
  seek.value = String(position);
  element("review-cursor").style.left = (position / take.duration * 100) + "%";
  element("review-position").textContent = format(position) + " / " + format(take.duration);
  const beat = review.beats.reduce<MainBeat | undefined>((best, item) =>
    !best || Math.abs(item.time_s - position) < Math.abs(best.time_s - position) ? item : best, undefined);
  const pair = review.matches.reduce<Pair | undefined>((best, item) =>
    !best || Math.abs(item.time - position) < Math.abs(best.time - position) ? item : best, undefined);
  const drift = pair?.offset_seconds == null || Math.abs(pair.time - position) > .25 ? ""
    : " · 动作偏差 " + (pair.offset_seconds >= 0 ? "+" : "") + Math.round(pair.offset_seconds * 1000) + " ms";
  element("review-nearest").textContent = beat && Math.abs(beat.time_s - position) < .35
    ? "邻近主拍 " + format(beat.time_s) + " · " + (statusNames[beat.status] ?? beat.status) + drift : "";
  if (save) {
    query.set("t", position.toFixed(3));
    history.replaceState(null, "", "?" + query);
  }
}

function jump(time: number) {
  locate(time);
  if (audio.readyState) audio.currentTime = position;
}

async function initialize() {
  await ready;
  if (!id) throw new Error("请从现场记录或节律画像打开一次演奏。");
  take = await request<TakeReview>("/api/takes/" + encodeURIComponent(id) + "/review");
  element("review-meta").textContent = new Date(take.started).toLocaleString();
  if (!take.review) {
    message.textContent = "本次未记录引导数据。可在现场记录中回听原版。";
    return;
  }
  review = take.review;
  seek.max = String(take.duration);
  const markers = review.markers.filter(m => !["hold_variation", "change_step"].includes(m.reason));
  const locations = [...markers.map(m => ({time: m.time_s, label: guideLabel(m.reason)})),
    ...review.recoveries.map(m => ({time: m.start_s, label: m.actions_to_return == null
      ? "偏离后未观察到恢复" : "偏离后 " + m.actions_to_return + " 跳恢复"}))].sort((a, b) => a.time - b.time);
  element("review-cues").replaceChildren(...locations.map(item => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = format(item.time) + " · " + item.label;
    button.onclick = () => jump(item.time);
    return button;
  }));
  const paired = review.matches.filter(m => m.offset_seconds != null).length;
  const planned = review.beats.filter(b => b.status === "scheduled").length;
  element("review-pairing").textContent = `±100 ms 内配对 ${paired} 跳 · 未配对动作 ${review.actions.length - paired} · 未配对已排程主拍 ${planned - paired} · 浏览器回执用于复现排程`;
  for (const key of ["effort", "comfort", "difficulty"] as const) {
    const field = form.elements.namedItem(key) as HTMLInputElement;
    field.value = take.assessment?.[key]?.toString() ?? "";
  }
  element("review-content").hidden = false;
  if (!review.playback.length) {
    play.disabled = true;
    message.textContent = "这段演奏没有可用于复听的排程回执。";
  }
  locate(Number(query.get("t")), false);
  draw();
}

chart.addEventListener("click", event => {
  const bounds = chart.getBoundingClientRect();
  jump((event.clientX - bounds.left) / bounds.width * take.duration);
});
seek.oninput = () => jump(seek.valueAsNumber);
audio.ontimeupdate = () => locate(audio.currentTime, false);
audio.onpause = () => {if (audio.readyState) locate(audio.currentTime);};
play.onclick = async () => {
  try {
    if (!audioUrl) {
      play.disabled = true;
      audioUrl = URL.createObjectURL(await renderWav(review.playback, Math.max(.05, take.duration)));
      audio.src = audioUrl;
      audio.hidden = false;
    }
    audio.currentTime = position;
    await audio.play();
  } catch (error) {message.textContent = String(error);}
  finally {play.disabled = false;}
};
element<HTMLButtonElement>("review-export").onclick = async () => {
  try {
    const events = await request(`/api/takes/${id}`);
    download(new Blob([JSON.stringify({events, review}, null, 2)], {type: "application/json"}), `BeatDance-${id}-review.json`);
  } catch (error) {message.textContent = String(error);}
};
form.onsubmit = async event => {
  event.preventDefault();
  const values = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value === "" ? null : Number(value)]));
  try {
    await request("/api/takes/assessment", {id, ...values});
    element("assessment-message").textContent = "自评已保存。";
  } catch (error) {element("assessment-message").textContent = String(error);}
};
new ResizeObserver(draw).observe(canvas);
window.addEventListener("studio-theme", draw);
window.addEventListener("pagehide", () => {if (audioUrl) URL.revokeObjectURL(audioUrl);});
void initialize().catch(error => {message.textContent = error instanceof Error ? error.message : String(error);});
