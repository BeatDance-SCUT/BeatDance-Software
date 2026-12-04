import {sports, sportName, type Sport} from "./sport.js";
import {account, ready, request, sessionChanged} from "./local.js";
import {createLightField} from "./cover.js";
import {drumOnset, MIN_PITCH_DURATION, pitchTiming, renderWav, type Beat, type Cue} from "./audio.js";
import {compareTiming, readMarks, type Marks, type TimingReport} from "./timing.js";
import {guideLabel} from "./guidance.js";

type Variant = "motion" | "fixed-tempo" | "fixed-tone" | "personal-guide";
type Lock = "waiting" | "seeking" | "locked" | "lost" | "ended";
interface Material {
  id: string;
  title: string;
  source: string;
  activity: string;
  mode: Sport | null;
  synthetic: boolean;
  cues: Array<{at_s: number; label: string}>;
  default_algorithm?: string;
}
interface Composition {
  material: Material;
  algorithm: string;
  duration_s: number;
  song?: {key: string; progression: string[]} | null;
  states: Array<{at_s: number; state: Lock; reason: string}>;
  variants: Partial<Record<Variant, Beat[]>>;
  cues?: Partial<Record<Variant, Cue[]>>;
  sections?: Array<{at_s: number; section: string}>;
  raw_sha256?: string;
  spans: Array<{rate_hz: number | null}>;
  guidance?: {version: string; decisions: Array<{at_s: number; reason: string}>};
}
interface Materials {
  available: Material[];
  skipped: Array<{id: string; reason: string}>;
  algorithms: Array<{id: string; label: string}>;
  default_algorithm: string;
  running_algorithms: string[];
  default_running_algorithm: string;
}

function element<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

const materialSelect = element<HTMLSelectElement>("material");
const algorithmSelect = element<HTMLSelectElement>("algorithm");
const variants = element<HTMLFieldSetElement>("variants");
const audio = element<HTMLAudioElement>("preview");
const song = element<HTMLInputElement>("song");
const play = element<HTMLButtonElement>("play");
const download = element<HTMLButtonElement>("download");
const log = element<HTMLButtonElement>("log");
const saveWork = element<HTMLButtonElement>("save-work");
const workOwner = element<HTMLSelectElement>("work-owner");
const seek = element<HTMLInputElement>("seek");
const status = element("status");
const seekTime = element("time");
const cursor = element("cursor");
const canvas = element<HTMLCanvasElement>("score");
const cueButtons = element("cues");
const lamps = [...document.querySelectorAll<HTMLElement>(".beats i")];
const radios = [...variants.querySelectorAll<HTMLInputElement>("input")];
const timingPanel = element<HTMLDetailsElement>("timing");
const marksInput = element<HTMLInputElement>("timing-marks");
const lockLabels: Record<Lock, string> = {
  waiting: "等待样本", seeking: "寻拍", locked: "已锁拍", lost: "休止", ended: "演奏结束",
};

let composition: Composition | null = null;
let variant: Variant = "motion";
let audible: Beat[] = [];
let cues: Cue[] = [];
let position = 0;
let pendingSeek: number | null = null;
let audioUrl: string | null = null;
let compositionRequest = 0;
let mixRequest = 0;
let animation = 0;
let resumeAfterMix = false;
let catalog: Materials;
let timingRequest = 0;
let timing: {marks: Marks; report: TimingReport; baseline_algorithm: string} | null = null;
let displayedMarkers: {at_s: number; label: string}[] = [];

const hero = document.querySelector<HTMLElement>(".hero")!;
const lightField = createLightField(element<HTMLCanvasElement>("sculpture"));
window.addEventListener("studio-theme", () => {
  drawScore();
  if (timing) showTiming(timing.marks, timing.report);
});

const timeline = element("timeline");
const scanBand = timeline.querySelector<HTMLElement>(".scan-band")!;
const scrubTip = element("scrub-tip");
timeline.addEventListener("pointermove", event => {
  if (seek.disabled) return;
  const rect = timeline.getBoundingClientRect();
  const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  scrubTip.textContent = clockTime(fraction * Number(seek.max));
  scrubTip.style.left = Math.max(25, Math.min(rect.width - 25, fraction * rect.width)) + "px";
  scrubTip.hidden = false;
});
timeline.addEventListener("pointerleave", () => {scrubTip.hidden = true;});
timeline.addEventListener("pointerup", event => {if (event.pointerType === "touch") scrubTip.hidden = true;});

