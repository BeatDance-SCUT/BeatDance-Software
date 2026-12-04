import {sports, sportName, runningStyles, type Sport} from "./sport.js";
import {recordSleeve} from "./cover.js";
import {renderWav, type Beat, type Cue} from "./audio.js";
import {describe, drawChart, groupBars, nearestBar, type Bar} from "./analysis.js";
import {binary, download, element, ready, request, timeLabel} from "./local.js";
import {navigationBack} from "./motion-data.js";

interface Profile {profile_id?: string; profile?: string; wear?: string; profile_version?: number}
interface Summary {beats: number; bars: number; duration: number; effective_s: number; spm: number | null;
  bpm: number | null; tone: [number, number] | null}
interface Marker {at_s: number; kind: string; label: string}
interface Content {
  beats: Beat[]; cues?: Cue[]; duration: number; song: boolean; source: string; preset: string;
  profile?: Profile; markers?: Marker[]; unknown?: number; sport: Sport | null; capture?: string; raw_hash?: string;
  motion_offset?: number;
}
interface Entry {
  id: string; head: string; title: string; archived: number; favorite: number; updated: string; source: string;
  preset: string; profile?: Profile; unknown: number; sport: Sport | null; summary: Summary;
}
interface Export {id: string; format: string; size: number}
interface Work extends Omit<Entry, "summary"> {
  body: Content; record: string | null; revision: string; revisions: {id: string; created: string}[]; exports: Export[];
}
interface Reference {id: string; revision: string}

const input = (id: string) => element<HTMLInputElement>(id);
const select = (id: string) => element<HTMLSelectElement>(id);
const player = element<HTMLAudioElement>("work-audio");
const canvas = element<HTMLCanvasElement>("analysis-chart");
const message = element("work-status");
const returnTo = navigationBack(new URLSearchParams(location.search));
const names: Record<string, string> = {
  kick: "底鼓", hat: "踩镲", rim: "边击", clap: "拍手", snare: "军鼓", wood: "木鼓",
  melody: "旋律", harmony: "和声", bass: "贝斯",
};

let catalog: Entry[] = [];
let work: Work | undefined;
let bars: Bar[] = [];
let kitNames: Record<string, string> = {};
let requestIndex = 0;
let renderIndex = 0;
let audioUrl: string | undefined;
let chartTracksPlayer = false;
let playingRange: [number, number] | undefined;
let renderCache = new Map<string, Promise<Blob>>();
const jobs = new Map<string, string>();

function status(text: unknown) {message.textContent = text instanceof Error ? text.message : String(text);}
function action(id: string, handle: () => Promise<unknown>) {
  element<HTMLButtonElement>(id).onclick = () => {status(""); void handle().catch(status);};
}
function current() {
  if (!work) throw new Error("请先打开作品。");
  return work;
}
function query(work: Work) {
  return {id: work.id, revision: work.revision, parent: work.head};
}
function timeRange(): [number, number] {
  const start = input("range-start").valueAsNumber, end = input("range-end").valueAsNumber;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end - start < .039999
      || end > current().body.duration + 1e-6) throw new Error("请检查选段起止时间。");
  return [start, end];
}

function settings() {
  const [start, end] = timeRange();
  const gains = Object.fromEntries([...document.querySelectorAll<HTMLInputElement>("#gain-controls input")]
    .map(field => [field.dataset.track!, field.valueAsNumber]));
  return {start, end, gains, song: input("work-song").checked,
    tone: input("freeze-tone").checked ? input("mix-tone").valueAsNumber : null};
}

function positionChart() {
  if (!work) return;
  const [start, end] = [input("range-start").valueAsNumber, input("range-end").valueAsNumber];
  drawChart(canvas, bars, work.body.duration, work.body.markers ?? [],
    [Number.isFinite(start) ? start : 0, Number.isFinite(end) ? end : 0],
    chartTracksPlayer ? player.currentTime : 0);
  const linked = element<HTMLAnchorElement>("linked-record");
  if (work.record) {
    const offset = work.body.motion_offset ?? 0;
    linked.href = "/review?" + new URLSearchParams({id: work.record, back: returnTo,
      t: String(offset + (Number.isFinite(start) ? start : 0)),
      end: String(offset + (Number.isFinite(end) ? end : work.body.duration))});
  }
}

function chooseBar(bar: Bar) {
  input("range-start").value = String(bar.begin);
  input("range-end").value = String(bar.end);
  select("bar-select").value = bar.key;
  element("chart-detail").textContent = describe(bar, work?.body.sport);
  positionChart();
}

