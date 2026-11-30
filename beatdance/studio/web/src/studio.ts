import {drawCover} from "./cover.js";
import {renderWav, type Beat} from "./audio.js";

type Variant = "motion" | "fixed-tempo" | "fixed-tone";
type Lock = "waiting" | "seeking" | "locked" | "lost" | "ended";
interface Material {
  id: string;
  title: string;
  source: string;
  activity: string;
  synthetic: boolean;
  cues: Array<{at_s: number; label: string}>;
}
interface Composition {
  material: Material;
  duration_s: number;
  song?: {key: string};
  states: Array<{at_s: number; state: Lock; reason: string}>;
  variants: Record<Variant, Beat[]>;
  spans: Array<{rate_hz: number | null}>;
}
interface Materials {
  available: Material[];
  skipped: Array<{id: string; reason: string}>;
}

function element<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

const materialSelect = element<HTMLSelectElement>("material");
const variants = element<HTMLFieldSetElement>("variants");
const audio = element<HTMLAudioElement>("preview");
const song = element<HTMLInputElement>("song");
const play = element<HTMLButtonElement>("play");
const download = element<HTMLButtonElement>("download");
const log = element<HTMLButtonElement>("log");
const seek = element<HTMLInputElement>("seek");
const status = element("status");
const seekTime = element("time");
const cursor = element("cursor");
const canvas = element<HTMLCanvasElement>("score");
const cueButtons = element("cues");
const lamps = [...document.querySelectorAll<HTMLElement>(".beats i")];
const lockLabels: Record<Lock, string> = {
  waiting: "等待样本", seeking: "寻拍", locked: "已锁拍", lost: "休止", ended: "演奏结束",
};

let composition: Composition | null = null;
let variant: Variant = "motion";
let audible: Beat[] = [];
let position = 0;
let pendingSeek: number | null = null;
let audioUrl: string | null = null;
let materialRequest = 0;
let mixRequest = 0;
let animation = 0;
let resumeAfterMix = false;

const hero = document.querySelector<HTMLElement>(".hero")!;
const cover = element<HTMLCanvasElement>("sculpture");
const darkSystem = window.matchMedia("(prefers-color-scheme: dark)");
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let preference: string | null = null;
try { preference = localStorage.getItem("beatdance-theme"); } catch { /* Storage can be disabled. */ }
function applyTheme() {
  const dark = preference === "dark" || (preference !== "light" && darkSystem.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  element("theme").setAttribute("aria-pressed", String(dark));
  element("theme").setAttribute("aria-label", "暗色主题");
  element("theme-label").textContent = dark ? "暗色" : "亮色";
  drawScore();
}
element("theme").addEventListener("click", () => {
  preference = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("beatdance-theme", preference); } catch { /* Keep the selection for this visit. */ }
  applyTheme();
});
darkSystem.addEventListener("change", applyTheme);
let previousBeat: Beat | undefined;
let beatAnimation: Animation | undefined;

async function readJson<T>(url: string): Promise<T> {
  const response = await fetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "本机服务请求失败。");
  return data as T;
}

