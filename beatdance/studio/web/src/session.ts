import {sports, sportName, runningStyles, type Sport} from "./sport.js";
import {jumpPrint} from "./cover.js";
import {LiveAudio, renderWav, type Beat} from "./audio.js";
import {Instrument, type InstrumentStatus} from "./instrument.js";
import {guideLabel} from "./guidance.js";
import {download, element, openSession, preferences, ready, request, scopedKey, sessionChanged, timeLabel} from "./local.js";

interface Source {ip: string; gyro_dps: number}
interface Status extends InstrumentStatus {
  controller: boolean;
  controller_busy: boolean;
  listen: [string, number] | null;
  sources: Source[];
  owner: string | null;
  error: string | null;
  id: string | null;
  last_id: string | null;
  state: string;
  paused: boolean;
  muted?: boolean;
  guidance?: {reason: string; output_period_s?: number; initial?: object; evidence?: number} | null;
  packets: number;
  jitter_ms: number | null;
  started_mono: number | null;
  server_mono: number;
  recovery_seconds: number;
  sport: Sport | null;
  count: number;
  cadence: number | null;
  arm_count: number;
  swing_rate: number | null;
  trial?: {count: number; cadence: number | null} | null;
  saved?: string;
}
interface LiveEvent {
  performance_id: string;
  seq: number;
  kind: string;
  at_s: number;
  target_mono?: number;
  beat?: Beat;
}
interface Receipt {
  seq: number;
  kind: "scheduled" | "missed" | "cutoff";
  at_s: number;
  clock?: string;
  audio_s?: number;
  browser_target_s?: number;
  server_to_browser_offset_s?: number;
  cancelled?: boolean;
  reason?: string;
}
interface Take {
  snapshot: string | {profile: string; sport?: Sport; guidance_version?: string};
  id: string;
  started: string;
  status: string;
  duration: number;
  events: LiveEvent[];
  receipts: Receipt[];
}

const client = crypto.randomUUID();
const control = element<HTMLButtonElement>("take-control");
const listen = element<HTMLButtonElement>("listen");
const claim = element<HTMLButtonElement>("claim");
const audition = element<HTMLButtonElement>("audition");
const start = element<HTMLButtonElement>("start-take");
const pause = element<HTMLButtonElement>("pause-take");
const end = element<HTMLButtonElement>("end-take");
const mark = element<HTMLButtonElement>("mark-take");
const mute = element<HTMLButtonElement>("mute-take");
const resync = element<HTMLButtonElement>("resync-take");
const sources = element<HTMLSelectElement>("sources");
const message = element("live-message");
const preview = element<HTMLAudioElement>("take-preview");
const showJump = jumpPrint(element<HTMLCanvasElement>("jump-print"));
const runCanvas = element<HTMLCanvasElement>("run-print");
const showRun = jumpPrint(runCanvas, true);
const stage = runCanvas.closest<HTMLElement>(".live-stage")!;
const steps = [...document.querySelectorAll<HTMLElement>(".device-path li")];
const lights = [...element("beat-lights").children];
const states: Record<string, string> = {
  waiting: "等待", seeking: "寻拍", locked: "锁拍", lost: "休止", paused: "暂停", ended: "已结束",
};
let ws: WebSocket | undefined;
let audio: LiveAudio | undefined;
let status: Status | undefined;
let offset: number | undefined;
let cursor = 0;
let takeId = "";
let activeAudioId = "";
let desiredControl = false;
let leaving = false;
let flushing = false;
let startKey: string | undefined;
let shownLast: string | null = null;
let previewUrl: string | undefined;
let transportPending = false;
const pending = new Map<string, Receipt[]>();
const sportField = element<HTMLSelectElement>("live-sport");
const modeField = element<HTMLSelectElement>("rope-mode");
const styleField = element<HTMLSelectElement>("running-style");
const project = element<HTMLButtonElement>("project");
const stopProject = element<HTMLButtonElement>("stop-project");
const runTrial = element<HTMLButtonElement>("run-trial");
const primer = element("motion-primer");
const sportWear = element("sport-wear");
const cueButton = element<HTMLButtonElement>("motion-cue");
const selectedSport = () => sportField.value as Sport;
styleField.replaceChildren(...Object.entries(runningStyles).map(([key, title]) => new Option(title, key)));