function describeStats(summary: Summary, sport: Sport | null) {
  const range = summary.tone ? summary.tone.map(level => Math.round(level * 100)).join("–") + "%" : "—";
  return summary.bars + " 小节 · " + summary.beats + " 拍 · 有效 " + summary.effective_s.toFixed(1) + " 秒 · "
    + (sport ? (summary.spm?.toFixed(0) ?? "—") + " " + sports[sport].unit + " · " : "")
    + (summary.bpm?.toFixed(0) ?? "—") + " BPM" + (summary.tone ? " · 明亮度 " + range : "");
}

function drawList() {
  const text = input("query").value.trim().toLocaleLowerCase();
  const showArchived = input("archived").checked;
  const list = element("work-list");
  list.replaceChildren();
  for (const entry of catalog) {
    if (!showArchived && entry.archived) continue;
    const filter = select("work-sport").value;
    if (filter !== "all" && filter !== (entry.sport ?? "unclassified")) continue;
    const search = [entry.title, entry.updated.slice(0, 10), entry.source, entry.profile?.profile,
      kitNames[entry.preset] ?? entry.preset].join(" ").toLocaleLowerCase();
    if (text && !search.includes(text)) continue;
    const button = document.createElement("button");
    button.type = "button";
    const cover = document.createElement("canvas");
    cover.setAttribute("aria-hidden", "true");
    recordSleeve(cover, entry.summary);
    const caption = document.createElement("span");
    const title = document.createElement("strong");
    title.textContent = (entry.favorite ? "★ " : "") + entry.title;
    const meta = document.createElement("small");
    meta.textContent = sportName(entry.sport) + " · " + entry.updated.slice(0, 10) + " · " + timeLabel(entry.summary.duration);
    caption.append(title, meta);
    button.append(cover, caption);
    button.setAttribute("aria-pressed", String(entry.id === work?.id));
    button.onclick = () => void loadWork(entry.id).catch(status);
    list.append(button);
  }
  if (!list.childElementCount) list.textContent = catalog.length ? "没有匹配的作品，可修改搜索或显示归档作品。" : "作品库为空。";
  element("library-welcome").hidden = Boolean(work || catalog.length);
}

async function loadCatalog() {
  catalog = await request<Entry[]>("/api/works");
  drawList();
}