function clockTime(time: number): string {
  const seconds = Math.floor(time);
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function drawScore() {
  const bounds = canvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(bounds.width * scale);
  canvas.height = Math.round(bounds.height * scale);
  const context = canvas.getContext("2d");
  if (!context || !composition) return;
  const {duration_s: duration, states} = composition;
  const {width, height} = bounds;
  context.scale(scale, scale);
  const x = (time: number) => time / duration * width;
  const showMelody = song.checked && Boolean(composition.song);
  const bottom = height - 20;
  const lane = bottom / (showMelody ? 3 : 2);
  const palette = getComputedStyle(document.documentElement);
  const color = (name: string) => palette.getPropertyValue(name).trim();
  context.fillStyle = color("--line");
  for (let y = lane; y <= bottom + 0.01; y += lane) context.fillRect(0, y, width, 1);

  const step = [2, 5, 10, 15, 30, 60, 120].find(value => x(value) >= 58) ?? 120;
  context.font = "10px monospace";
  for (let time = 0; time < duration; time += step) {
    context.fillStyle = color("--line");
    context.fillRect(x(time), 0, 1, bottom);
    context.fillStyle = color("--muted");
    context.fillText(clockTime(time), x(time) + 4, height - 6);
  }
  states.forEach((event, index) => {
    if (event.state !== "lost") return;
    const end = states[index + 1]?.at_s ?? duration;
    context.fillStyle = color("--rest");
    context.fillRect(x(event.at_s), 0, x(end - event.at_s), bottom);
  });
  const markWidth = Math.max(1, Math.min(5, x(0.11)));
  for (const beat of audible) {
    const at = x(beat.target_s);
    const kickHeight = (lane - 7) * (beat.beat === 1 ? 0.9 : 0.57);
    context.fillStyle = color("--kick");
    context.fillRect(at, lane - kickHeight, markWidth, kickHeight);
    const tail = (lane - 6) * (0.23 + 0.77 * beat.brightness);
    context.fillStyle = color("--hat");
    context.fillRect(at, 2 * lane - tail, markWidth, tail);
    if (showMelody && beat.music) {
      context.fillStyle = color("--melody");
      for (const note of beat.music.notes) {
        if (note.track !== "melody") continue;
        const end = Math.min(note.end_s, beat.music.cutoff_s ?? duration);
        if (end - note.start_s < 0.012) continue;
        const y = bottom - 5 - ((note.midi - 71) / 10) * (lane - 10);
        context.fillRect(x(note.start_s), y, Math.max(1, x(end - note.start_s)), 3);
      }
    }
  }
}

function updateStage(time: number) {
  const duration = composition?.duration_s ?? 0;
  seek.value = String(time);
  seek.setAttribute("aria-valuetext", clockTime(time));
  seekTime.textContent = clockTime(time) + " / " + clockTime(duration);
  cursor.style.left = (duration ? time / duration * 100 : 0) + "%";
  const state = composition?.states.findLast(entry => entry.at_s <= time);
  const beat = state?.state === "locked"
    ? audible.findLast(entry => entry.target_s <= time && entry.target_s >= state.at_s)
    : undefined;
  if (beat !== previousBeat) {
    previousBeat = beat;
    beatAnimation?.cancel();
    if (beat && !audio.paused && !reduceMotion.matches) {
      beatAnimation = cover.parentElement!.animate(
        [{transform: "scale(" + (1.018 + beat.brightness * .035) + ")"}, {transform: "scale(1)"}],
        {duration: Math.min(420, 52000 / beat.drum_bpm), easing: "ease-out"}
      );
    }
  }
  const activeCue = composition?.material.cues.findLastIndex(cue => cue.at_s <= time);
  Array.from(cueButtons.children).forEach((button, index) => {
    const current = String(index === activeCue);
    if (button.getAttribute("aria-current") !== current) button.setAttribute("aria-current", current);
  });
  const key = composition?.song?.key === "C major" ? "C 大调" : composition?.song?.key;
  const songDetail = !key || !song.checked ? "仅底鼓与踩镲"
    : beat?.music ? key + " · 当前和弦 " + beat.music.chord : key + " · 电钢琴与贝斯";
  const songLabel = element("song-detail");
  if (songDetail !== songLabel.textContent) songLabel.textContent = songDetail;
  const stateElement = element("state");
  const interruption = state?.reason === "gap" ? "断流" : state?.reason === "restart" ? "重启" : "";
  stateElement.textContent = state ? [lockLabels[state.state], interruption].filter(Boolean).join(" · ") : "等待素材";
  stateElement.dataset.lock = state?.state || "";
  element("tempo").textContent = beat ? String(Math.round(beat.drum_bpm)) : "—";
  const tone = beat ? Math.round(beat.brightness * 100) : 0;
  element("brightness").textContent = beat ? String(tone) : "—";
  element<HTMLProgressElement>("tone-meter").value = tone;
  element("bar").textContent = beat ? "第 " + beat.bar + " 小节 / 第 " + beat.beat + " 拍" : "—";
  lamps.forEach((lamp, index) => lamp.classList.toggle("lit", index + 1 === beat?.beat));
}

function setPosition(time: number) {
  position = Math.max(0, Math.min(composition?.duration_s ?? 0, time));
  pendingSeek = position;
  if (audioUrl && audio.readyState >= HTMLMediaElement.HAVE_METADATA) {
    audio.currentTime = position;
    pendingSeek = null;
  }
  updateStage(position);
}

function updatePlayback() {
  const playing = !audio.paused && !audio.ended;
  if (hero.dataset.playing !== String(playing)) {
    hero.dataset.playing = String(playing);
    play.textContent = playing ? "暂停" : "播放";
  }
  if (audioUrl && pendingSeek === null) {
    position = audio.currentTime;
    updateStage(position);
  }
  cancelAnimationFrame(animation);
  if (playing) animation = requestAnimationFrame(updatePlayback);
}

function unloadAudio() {
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = null;
  play.disabled = download.disabled = seek.disabled = true;
}

async function playPreview() {
  const source = audioUrl;
  try {
    if (audio.ended) setPosition(0);
    await audio.play();
  } catch {
    if (source && source === audioUrl) status.textContent = "浏览器暂时无法播放，请重试播放或下载 WAV。";
  }
}

async function loadMix(keepPlaying = true) {
  if (!composition) return;
  const request = ++mixRequest;
  resumeAfterMix = keepPlaying && (resumeAfterMix || (!audio.paused && !audio.ended));
  const includeSong = song.checked && Boolean(composition.song);
  song.disabled = !composition.song;
  element("melody-key").hidden = !includeSong;
  const beats = composition.variants[variant];
  const duration = composition.duration_s;
  const offset = position;
  unloadAudio();
  audible = beats.filter(beat => beat.cancelled_s === null);
  drawScore();
  setPosition(offset);
  seek.disabled = false;
  const rates = composition.spans.flatMap(span => span.rate_hz === null ? [] : [span.rate_hz]);
  const min = Math.round(Math.min(...rates));
  const max = Math.round(Math.max(...rates));
  const frequency = rates.length ? (min === max ? min : min + "–" + max) + " Hz" : "采样率未知";
  element("summary").textContent = audible.length + " 拍 · " + composition.spans.length + " 段连续信号 · " + frequency;
  if (!audible.length) {
    resumeAfterMix = false;
    status.textContent = "这一版没有形成可播放的连续节拍。可以下载事件日志查看寻拍过程。";
    return;
  }
  status.textContent = includeSong ? "正在合成鼓点与旋律…" : "正在渲染底鼓与踩镲…";
  try {
    const wav = await renderWav(beats, duration, includeSong);
    if (request !== mixRequest) return;
    audioUrl = URL.createObjectURL(wav);
    audio.src = audioUrl;
    play.disabled = download.disabled = false;
    status.textContent = composition?.material.synthetic ? "当前为合成素材，可独立试听两种动作控制。" : "已就绪。";
    const resume = resumeAfterMix;
    resumeAfterMix = false;
    if (resume) await playPreview();
  } catch {
    if (request === mixRequest) {
      resumeAfterMix = false;
      status.textContent = "音频渲染失败，可切换试听版本重试。";
    }
  }
}

async function loadMaterial(id: string) {
  const request = ++materialRequest;
  ++mixRequest;
  unloadAudio();
  composition = null;
  audible = [];
  variants.disabled = log.disabled = song.disabled = true;
  element("melody-key").hidden = true;
  resumeAfterMix = false;
  cueButtons.hidden = true;
  element("summary").textContent = "";
  element("source").textContent = "素材";
  element("activity").textContent = "";
  element("material-title").textContent = "正在载入";
  status.textContent = "正在从原始样本生成节拍…";
  drawScore();
  setPosition(0);
  try {
    const result = await readJson<Composition>("/api/composition?id=" + encodeURIComponent(id));
    if (request !== materialRequest) return;
    composition = result;
    const material = composition.material;
    element("source").textContent = material.source;
    element("material-title").textContent = material.title;
    element("activity").textContent = material.activity;
    seek.max = String(composition.duration_s);
    cueButtons.replaceChildren(...material.cues.map(cue => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = clockTime(cue.at_s) + "  " + cue.label;
      button.addEventListener("click", () => setPosition(cue.at_s));
      return button;
    }));
    cueButtons.hidden = !material.cues.length;
    variants.disabled = log.disabled = false;
    await loadMix(false);
  } catch (error) {
    if (request !== materialRequest) return;
    element("material-title").textContent = "无法打开素材";
    status.textContent = error instanceof Error ? error.message : "无法打开素材，请重试。";
  }
}