function sportDisplay(sport = selectedSport()) {
  const running = sport === "running";
  if (primer.dataset.sport !== sport) {
    primer.dataset.sport = stage.dataset.sport = sport;
    element("primer-wear").textContent = running ? "戴在右腕" : "戴好腕带";
    element("primer-impact").textContent = running ? "确认落脚" : "确认跳跃";
  }
  element("live-unit").textContent = sports[sport].unit;
  element("tone-display").hidden = element("rope-instrument").hidden = running;
  element("running-style-label").hidden = !running;
  element("rope-mode-label").hidden = running;
  runTrial.hidden = !running;
  element("jump-print").hidden = running;
  runCanvas.hidden = !running;
  sportWear.textContent = running
    ? "右腕佩戴，传感器方向与采集说明一致。认领后可先试跑确认步点。"
    : modeField.value === "personal-guide" ? "戴好腕带，按舒服的速度自然跳。听到主拍后，试着让下一次落地贴近鼓点。"
      : "确认腕带佩戴方向。轻重挥校准适用于跳绳。";
  start.textContent = "开始" + sports[sport].name;
  if (!status?.id && !status?.trial) element("live-count").textContent = "";
}

cueButton.onclick = () => {
  for (const tile of primer.querySelectorAll<HTMLElement>(".primer-art")) {
    tile.getAnimations().forEach(animation => animation.cancel());
  }
  if (document.documentElement.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    primer.dataset.cue = "static";
    return;
  }
  primer.dataset.cue = "";
  requestAnimationFrame(() => requestAnimationFrame(() => {primer.dataset.cue = "play";}));
};
sportField.onchange = () => {
  localStorage.setItem(scopedKey("sport"), sportField.value);
  styleField.selectedIndex = 0;
  sportDisplay();
};
modeField.onchange = () => sportDisplay();

async function synchronize() {
  const samples: {delay: number; offset: number}[] = [];
  for (let i = 0; i < 5; i++) {
    const before = performance.now() / 1000;
    const response = await request<{server_mono: number}>("/api/clock");
    const after = performance.now() / 1000;
    samples.push({delay: after - before, offset: response.server_mono - (before + after) / 2});
  }
  samples.sort((a, b) => a.delay - b.delay);
  offset = samples[0].offset;
}

function send(action: string, more: object = {}) {
  return request<Status>("/api/live/" + action, {client, sport: selectedSport(), ...more});
}

function notify(error: unknown) {
  message.textContent = error instanceof Error ? error.message : String(error);
}

function record(id: string, receipt: Receipt) {
  const rows = pending.get(id) ?? [];
  rows.push(receipt);
  pending.set(id, rows);
}

async function flushReceipts() {
  if (flushing) return;
  flushing = true;
  try {
    for (const [id, rows] of [...pending]) {
      pending.delete(id);
      try {
        for (let i = 0; i < rows.length; i += 40) await send("receipts", {id, receipts: rows.slice(i, i + 40)});
      } catch {
        pending.set(id, [...rows, ...(pending.get(id) ?? [])]);
      }
    }
  } finally {
    flushing = false;
  }
}

function stopAudio(at: number) {
  showJump();
  showRun();
  for (const group of audio?.stop() ?? []) {
    if (activeAudioId) record(activeAudioId, {...group, at_s: Math.max(0, at), kind: "cutoff"});
  }
  lights.forEach(light => light.classList.remove("active"));
}