function buildEditor(detail: Work) {
  element("editor").hidden = false;
  element("work-title").textContent = detail.title;
  const body = detail.body;
  const linked = element<HTMLAnchorElement>("linked-record");
  linked.hidden = !detail.record;
  const running = body.sport === "running";
  element("work-legend").textContent = (body.sport ? sports[body.sport].name + "频率（" + sports[body.sport].unit + "） · " : "")
    + "伴奏 BPM" + (!running && body.beats.some(beat => beat.gyro_dps != null) ? " · 挥腕音色" : "");
  select("new-kit").replaceChildren(...Object.entries(running ? runningStyles : kitNames)
    .map(([key, label]) => new Option(label, key)));
  element("freeze-label").hidden = element("mix-tone-label").hidden = running;
  const state = body.unknown ? " · " + body.unknown + " 拍无浏览器回执" : "";
  element("work-meta").textContent = [sportName(body.sport), body.source, body.profile?.profile, runningStyles[body.preset] ?? kitNames[body.preset] ?? body.preset]
    .filter(Boolean).join(" · ") + state;
  input("work-name").value = detail.title;
  select("revision").replaceChildren(...detail.revisions.map((rev, i) =>
    new Option("版本 " + (detail.revisions.length - i) + " · " + new Date(rev.created).toLocaleString(), rev.id)));
  select("revision").value = detail.revision;
  element("favorite-work").setAttribute("aria-pressed", String(!!detail.favorite));
  element("archive-work").textContent = detail.archived ? "取消归档" : "归档";
  bars = groupBars(body.beats, body.duration);
  select("bar-select").replaceChildren(new Option("全部", ""), ...bars.map(bar => new Option(bar.label, bar.key)));
  const notes = bars.reduce((count, bar) => count + bar.beats.length, 0);
  const coverSummary = {bars: bars.length, beats: notes, tone: null,
    bpm: notes ? bars.reduce((sum, bar) => sum + bar.beats.reduce((n, b) => n + b.drum_bpm, 0), 0) / notes : null};
  const currentEntry = catalog.find(entry => entry.id === detail.id);
  recordSleeve(element<HTMLCanvasElement>("record-cover"),
    currentEntry && detail.revision === detail.head ? currentEntry.summary : coverSummary, body.beats, body.duration);
  element("work-stats").textContent = detail.head === detail.revision && currentEntry
    ? describeStats(currentEntry.summary, body.sport) : bars.length + " 小节 · " + notes + " 拍 · " + body.duration.toFixed(2) + " 秒";
  element("chart-detail").textContent = "点图可选中小节，也可使用下方的小节菜单。";
  const rows = [...bars.map(bar => ({at: bar.begin, text: describe(bar, body.sport)})),
    ...(body.markers ?? []).filter(marker => marker.kind === "mark" || /gap|paused|disconnect|lost/.test(marker.label))
      .map(marker => ({at: marker.at_s, text: timeLabel(marker.at_s) + " · " + markerLabel(marker.label)}))];
  element("bar-table").replaceChildren(...rows.sort((a, b) => a.at - b.at).map(row => {
    const item = document.createElement("li"); item.textContent = row.text; return item;
  }));
  input("range-start").value = "0";
  input("range-end").value = String(body.duration);
  input("range-start").max = input("range-end").max = String(body.duration);
  input("work-song").checked = body.song;
  input("freeze-tone").checked = false;
  input("include-raw").checked = false;
  element("raw-label").hidden = element("rearrange-options").hidden = !body.capture && !body.raw_hash;
  const tracks = new Set<string>(body.beats.flatMap(beat => [
    ...beat.notes.map(note => note.track), ...(beat.music?.notes.map(note => note.track) ?? []),
  ]));
  element("gain-controls").replaceChildren(...Object.entries(names).flatMap(([key, name]) => {
    if (!tracks.has(key)) return [];
    const label = document.createElement("label");
    const field = document.createElement("input");
    const indicator = document.createElement("span");
    indicator.textContent = name + " · 100%";
    field.type = "range";
    field.min = "0"; field.max = "1.5"; field.step = ".05"; field.value = "1";
    field.dataset.track = key;
    field.oninput = () => {indicator.textContent = name + " · " + Math.round(field.valueAsNumber * 100) + "%";};
    label.append(indicator, field);
    return [label];
  }));
  const profile = body.profile;
  const comparisons = catalog.filter(entry => entry.id !== detail.id && profile?.profile_id
    && entry.sport === body.sport && entry.profile?.profile_id === profile.profile_id && entry.profile?.wear === profile.wear
    && entry.profile?.profile_version === profile.profile_version);
  select("compare-select").replaceChildren(new Option("选择对照", ""),
    ...detail.revisions.filter(rev => rev.id !== detail.revision).map(rev =>
      new Option("本作 · " + new Date(rev.created).toLocaleString(), detail.id + "/" + rev.id)),
    ...comparisons.map(entry => new Option(entry.title + " · " + entry.updated.slice(0, 10), entry.id + "/" + entry.head)));
  element("compare-summary").textContent = profile?.profile_id
    ? comparisons.length + " 次同档案、同佩戴设置演奏可对照。"
    : "此作品可与自己的其他版本对照。";
  element<HTMLButtonElement>("play-compare").disabled = true;
  element("past-exports").replaceChildren(...detail.exports.map(file => {
    const button = document.createElement("button");
    button.textContent = "下载 " + file.format.toUpperCase() + " · " + Math.max(1, Math.round(file.size / 1024)) + " KB";
    button.onclick = () => void downloadExport(detail, file).catch(status);
    return button;
  }));
  positionChart();
}

function markerLabel(reason: string) {
  if (reason.includes("gap")) return "断流";
  if (reason.includes("disconnect")) return "控制页中断";
  if (reason.includes("pause")) return "暂停";
  return reason;
}

async function loadWork(id: string, revision?: string) {
  const index = ++requestIndex;
  const previous = new URLSearchParams(location.search);
  const restore = !work && previous.get("id") === id;
  const sameRevision = work?.id === id && work.revision === revision;
  const range = restore && previous.has("start") ? [Number(previous.get("start")), Number(previous.get("end"))]
    : sameRevision ? [input("range-start").valueAsNumber, input("range-end").valueAsNumber] : undefined;
  const result = await request<Work>("/api/works/" + id + (revision ? "?revision=" + revision : ""));
  if (index !== requestIndex) return;
  renderIndex++;
  player.pause();
  player.removeAttribute("src");
  player.load();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = undefined;
  renderCache.clear();
  chartTracksPlayer = false;
  playingRange = undefined;
  work = result;
  buildEditor(result);
  if (range?.every(Number.isFinite) && range[1] > range[0]) {
    const first = Math.max(0, Math.min(range[0], result.body.duration - .04));
    input("range-start").value = String(first);
    input("range-end").value = String(Math.min(result.body.duration, Math.max(first + .04, range[1])));
    positionChart();
  }
  const params = new URLSearchParams({id, revision: result.revision, back: returnTo});
  if (range) {
    params.set("start", input("range-start").value);
    params.set("end", input("range-end").value);
  }
  history.replaceState(null, "", "/works?" + params);
  drawList();
}