const readJson = request;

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
  const melodyMark = (midi: number, start: number, end: number) => {
    if (end - start < MIN_PITCH_DURATION) return;
    const pitch = Math.max(0, Math.min(1, (midi - 60) / 24));
    const y = bottom - 5 - pitch * (lane - 10);
    context.fillStyle = color("--melody");
    context.fillRect(x(start), y, Math.max(1, x(end - start)), 3);
  };
  for (const beat of audible) {
    for (const note of beat.notes) {
      const at = drumOnset(beat, note);
      if (at >= (beat.cutoff_s ?? duration)) continue;
      const isKick = note.track === "kick";
      const height = (lane - 7) * note.velocity * (note.track === "hat" ? 0.4 + beat.brightness : 1);
      const base = isKick ? lane : 2 * lane;
      context.fillStyle = color(isKick ? "--kick" : "--hat");
      context.fillRect(x(at), base - height, markWidth, height);
    }
    if (showMelody && beat.music) {
      for (const note of beat.music.notes) {
        if (note.track !== "melody") continue;
        const {end} = pitchTiming(note, beat.music.cutoff_s ?? duration, duration, beat.music.release_s?.melody);
        melodyMark(note.midi, note.start_s, end);
      }
    }
  }
  for (const cue of cues) {
    if (cue.drum) {
      context.fillStyle = color("--hat");
      context.fillRect(x(cue.at_s), 2 * lane - 9, markWidth, 9);
    }
    if (showMelody && cue.note) {
      const {end} = pitchTiming(cue.note, cue.cutoff_s ?? duration, duration, 0.10);
      melodyMark(cue.note.midi, cue.note.start_s, end);
    }
  }
  for (const entry of composition.sections ?? []) {
    context.fillStyle = color("--ink");
    context.fillRect(x(entry.at_s), 0, 1, bottom);
    context.fillText(entry.section === "push" ? "提劲" : "巡航", x(entry.at_s) + 3, 12);
  }
}

const pendulum = document.querySelector<HTMLElement>(".pendulum")!;
const cymbal = document.querySelector<HTMLElement>(".cymbal")!;
const gesture = document.querySelector<HTMLElement>(".gesture-sequence")!;
const choices = [...document.querySelectorAll<HTMLButtonElement>(".gesture-controls button")];
for (const choice of choices) {
  choice.onclick = () => {
    const strong = choice.dataset.force === "strong";
    for (const button of choices) button.setAttribute("aria-pressed", String(button === choice));
    gesture.dataset.force = choice.dataset.force;
    gesture.querySelector("figcaption")!.textContent = strong
      ? "重挥示意 · 同样的节奏，挥动更有力时踩镲更明亮。"
      : "轻挥示意 · 动作较轻时，踩镲音色偏暗。";
    if (matchMedia("(prefers-reduced-motion: reduce)").matches || document.documentElement.dataset.motion === "reduce") return;
    gesture.querySelectorAll<HTMLElement>(".gesture-cell > span:first-child").forEach((symbol, i) => {
      symbol.getAnimations().forEach(animation => animation.cancel());
      symbol.animate([{transform: "scale(.83)", opacity: .45}, {transform: "scale(1)", opacity: 1}],
        {duration: 320, delay: i * 100, easing: "cubic-bezier(.18,.8,.22,1)", fill: "backwards"});
    });
  };
}