function acceptEvent(event: LiveEvent, backlog: boolean) {
  if (event.performance_id !== takeId) {
    takeId = event.performance_id;
    cursor = 0;
  }
  if (event.seq <= cursor) return;
  cursor = event.seq;
  if (event.kind === "cutoff" && activeAudioId === event.performance_id) stopAudio(event.at_s);
  if (!event.beat || event.kind !== "beat" || event.target_mono === undefined) return;
  const beat = event.beat;
  if (!backlog && event.performance_id === status?.id) {
    element("live-tempo").parentElement!.dataset.idle = "false";
    if (status.sport === "running") showRun(beat.beat, beat.step_spm ?? beat.drum_bpm);
    else showJump(beat.beat, beat.drum_bpm, beat.brightness);
    element<HTMLMeterElement>("live-tone").value = beat.brightness;
    lights.forEach((light, index) => light.classList.toggle("active", index + 1 === beat.beat));
  }
  if (backlog || !status?.controller || status.id !== event.performance_id) return;
  const browserTarget = offset === undefined ? undefined : event.target_mono - offset;
  const timing = browserTarget === undefined ? undefined : audio?.timing(browserTarget);
  activeAudioId = event.performance_id;
  const muted = preferences().mute || status.muted;
  const scheduled = !muted && !status.paused && !transportPending && timing && (audio?.play(event.seq, beat, timing.at) ?? false);
  record(event.performance_id, {seq: event.seq, kind: scheduled ? "scheduled" : "missed",
    reason: muted ? "muted" : status.paused || transportPending ? "interrupted" : undefined,
    at_s: beat.target_s, clock: timing?.clock, audio_s: timing?.at,
    browser_target_s: browserTarget, server_to_browser_offset_s: offset});
}