function wave(detail: Work, mixed?: ReturnType<typeof settings>) {
  const body = detail.body;
  const key = detail.revision + JSON.stringify(mixed ?? null);
  const cached = renderCache.get(key);
  if (cached) return cached;
  const {beats, cues, duration, song} = body;
  const transform = (beat: Beat): Beat => {
    if (!mixed) return beat;
    const noteGain = <T extends {track: string; velocity: number}>(note: T) =>
      ({...note, velocity: Math.min(2, note.velocity * (mixed.gains[note.track] ?? 1))});
    return {...beat, brightness: mixed.tone ?? beat.brightness, notes: beat.notes.map(noteGain),
      music: beat.music ? {...beat.music, notes: beat.music.notes.map(noteGain)} : beat.music};
  };
  if (renderCache.size >= 3) renderCache.clear();
  const task = renderWav(beats.map(transform), duration, mixed?.song ?? song, cues);
  renderCache.set(key, task);
  void task.catch(() => renderCache.delete(key));
  return task;
}

async function play(detail: Work, mix?: ReturnType<typeof settings>) {
  const index = ++renderIndex;
  player.pause();
  status("正在渲染试听。");
  const wav = await wave(detail, mix);
  if (index !== renderIndex) return;
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = URL.createObjectURL(wav);
  player.src = audioUrl;
  player.currentTime = mix?.start ?? 0;
  playingRange = mix ? [mix.start, mix.end] : undefined;
  chartTracksPlayer = detail.revision === work?.revision;
  await player.play();
  status(mix ? "正在试听选段。" : "正在试听对照。");
}

function playbackPosition() {
  if (playingRange && player.currentTime >= playingRange[1] - .01) {
    if (input("loop").checked) player.currentTime = playingRange[0];
    else player.pause();
  }
  positionChart();
  if (!player.paused) requestAnimationFrame(playbackPosition);
}
player.addEventListener("play", () => requestAnimationFrame(playbackPosition));
player.addEventListener("seeked", positionChart);
player.addEventListener("ended", () => {
  if (playingRange && input("loop").checked) {
    player.currentTime = playingRange[0];
    void player.play().catch(status);
  }
});

function metadata(values: object) {
  const detail = current();
  return request("/api/works/metadata", {id: detail.id, ...values}).then(async () => {
    await loadCatalog();
    await loadWork(detail.id, detail.revision);
  });
}