function save(url: string, suffix: string) {
  if (!composition) return;
  const key = composition.material.id.replaceAll("/", "-");
  const link = document.createElement("a");
  link.href = url;
  link.download = "beatdance-" + key + suffix;
  document.body.append(link);
  link.click();
  link.remove();
}

async function initialize() {
  try {
    const data = await readJson<Materials>("/api/materials");
    materialSelect.replaceChildren(...data.available.map(item => {
      const stamp = item.id.match(/^(\d{4}-\d{2}-\d{2})\/(\d{2})(\d{2})(\d{2})_/);
      const name = stamp ? stamp[1] + " " + stamp.slice(2).join(":") : item.id.split("/")[0];
      const label = item.id === "demo" ? item.source + " · " + item.title : item.activity + " · " + name;
      const option = new Option(label, item.id);
      option.title = item.id === "demo" ? item.activity : item.id;
      return option;
    }));
    materialSelect.disabled = false;
    if (data.skipped.length) {
      element("skips").hidden = false;
      element("skip-heading").textContent = "查看跳过的 " + data.skipped.length + " 个记录";
      element("skip-list").replaceChildren(...data.skipped.map(item => {
        const row = document.createElement("li");
        row.textContent = item.id + "　" + item.reason;
        return row;
      }));
    }
    await loadMaterial(materialSelect.value);
  } catch (error) {
    element("material-title").textContent = "素材载入失败";
    status.textContent = error instanceof Error ? error.message : "无法读取素材。";
  }
}

materialSelect.addEventListener("change", () => void loadMaterial(materialSelect.value));
variants.addEventListener("change", (event) => {
  variant = (event.target as HTMLInputElement).value as Variant;
  void loadMix();
});
song.addEventListener("change", () => void loadMix());
play.addEventListener("click", () => {
  if (audio.paused) void playPreview();
  else audio.pause();
});
seek.addEventListener("input", () => setPosition(Number(seek.value)));
audio.addEventListener("loadedmetadata", () => {
  if (pendingSeek !== null) setPosition(pendingSeek);
});
for (const event of ["playing", "pause", "timeupdate", "ended"]) {
  audio.addEventListener(event, updatePlayback);
}
download.addEventListener("click", () => {
  if (audioUrl) save(audioUrl, "-" + variant + (song.checked && composition?.song ? "-song.wav" : ".wav"));
});
log.addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(composition, null, 2) + "\n"], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  save(url, "-events.json");
  window.setTimeout(() => URL.revokeObjectURL(url), 5000);
});
applyTheme();
drawCover(cover);
new ResizeObserver(drawScore).observe(canvas);
void initialize();