function update(next: Status) {
  if (status?.controller && (!next.controller || next.id !== status.id)) {
    stopAudio(next.server_mono - (status.started_mono ?? next.server_mono));
  }
  status = next;
  stage.dataset.state = next.state;
  document.body.dataset.recording = String(Boolean(next.id));
  sportField.disabled = styleField.disabled = modeField.disabled = Boolean(next.id || next.calibrating || next.trial);
  if (next.sport) sportField.value = next.sport;
  if (next.id && next.sport === "jump-rope") modeField.value = next.guidance ? "personal-guide" : "motion";
  sportDisplay();
  project.disabled = !next.controller || !next.id;
  if (project.disabled) stopProject.hidden = true;
  if (next.id && next.sport) {
    element("live-count").textContent = sports[next.sport].count + " " + next.count
      + (next.sport === "running" && next.arm_count ? " · 摆臂 " + next.arm_count + " 次"
        + (next.swing_rate == null ? "" : " · " + Math.round(next.swing_rate) + " 次/分") : "");
  }
  instrument.update(next);
  const wood = element<HTMLSelectElement>("preset-select").querySelector<HTMLOptionElement>('[value="half-time-v1"]');
  if (wood) wood.textContent = modeField.value === "personal-guide" ? "木鼓 · 逐跳主拍" : "半速木鼓";
  const online = Boolean(ws && ws.readyState === WebSocket.OPEN);
  element("live-connection").textContent = online ? "本机已连接" : "正在重连";
  element("live-state").textContent = states[next.state] ?? next.state;
  element("control-status").textContent = next.controller ? "本页可演奏和发声。"
    : next.controller_busy ? "设备使用中。" : "取得控制后可以试音、认领和录制。";
  control.disabled = !online || next.controller_busy;
  listen.disabled = !next.controller || !!next.id;
  claim.disabled = !next.controller || !!next.id || !next.sources.length;
  audition.disabled = !next.controller || !!next.id;
  start.disabled = !next.controller || !!next.id || !!next.calibrating || !next.sources.some(source => source.ip === next.owner);
  runTrial.disabled = start.disabled;
  runTrial.textContent = next.trial ? "结束试跑" : "开始试跑";
  if (next.trial) {
    element("live-count").textContent = "试跑 · " + next.trial.count + " 步"
      + (next.trial.cadence == null ? "" : " · " + Math.round(next.trial.cadence) + " 步/分");
  }
  pause.disabled = end.disabled = mark.disabled = !next.controller || !next.id;
  mute.disabled = pause.disabled;
  mute.textContent = next.muted ? "取消静音" : "静音";
  mute.setAttribute("aria-pressed", String(Boolean(next.muted)));
  resync.hidden = !next.guidance;
  resync.disabled = pause.disabled || next.paused;
  pause.textContent = next.paused ? "继续" : "暂停";
  const step = !next.controller ? 0 : !next.listen ? 1
    : !next.sources.some(source => source.ip === next.owner) ? 2 : 3;
  steps.forEach((node, i) => {
    node.classList.toggle("done", i < step);
    if (i === step) node.setAttribute("aria-current", "step");
    else node.removeAttribute("aria-current");
  });
  const current = sources.value;
  const ids = next.sources.map(source => source.ip);
  const optionIds = [...sources.options].map(option => option.value);
  if (ids.join() !== optionIds.join()) {
    sources.replaceChildren(...ids.map(ip => new Option(ip, ip)));
    if (ids.includes(current)) sources.value = current;
    else if (next.owner && ids.includes(next.owner)) sources.value = next.owner;
  }
  const selected = next.sources.find(source => source.ip === sources.value);
  element("device-motion").textContent = selected
    ? (next.owner === selected.ip ? "已认领 · " : "") + Math.round(selected.gyro_dps) + " °/s"
    : next.listen ? "监听 " + next.listen.join(":") + " · 等待样本" : "尚未监听 UDP。";
  element("take-detail").textContent = next.id
    ? timeLabel(next.server_mono - (next.started_mono ?? next.server_mono)) + " · " + next.packets
      + " 个样本 · 接收抖动 " + next.jitter_ms + " ms"
    : next.owner ? "已认领 " + next.owner : "等待设备认领。";
  const guide = next.guidance;
  element("guide-meter").hidden = !guide;
  stage.dataset.guide = guide?.output_period_s ? "active" : guide ? "listening" : "";
  if (guide) {
    const label = guideLabel(guide.reason) + (next.muted || preferences().mute ? " · 静音" : "");
    if (element("guide-state").textContent !== label) element("guide-state").textContent = label;
    element("guide-output").textContent = guide.output_period_s ? Math.round(60 / guide.output_period_s).toString() : "—";
    const progress = element<HTMLProgressElement>("guide-progress");
    progress.hidden = Boolean(guide.initial) || next.paused;
    progress.value = guide.evidence ?? 0;
  }
  if (online && (guide ? next.cadence != null || guide.output_period_s : next.state === "locked")) {
    element("live-tempo").parentElement!.dataset.idle = "false";
    element("live-tempo").textContent = next.cadence == null ? "—" : Math.round(next.cadence).toString();
  } else if (next.trial?.cadence && next.trial.count > 0) {
    const tempo = element("live-tempo");
    tempo.parentElement!.dataset.idle = "false";
    tempo.textContent = Math.round(next.trial.cadence).toString();
    showRun(next.trial.count % 4 + 1, next.trial.cadence);
  } else {
    element("live-tempo").parentElement!.dataset.idle = "true";
    showJump();
    showRun();
    element<HTMLMeterElement>("live-tone").value = 0;
    element("live-tempo").textContent = "—";
    lights.forEach(light => light.classList.remove("active"));
  }
  if (next.last_id && next.last_id !== shownLast) {
    shownLast = next.last_id;
    void loadTakes().catch(notify);
  }
  if (next.error) notify(next.error);
}

async function connect() {
  await openSession();
  if (leaving) return;
  const url = new URL("/api/stream", location.href);
  url.protocol = "ws:";
  url.searchParams.set("client", client);
  url.searchParams.set("id", takeId);
  url.searchParams.set("since", String(cursor));
  const connection = new WebSocket(url);
  ws = connection;
  connection.onopen = () => {
    if (desiredControl) void recoverControl();
  };
  connection.onmessage = event => {
    const packet = JSON.parse(event.data) as {status: Status; events: LiveEvent[]; backlog: boolean};
    update(packet.status);
    for (const item of packet.events) acceptEvent(item, packet.backlog);
  };
  connection.onclose = event => {
    if (event.code === 1008) return sessionChanged();
    if (status) {
      stopAudio(status.server_mono - (status.started_mono ?? status.server_mono));
      update({...status, controller: false});
    }
    if (!leaving) setTimeout(() => void connect().catch(notify), 750);
  };
}