function updateStage(time: number) {
  const duration = composition?.duration_s ?? 0;
  seek.value = String(time);
  seek.setAttribute("aria-valuetext", clockTime(time));
  seekTime.textContent = clockTime(time) + " / " + clockTime(duration);
  cursor.style.left = (duration ? time / duration * 100 : 0) + "%";
  scanBand.style.left = cursor.style.left;
  const state = composition?.states.findLast(entry => entry.at_s <= time);
  const continuous = composition?.guidance?.version === "rope-guide-v2";
  const guidedVariant = variant === "personal-guide" || continuous && variant === "fixed-tempo";
  const guide = guidedVariant ? composition?.guidance?.decisions : undefined;
  const boundaries = continuous ? ["entry"] : ["entry", "reentry", "motion_stopped", "gap", "restart", "end_of_recording"];
  const entry = guide?.findLast(item => item.at_s <= time && boundaries.includes(item.reason));
  const active = guide ? entry?.reason === "entry" || entry?.reason === "reentry" : state?.state === "locked";
  const beat = active ? audible.findLast(item => item.target_s <= time && item.target_s >= (entry?.at_s ?? state?.at_s ?? 0)) : undefined;
  const struck = beat && !audio.paused && time - beat.target_s < .16 && time < (beat.cutoff_s ?? duration);
  scanBand.classList.toggle("struck", Boolean(struck));
  lightField.setPlayhead(time, time === 0 && audio.paused);
  const activeCue = displayedMarkers.findLastIndex(cue => cue.at_s <= time);
  Array.from(cueButtons.children).forEach((button, index) => {
    const current = String(index === activeCue);
    if (button.getAttribute("aria-current") !== current) button.setAttribute("aria-current", current);
  });
  const key = composition?.song?.key === "C major" ? "C 大调" : composition?.song?.key;
  const phrase = beat?.music?.phrase_bar;
  const count = composition?.song?.progression.length;
  const section = beat?.section === "intro" ? "引子" : beat?.section === "resume" ? "续入" : "";
  const songDetail = !key || !song.checked ? "仅打击乐"
    : [key, count ? count + " 小节主题" : "", section,
      beat?.music ? beat.music.chord : "", phrase == null ? "" : "主题第 " + (phrase + 1) + " 小节"]
      .filter(Boolean).join(" · ");
  const songLabel = element("song-detail");
  if (songDetail !== songLabel.textContent) songLabel.textContent = songDetail;
  const stateElement = element("state");
  const interruption = state?.reason === "gap" ? "断流" : state?.reason === "restart" ? "重启" : "";
  const guideState = guide?.findLast(item => item.at_s <= time && item.reason !== "phrase"
    && (variant !== "fixed-tempo" || !item.reason.startsWith("change_")));
  stateElement.textContent = guide ? continuous && active && guideState?.reason === "motion_stopped"
    ? "音乐继续，准备好就跟下一拍" : guideLabel(guideState?.reason ?? "listening")
    : state ? [lockLabels[state.state], interruption].filter(Boolean).join(" · ") : "等待素材";
  stateElement.dataset.lock = guide ? active ? "locked" : "seeking" : state?.state || "";
  element("tempo").textContent = beat ? String(Math.round(beat.drum_bpm)) : "—";
  const tone = beat ? Math.round(beat.brightness * 100) : 0;
  element("brightness").textContent = beat ? String(tone) : "—";
  const angle = beat ? (beat.beat % 2 ? -26 : 26) : 0;
  pendulum.style.setProperty("--swing", angle + "deg");
  cymbal.style.setProperty("--spread", String(tone / 100));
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
  const beats = composition.variants[variant] ?? [];
  const scheduledCues = composition.cues?.[variant] ?? [];
  const duration = composition.duration_s;
  const offset = position;
  unloadAudio();
  audible = beats.filter(beat => beat.cancelled_s === null);
  cues = scheduledCues.filter(cue => cue.cancelled_s === null);
  lightField.setArrangement(audible, duration, includeSong, cues);
  drawScore();
  setPosition(offset);
  seek.disabled = false;
  const rates = composition.spans.flatMap(span => span.rate_hz === null ? [] : [span.rate_hz]);
  const min = Math.round(Math.min(...rates));
  const max = Math.round(Math.max(...rates));
  const frequency = rates.length ? (min === max ? min : min + "–" + max) + " Hz" : "采样率未知";
  element("summary").textContent = audible.length + " 拍 · " + composition.spans.length + " 段连续信号 · " + frequency;
  if (!audible.length && !cues.some(cue => cue.drum || (includeSong && cue.note))) {
    resumeAfterMix = false;
    status.textContent = "这一版没有形成可播放的连续节拍。可以下载事件日志查看寻拍过程。";
    return;
  }
  status.textContent = includeSong ? "正在合成鼓点与旋律…" : "正在合成打击乐…";
  try {
    const wav = await renderWav(beats, duration, includeSong, scheduledCues);
    if (request !== mixRequest) return;
    audioUrl = URL.createObjectURL(wav);
    audio.src = audioUrl;
    play.disabled = download.disabled = false;
    status.textContent = composition?.material.synthetic ? "合成素材已就绪。" : "已就绪。";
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

async function loadComposition(keepPosition = false) {
  const request = ++compositionRequest;
  const params = new URLSearchParams({id: materialSelect.value, algorithm: algorithmSelect.value});
  ++mixRequest;
  unloadAudio();
  position = keepPosition ? position : 0;
  pendingSeek = null;
  composition = null;
  audible = [];
  cues = [];
  timing = null;
  ++timingRequest;
  timingPanel.hidden = true;
  element("timing-report").replaceChildren();
  element("timing-status").textContent = "";
  marksInput.value = "";
  lightField.setArrangement(audible, 0, false);
  variants.disabled = log.disabled = saveWork.disabled = song.disabled = true;
  element("melody-key").hidden = true;
  resumeAfterMix = false;
  cueButtons.hidden = true;
  displayedMarkers = [];
  element("summary").textContent = "";
  element("source").textContent = "素材";
  element("activity").textContent = "";
  element("material-title").textContent = "正在载入";
  status.textContent = "正在生成编曲…";
  drawScore();
  updateStage(0);
  try {
    const result = await readJson<Composition>("/api/composition?" + params);
    if (request !== compositionRequest) return;
    composition = result;
    const material = composition.material;
    element("source").textContent = sportName(material.mode) + " · " + material.source;
    element("material-title").textContent = material.title;
    element("activity").textContent = material.activity;
    element("tempo-label").textContent = material.mode === "running" ? "逐步节拍" : "节拍速度";
    seek.max = String(composition.duration_s);
    const guideCues = (composition.guidance?.decisions ?? [])
      .filter(item => ["entry", "change_start", "change_settled", "motion_stopped", "reentry"].includes(item.reason))
      .map(item => ({at_s: item.at_s, label: guideLabel(item.reason)}));
    displayedMarkers = material.cues.length ? material.cues : guideCues;
    cueButtons.replaceChildren(...displayedMarkers.map(cue => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = clockTime(cue.at_s) + "  " + cue.label;
      button.addEventListener("click", () => setPosition(cue.at_s));
      return button;
    }));
    cueButtons.hidden = !displayedMarkers.length;
    if (composition.guidance?.version === "rope-guide-v2") variant = "personal-guide";
    else if (!composition.variants[variant]) variant = "motion";
    for (const radio of radios) {
      const offered = Boolean(composition.variants[radio.value as Variant]);
      radio.closest("label")!.hidden = !offered;
      radio.checked = radio.value === variant;
    }
    variants.hidden = Object.keys(composition.variants).length === 1;
    element("mix-title").textContent = variants.hidden ? "试听与导出" : "对照试听";
    variants.disabled = log.disabled = false;
    saveWork.disabled = !account;
    timingPanel.hidden = !composition.algorithm.startsWith("rope-clock-") && !composition.guidance;
    await loadMix(false);
  } catch (error) {
    if (request !== compositionRequest) return;
    element("material-title").textContent = "无法生成编曲";
    status.textContent = error instanceof Error ? error.message : "无法生成编曲，请重试。";
  }
}

function save(url: string, suffix: string) {
  if (!composition) return;
  const key = composition.material.id.replaceAll("/", "-");
  const link = document.createElement("a");
  link.href = url;
  link.download = "beatdance-" + composition.material.mode + "-" + key + "-" + composition.algorithm + suffix;
  document.body.append(link);
  link.click();
  link.remove();
}

function showTiming(marks: Marks, report: TimingReport) {
  const ms = (value: number | null) => value === null ? "—" : (value * 1000).toFixed(1);
  const palette = getComputedStyle(document.documentElement);
  const color = (name: string) => palette.getPropertyValue(name).trim();
  const colors = [color("--muted"), color("--kick")];
  const table = document.createElement("table");
  const headings = table.createTHead().insertRow();
  const labels = marks.aligned
    ? ["时段", "算法", "配对／漏拍／多拍", "偏差中位数（ms）", "抖动 MAD（ms）", "变速收敛"]
    : ["时段", "算法", "落地间隔中位数（ms）", "底鼓间隔中位数（ms）"];
  for (const label of labels) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    headings.append(cell);
  }
  const body = table.createTBody();
  const plots = [];
  for (const segment of report) {
    segment.versions.forEach((version, i) => {
      const base = [segment.label, i === 0 ? "原版" : "当前候选"];
      const analysis = version.match
        ? [version.match.pairs.length + "／" + version.match.missed.length + "／" + version.match.extra.length,
          ms(version.offset_s), ms(version.jitter_mad_s), segment.kind === "steady" ? "—"
            : version.settling ? version.settling.intervals + " 拍 · " + version.settling.elapsed_s.toFixed(2) + " 秒" : "未收敛"]
        : [ms(segment.median_landing_interval_s), ms(version.median_kick_interval_s)];
      const row = body.insertRow();
      for (const value of [...base, ...analysis]) row.insertCell().textContent = value;
    });
    const pairs = segment.versions.flatMap(version => version.match?.pairs ?? []);
    if (!pairs.length) continue;
    const figure = document.createElement("figure");
    const chart = document.createElement("canvas");
    chart.width = 760;
    chart.height = 145;
    chart.setAttribute("role", "img");
    chart.setAttribute("aria-label", segment.label + "的逐拍偏差分布");
    const ctx = chart.getContext("2d")!;
    const scale = Math.ceil(Math.max(0.01, ...pairs.map(pair => Math.abs(pair.offset_s))) * 100) / 100;
    const middle = 66;
    ctx.strokeStyle = color("--line");
    ctx.beginPath();
    ctx.moveTo(60, middle);
    ctx.lineTo(746, middle);
    ctx.stroke();
    ctx.fillStyle = color("--ink");
    ctx.font = "12px system-ui";
    ctx.fillText("+" + ms(scale) + " ms", 3, 20);
    ctx.fillText("0", 40, middle + 4);
    ctx.fillText("−" + ms(scale) + " ms", 3, 122);
    ctx.fillText(segment.start_s.toFixed(1) + " 秒", 60, 141);
    ctx.fillText(segment.end_s.toFixed(1) + " 秒", 697, 141);
    segment.versions.forEach((version, i) => {
      ctx.fillStyle = colors[i];
      for (const pair of version.match?.pairs ?? []) {
        const x = 60 + (pair.landing_s - segment.start_s) / (segment.end_s - segment.start_s) * 686;
        const y = middle - pair.offset_s / scale * 48;
        if (i === 0) ctx.fillRect(x - 3, y - 3, 6, 6);
        else {
          ctx.beginPath();
          ctx.arc(x, y, 2.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    });
    const caption = document.createElement("figcaption");
    caption.textContent = segment.label + " · 方点为原版，圆点为候选 · 正值表示鼓点晚于落地";
    figure.append(caption, chart);
    plots.push(figure);
  }
  element("timing-report").replaceChildren(table, ...plots);
}

marksInput.addEventListener("change", async () => {
  const file = marksInput.files?.[0];
  const candidate = composition;
  if (!file || !candidate) return;
  const request = ++timingRequest;
  const message = element("timing-status");
  timing = null;
  message.textContent = "正在对照原版底鼓…";
  element("timing-report").replaceChildren();
  try {
    const marks = readMarks(await file.text(), candidate.duration_s);
    const params = new URLSearchParams({id: candidate.material.id, algorithm: catalog.default_algorithm});
    const baseline = candidate.guidance ? candidate : await readJson<Composition>("/api/composition?" + params);
    if (request !== timingRequest) return;
    if (baseline.raw_sha256 !== candidate.raw_sha256) throw new Error("原始记录有变动，请重新载入素材。");
    const report = compareTiming(marks, baseline.variants.motion ?? [],
      candidate.variants[candidate.guidance ? "personal-guide" : "motion"] ?? []);
    timing = {marks, report, baseline_algorithm: baseline.algorithm};
    showTiming(marks, report);
    message.textContent = marks.aligned
      ? "使用「跟随动作」拍点。结果随事件日志导出。"
      : "同步不足，使用「跟随动作」比较相邻间隔。";
  } catch (error) {
    if (request === timingRequest) message.textContent = error instanceof Error ? error.message : "无法读取落地标注。";
  } finally {
    if (request === timingRequest) marksInput.value = "";
  }
});

async function initialize() {
  try {
    await ready;
    const data = await readJson<Materials>("/api/materials");
    catalog = data;
    materialSelect.replaceChildren(...data.available.map(item => {
      const stamp = item.id.match(/^(\d{4}-\d{2}-\d{2})\/(\d{2})(\d{2})(\d{2})_/);
      const name = stamp ? stamp[1] + " " + stamp.slice(2).join(":") : item.id.split("/")[0];
      const label = item.id.startsWith("demo") ? item.source + " · " + item.title
        : sportName(item.mode) + " · " + name;
      const option = new Option(label, item.id);
      option.title = item.id === "demo" ? item.activity : item.id;
      option.disabled = item.mode === null;
      return option;
    }));
    materialSelect.disabled = false;
    const requested = new URLSearchParams(location.search).get("material");
    if (requested) {
      if (!data.available.some(item => item.id === requested && item.mode)) {
        if (!account) {
          sessionChanged("/account?next=" + encodeURIComponent(location.pathname + location.search));
          return;
        }
        throw new Error("此账户无法打开该素材，或此素材的运动类型尚待确认。");
      }
      materialSelect.value = requested;
    }
    updateAlgorithmChoices();
    const requestedAlgorithm = new URLSearchParams(location.search).get("algorithm");
    if (requestedAlgorithm && [...algorithmSelect.options].some(option => option.value === requestedAlgorithm)) {
      algorithmSelect.value = requestedAlgorithm;
    }
    if (data.skipped.length) {
      element("skips").hidden = false;
      element("skip-heading").textContent = "查看跳过的 " + data.skipped.length + " 个记录";
      element("skip-list").replaceChildren(...data.skipped.map(item => {
        const row = document.createElement("li");
        row.textContent = item.id + "　" + item.reason;
        return row;
      }));
    }
    await loadComposition();
  } catch (error) {
    element("material-title").textContent = "素材载入失败";
    status.textContent = error instanceof Error ? error.message : "无法读取素材。";
  }
}

function updateAlgorithmChoices() {
  const material = catalog.available.find(item => item.id === materialSelect.value);
  const running = material?.mode === "running";
  const previous = algorithmSelect.value;
  algorithmSelect.replaceChildren(...catalog.algorithms
    .filter(item => catalog.running_algorithms.includes(item.id) === running)
    .map(item => new Option(item.label, item.id)));
  algorithmSelect.value = material?.default_algorithm ?? ([...algorithmSelect.options].some(option => option.value === previous)
    ? previous : running ? catalog.default_running_algorithm : catalog.default_algorithm);
  algorithmSelect.disabled = false;
}

materialSelect.addEventListener("change", () => {
  updateAlgorithmChoices();
  void loadComposition();
});
algorithmSelect.addEventListener("change", () => void loadComposition(true));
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
for (const event of ["playing", "pause", "seeked", "timeupdate", "ended"]) {
  audio.addEventListener(event, updatePlayback);
}
download.addEventListener("click", () => {
  if (audioUrl) save(audioUrl, "-" + variant + (song.checked && composition?.song ? "-song.wav" : ".wav"));
});
log.addEventListener("click", () => {
  const data = timing ? {...composition, timing_comparison: timing} : composition;
  const blob = new Blob([JSON.stringify(data, null, 2) + "\n"], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  save(url, "-events.json");
  window.setTimeout(() => URL.revokeObjectURL(url), 5000);
});
new ResizeObserver(drawScore).observe(canvas);
void initialize();

saveWork.addEventListener("click", async () => {
  if (!composition || !account) return;
  const button = saveWork;
  button.disabled = true;
  try {
    const result = await request<{id: string}>("/api/works/from-material", {
      material: composition.material.id, algorithm: composition.algorithm, variant, song: song.checked,
      profile: workOwner.value || undefined,
    });
    location.assign("/works?id=" + result.id);
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : "保存作品失败。";
    button.disabled = false;
  }
});

void ready.then(() => {
  saveWork.title = account ? "" : "登录后可保存作品";
}).catch(() => {});
window.addEventListener("studio-session-ended", () => {
  compositionRequest++;
  mixRequest++;
  composition = null;
  audible = [];
  if (audioUrl) URL.revokeObjectURL(audioUrl);
});

void request<{profiles: {id: string; name: string}[]}>("/api/profiles").then(data => {
  workOwner.append(...data.profiles.map(profile => new Option(profile.name, profile.id)));
}).catch(() => { /* Unknown ownership is available when the profile catalog is offline. */ });