async function downloadExport(detail: Work, file: Export) {
  download(await binary("/api/exports/" + file.id), detail.title.replace(/[<>:"/\\|?*]/g, "_") + "-" + (detail.body.sport ?? "unclassified") + "." + file.format);
}

async function exportWork(format: "wav" | "mid" | "json") {
  const detail = current();
  const raw = format === "json" && input("include-raw").checked;
  const key = [detail.revision, format, raw].join(":");
  const job = jobs.get(key) ?? crypto.randomUUID();
  jobs.set(key, job);
  status("正在导出当前版本。");
  const file = format === "wav"
    ? JSON.parse(await (await binary("/api/wav/" + detail.id + "/" + detail.revision + "/" + job, await wave(detail))).text()) as Export
    : await request<Export>("/api/works/export", {...query(detail), job, format, raw});
  await downloadExport(detail, file);
  jobs.delete(key);
  status("已导出 " + file.format.toUpperCase() + "。");
  if (work?.revision === detail.revision) {
    const refreshed = await request<Work>("/api/works/" + detail.id + "?revision=" + detail.revision);
    if (work?.revision === detail.revision) {
      const button = document.createElement("button");
      button.textContent = "再次下载 " + file.format.toUpperCase();
      button.onclick = () => void downloadExport(detail, file).catch(status);
      element("past-exports").prepend(button);
      work.exports = refreshed.exports;
    }
  }
}

async function compare() {
  const [id, revision] = select("compare-select").value.split("/");
  if (!id || !revision) throw new Error("请选择一条对照作品。");
  return request<Work>("/api/works/" + id + "?revision=" + revision);
}

action("rename-work", () => metadata({title: input("work-name").value}));
action("favorite-work", () => metadata({favorite: !current().favorite}));
action("archive-work", () => metadata({archived: !current().archived}));
action("duplicate-work", async () => {
  const detail = current();
  const result = await request<Reference>("/api/works/duplicate", {...query(detail), title: (detail.title + " 副本").slice(0, 100)});
  await loadCatalog(); await loadWork(result.id);
});
action("play-work", () => play(current(), settings()));
action("play-compare", async () => play(await compare()));
action("save-version", async () => {
  const result = await request<Reference>("/api/works/mix", {...query(current()), ...settings()});
  await loadCatalog(); await loadWork(result.id, result.revision);
  status("已保存新版本。");
});
action("rearrange", async () => {
  const result = await request<Reference>("/api/works/rearrange", {...query(current()), preset: select("new-kit").value});
  await loadCatalog(); await loadWork(result.id, result.revision);
  status("已从原始动作生成新版本。");
});
action("export-wav", () => exportWork("wav"));
action("export-midi", () => exportWork("mid"));
action("export-pack", () => exportWork("json"));
action("stats-csv", async () => {
  const [start, end] = timeRange();
  const body = current().body;
  const running = body.sport === "running";
  const header = "time_s,span,bar,beat," + (running ? "step_spm,drum_bpm" : "jump_spm,drum_bpm,gyro_dps,brightness");
  const rows = body.beats.filter(beat => beat.cancelled_s === null && start <= beat.target_s && beat.target_s < end)
    .map(beat => [beat.target_s, beat.span, beat.bar, beat.beat, running ? beat.step_spm : beat.jump_spm, beat.drum_bpm,
      ...(running ? [] : [beat.gyro_dps, beat.brightness])].join(","));
  download(new Blob([[header, ...rows].join("\r\n") + "\r\n"], {type: "text/csv"}), "BeatDance-" + (body.sport ?? "unclassified") + "-Beats.csv");
});

input("query").oninput = drawList;
input("archived").onchange = drawList;
select("work-sport").onchange = drawList;
input("range-start").oninput = input("range-end").oninput = positionChart;
select("revision").onchange = () => void loadWork(current().id, select("revision").value).catch(status);
select("bar-select").onchange = () => {
  const bar = bars.find(bar => bar.key === select("bar-select").value);
  if (bar) chooseBar(bar);
  else {
    input("range-start").value = "0";
    input("range-end").value = String(current().body.duration);
    positionChart();
  }
};
select("compare-select").onchange = async () => {
  const value = select("compare-select").value;
  element<HTMLButtonElement>("play-compare").disabled = !value;
  if (!value) return;
  try {
    const other = await compare();
    if (value !== select("compare-select").value) return;
    const summary = catalog.find(entry => entry.id === other.id)?.summary;
    const otherBars = groupBars(other.body.beats, other.body.duration);
    element("compare-summary").textContent = other.title + " · " + (other.id !== current().id && summary
      ? describeStats(summary, other.body.sport) : otherBars.length + " 小节 · " + other.body.duration.toFixed(2) + " 秒");
  } catch (error) {status(error);}
};
input("package-file").onchange = async () => {
  const file = input("package-file").files?.[0];
  if (!file) return;
  try {
    if (file.size > 20_000_000) throw new Error("作品包超过 20 MB。");
    const detail = JSON.parse(await (await binary("/api/works/import",
      new Blob([file], {type: "application/json"}))).text()) as Reference;
    await loadCatalog();
    await loadWork(detail.id);
    status("作品包已导入，可继续编辑。");
  } catch (error) {status(error);}
  finally {input("package-file").value = "";}
};
canvas.onclick = event => {
  const rect = canvas.getBoundingClientRect();
  const bar = nearestBar(bars, (event.clientX - rect.left) / rect.width * current().body.duration);
  if (bar) chooseBar(bar);
};
window.addEventListener("studio-theme", positionChart);
new ResizeObserver(positionChart).observe(canvas);

async function initialize() {
  await ready;
  const profiles = await request<{presets: Record<string, string>}>("/api/profiles");
  kitNames = profiles.presets;
  select("new-kit").replaceChildren(...Object.entries(kitNames).map(([key, label]) => new Option(label, key)));
  await loadCatalog();
  const params = new URLSearchParams(location.search);
  const id = params.get("id") ?? catalog.find(entry => !entry.archived)?.id;
  if (id) await loadWork(id, params.get("revision") ?? undefined);
}
window.addEventListener("studio-session-ended", () => {
  renderIndex++;
  work = undefined;
  catalog = [];
  renderCache.clear();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
});
void initialize().catch(status);