async function recoverControl() {
  try {
    await synchronize();
    update(await send("control"));
  } catch (error) {notify(error);}
}

async function useAudio() {
  audio ??= new LiveAudio();
  await audio.context.resume();
  refreshVolume();
  if (audio.context.state !== "running") throw new Error("无法启用声音，请检查浏览器和输出设备。");
}

function refreshVolume() {
  const settings = preferences();
  audio?.setVolume(settings.mute ? 0 : settings.volume);
}
window.addEventListener("storage", refreshVolume);

function handle(action: () => Promise<unknown>) {
  return () => {
    message.textContent = "";
    void action().catch(notify);
  };
}

async function changeTransport(action: string, extra = {}, stop = true) {
  if (!status?.id || transportPending) return;
  transportPending = true;
  try {
    const at = status.started_mono == null || offset == null ? status.server_mono - (status.started_mono ?? status.server_mono)
      : performance.now() / 1000 + offset - status.started_mono;
    if (stop) stopAudio(at);
    return await send(action, {id: status.id, ...extra});
  } finally {
    transportPending = false;
  }
}

control.onclick = handle(async () => {
  await useAudio();
  await synchronize();
  update(await send("control"));
  desiredControl = true;
});
element<HTMLFormElement>("listener-form").onsubmit = event => {
  event.preventDefault();
  handle(async () => update(await send("listen", {bind: element<HTMLInputElement>("bind").value.trim(),
    port: element<HTMLInputElement>("port").valueAsNumber})))();
};
claim.onclick = handle(async () => update(await send("claim", {ip: sources.value})));
audition.onclick = handle(async () => {
  await useAudio();
  audio?.audition(.6);
});
runTrial.onclick = handle(async () => update(await send(status?.trial ? "trial-stop" : "trial-start")));
start.onclick = handle(async () => {
  await useAudio();
  startKey ??= crypto.randomUUID();
  update(await send("start", {id: startKey, ...(selectedSport() === "running"
    ? {preset: styleField.value} : {...instrument.selection(), mode: modeField.value})}));
  startKey = undefined;
});
pause.onclick = handle(async () => {
  if (!status?.id) return;
  const paused = status.paused;
  if (paused) await useAudio();
  const result = await changeTransport(paused ? "resume" : "pause", {}, !paused);
  if (result) update(result);
});
mute.onclick = handle(async () => {
  if (!status?.id) return;
  const muted = !status.muted;
  const result = await changeTransport("mute", {muted}, muted);
  if (result) update(result);
});
resync.onclick = handle(async () => {
  const result = await changeTransport("resync");
  if (result) update(result);
});
mark.onclick = handle(async () => {
  if (!status?.id) return;
  await send("mark", {id: status.id, label: "喜欢的片段"});
  message.textContent = "已标记当前片段。";
});
end.onclick = handle(async () => {
  if (!status?.id) return;
  const guided = Boolean(status.guidance);
  const saved = await changeTransport("end");
  if (!saved) return;
  await flushReceipts();
  update(saved);
  message.textContent = "现场演奏已保存。";
  if (saved.saved && guided) {
    location.assign("/review?id=" + saved.saved);
    return;
  }
  await loadTakes();
});
project.onclick = handle(async () => {
  const tab = window.open("about:blank", "_blank");
  if (!tab) throw new Error("请允许本机工作区打开投屏窗口。");
  tab.opener = null;
  try {
    const result = await request<{key: string}>("/api/live/project", {client});
    tab.location.replace("/stage?key=" + encodeURIComponent(result.key));
    stopProject.hidden = false;
  } catch (error) {tab.close(); throw error;}
});
stopProject.onclick = handle(async () => {
  await send("stop-project");
  stopProject.hidden = true;
});
element<HTMLButtonElement>("stage-mode").onclick = handle(async () => {
  if (document.fullscreenElement) await document.exitFullscreen();
  else await document.querySelector(".live-stage")?.requestFullscreen();
});

async function loadTakes() {
  const takes = await request<Take[]>("/api/takes");
  const list = element("take-list");
  list.replaceChildren();
  for (const take of takes.filter(take => take.status !== "recording")) {
    const row = document.createElement("div");
    row.className = "take-row";
    const label = document.createElement("span");
    const instrument = typeof take.snapshot === "string" ? JSON.parse(take.snapshot) : take.snapshot;
    label.textContent = sportName(instrument.sport) + " · " + (instrument.profile ?? "访客") + " · " + new Date(take.started).toLocaleString() + " · " + timeLabel(take.duration)
      + (take.status === "recoverable" ? " · 可恢复草稿" : "");
    const play = document.createElement("button");
    play.textContent = "回听";
    play.onclick = handle(async () => {
      if (status?.id) throw new Error("请先结束当前演奏。");
      const detail = await request<Take>("/api/takes/" + take.id);
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = URL.createObjectURL(await renderWav(playedBeats(detail), Math.max(.05, detail.duration),
        instrument.sport === "running" || Boolean(instrument.guidance_version)));
      preview.src = previewUrl;
      preview.hidden = false;
      await preview.play();
    });
    const log = document.createElement("button");
    log.textContent = "事件与回执";
    log.onclick = handle(async () => {
      const detail = await request<Take>("/api/takes/" + take.id);
      download(new Blob([JSON.stringify(detail, null, 2)], {type: "application/json"}), "BeatDance-" + take.id + ".json");
    });
    const work = document.createElement("button");
    work.textContent = take.status === "recoverable" ? "恢复为作品" : "打开为作品";
    work.onclick = handle(async () => {
      const result = await request<{id: string}>("/api/works/from-take", {id: take.id});
      location.assign("/works?id=" + result.id);
    });
    const review = document.createElement("a");
    review.href = "/review?id=" + take.id;
    review.textContent = "节律复盘";
    row.append(label, play, review, log, work);
    list.append(row);
  }
  if (!list.childElementCount) list.textContent = "保存演奏后可在这里回听。";
}

function playedBeats(take: Take) {
  const scheduled = new Set(take.receipts.filter(row => row.kind === "scheduled").map(row => row.seq));
  const cutoffs = new Map(take.receipts.filter(row => row.kind === "cutoff").map(row => [row.seq, row]));
  return take.events.flatMap(event => {
    if (!event.beat || !scheduled.has(event.seq)) return [];
    const cutoff = cutoffs.get(event.seq);
    return cutoff?.cancelled ? [] : [{...event.beat, cutoff_s: cutoff?.at_s,
      music: event.beat.music && {...event.beat.music, cutoff_s: cutoff?.at_s}}];
  });
}

const instrument = new Instrument(async (action, values) => update(await send(action, values)),
  async (notes, brightness) => {
    await useAudio();
    audio?.audition(brightness, notes);
  }, notify);
await ready;
const initialSport = new URLSearchParams(location.search).get("sport") ?? localStorage.getItem(scopedKey("sport"));
sportField.value = initialSport === "running" ? "running" : "jump-rope";
sportDisplay();
window.addEventListener("studio-session-ended", () => {
  leaving = true;
  ws?.close();
  void audio?.context.close();
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  pending.clear();
});
void instrument.load().catch(notify);
void connect().catch(notify);
void loadTakes().catch(notify);
setInterval(() => void flushReceipts(), 350);
setInterval(() => { if (status?.controller) void synchronize().catch(notify); }, 12_000);
window.addEventListener("pagehide", () => {
  leaving = true;
  stopAudio((status?.server_mono ?? 0) - (status?.started_mono ?? 0));
  ws?.close();
});

window.addEventListener("pageshow", event => {
  if (event.persisted) {
    leaving = false;
    void connect().catch(notify);
  }
});
