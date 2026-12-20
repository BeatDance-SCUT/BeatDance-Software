import {sports, sportName, runningStyles, type Sport} from "./sport.js";
import {jumpPrint} from "./cover.js";
import {LiveAudio, renderWav, type Beat} from "./audio.js";
import {Instrument, type InstrumentStatus} from "./instrument.js";
import {motionState} from "./motion-state.js";
import {rhythmCue, type LiveRhythm} from "./personal-rhythm.js";
import {type MotionRow} from "./motion-data.js";
import {account, element, openSession, preferences, ready, request, scopedKey, sessionChanged, timeLabel} from "./local.js";

interface Source {ip: string; gyro_dps: number}
interface Pulse {seq: string; beat: number; bpm: number; brightness: number; cadence?: number | null}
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
  reason?: string;
  paused: boolean;
  muted?: boolean;
  guidance?: {reason: string; output_period_s?: number; initial?: object; evidence?: number; fit_intervals?: number; visual?: Pulse | null} | null;
  personal_rhythm?: LiveRhythm | null;
  pending_beat?: LiveEvent | null;
  player_ready?: boolean;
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
  output_delay_s?: number;
  cancelled?: boolean;
  reason?: string;
}
interface Readiness {paired: boolean; busy: boolean; resume: string | null; sport: Sport | null}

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
const home = element("home-view");
const live = element("live-view");
const preparation = element("preparation");
const active = element("active-motion");
const resume = element<HTMLButtonElement>("enable-resume");
const sample = element<HTMLAudioElement>("home-audio");
const sampleButton = element<HTMLButtonElement>("home-audition");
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
let flushing: Promise<void> | undefined;
let startKey: string | undefined;
let transportPending = false;
let stopPending = false;
let setupPending = false;
let needsAudio = false;
let checking = false;
let homeReady: Readiness | undefined;
let sampleUrl: string | undefined;
let searchSince: number | undefined;
let lastSearching = false;
let visualPulse: string | undefined;
let receiptTake = "";
const sounded = new Set<number>();
const declined = new Set<number>();
const pulses = new Map<string, number>();
let sampleKey = -1;
let sampleBeats: Beat[] = [];
let profileLoad: Promise<unknown> | undefined;
const pending = new Map<string, Receipt[]>();
const sportField = element<HTMLSelectElement>("live-sport");
const modeField = element<HTMLSelectElement>("rope-mode");
const intensityField = element<HTMLSelectElement>("guidance-intensity");
const intensityLabel = element("intensity-label");
const endIncludeBaseline = element<HTMLInputElement>("end-include-baseline");
const styleField = element<HTMLSelectElement>("running-style");
const project = element<HTMLButtonElement>("project");
const stopProject = element<HTMLButtonElement>("stop-project");
const runTrial = element<HTMLButtonElement>("run-trial");
const primer = element("motion-primer");
const sportWear = element("sport-wear");
const cueButton = element<HTMLButtonElement>("motion-cue");
const selectedSport = () => sportField.value as Sport;
const targetField = element<HTMLFieldSetElement>("rhythm-target");
const jumpTarget = element("jump-target");
const jumpPlan = element("jump-plan");
const jumpOpen = element<HTMLButtonElement>("jump-open");
const jumpPlanned = element<HTMLButtonElement>("jump-planned");
const jumpCount = element<HTMLInputElement>("jump-count");
const jumpDuration = element<HTMLInputElement>("jump-duration");
const jumpEstimate = element("jump-estimate");
const runningTarget = element("running-target");
const runningPlan = element("running-plan");
const runOpen = element<HTMLButtonElement>("run-open");
const runPlanned = element<HTMLButtonElement>("run-planned");
const runMinutes = element<HTMLInputElement>("run-minutes");
const runSeconds = element<HTMLInputElement>("run-seconds");
const runEstimate = element("run-estimate");
const defaultEstimates: Record<number, number> = {400: 144, 800: 288, 1000: 360};
let estimates = defaultEstimates;
let estimateSource = "default";
let estimateRequest = 0;
let plannedRun = false;
let distance: number | undefined;
let durationOverride = false;
let plannedJump = false;
let jumpCadence = 150;
let jumpCadenceSource = "default";
let jumpEstimateRequest = 0;
let jumpCountOverride = false;
styleField.replaceChildren(...Object.entries(runningStyles).map(([key, title]) => new Option(title, key)));

function setRunDuration(seconds: number) {
  runMinutes.value = String(Math.floor(seconds / 60));
  runSeconds.value = String(seconds % 60);
}

function updateRunPresets() {
  const seconds = runMinutes.valueAsNumber * 60 + runSeconds.valueAsNumber;
  for (const [duration, button] of timePresets) {
    button.setAttribute("aria-pressed", String(distance === undefined && seconds === duration));
  }
  for (const [meters, button] of distancePresets) {
    button.setAttribute("aria-pressed", String(distance === meters));
  }
  runEstimate.hidden = distance === undefined;
  if (distance !== undefined) {
    const source = estimateSource === "personal" ? "按近期个人配速" : "按默认配速";
    runEstimate.textContent = source + "估计 " + timeLabel(estimates[distance]) + "，可调整目标时长。";
  }
}

function presetButtons(id: string, presets: number[], label: (n: number) => string, choose: (n: number) => void) {
  const buttons = presets.map(n => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label(n);
    button.onclick = () => choose(n);
    return [n, button] as const;
  });
  element(id).replaceChildren(...buttons.map(([, button]) => button));
  return buttons;
}

function jumpCountEstimate(seconds: number) {
  return Math.max(30, Math.min(2000, Math.round(seconds * jumpCadence / 60)));
}

function updateJumpPresets() {
  const duration = jumpDuration.valueAsNumber;
  const timed = Number.isFinite(duration) && jumpDuration.checkValidity();
  const estimate = timed ? jumpCountEstimate(duration) : undefined;
  if (estimate !== undefined && !jumpCountOverride) jumpCount.value = String(estimate);
  for (const [count, button] of jumpCountPresets) {
    button.setAttribute("aria-pressed", String(!jumpDuration.value && jumpCount.valueAsNumber === count));
  }
  for (const [seconds, button] of jumpTimePresets) {
    button.setAttribute("aria-pressed", String(timed && duration === seconds));
    button.title = "估计 " + jumpCountEstimate(seconds) + " 跳";
  }
  jumpEstimate.hidden = estimate === undefined;
  jumpEstimate.textContent = estimate === undefined ? "" :
    (jumpCadenceSource === "personal" ? "按近期个人跳频" : "按默认跳频") + "估计 " + estimate + " 跳，可调整目标跳数。";
}

const jumpCountPresets = presetButtons("jump-count-presets", [100, 200, 300, 500], n => n + " 跳", n => {
  jumpDuration.value = "";
  jumpCount.value = String(n);
  jumpCountOverride = false;
  updateJumpPresets();
});
const jumpTimePresets = presetButtons("jump-time-presets", [60, 120, 180], n => n / 60 + " 分钟", n => {
  jumpDuration.value = String(n);
  jumpCountOverride = false;
  updateJumpPresets();
});

function setJumpMode(planned: boolean) {
  plannedJump = planned;
  jumpOpen.setAttribute("aria-pressed", String(!planned));
  jumpPlanned.setAttribute("aria-pressed", String(planned));
  jumpPlan.hidden = !planned;
  const revision = ++jumpEstimateRequest;
  if (planned) {
    updateJumpPresets();
    void request<{cadence_jpm: number; source: string}>("/api/live/jump-targets").then(result => {
      if (revision !== jumpEstimateRequest) return;
      jumpCadence = result.cadence_jpm;
      jumpCadenceSource = result.source;
      updateJumpPresets();
    }).catch(() => {});
  }
}

jumpOpen.onclick = () => setJumpMode(false);
jumpPlanned.onclick = () => setJumpMode(true);
jumpCount.oninput = () => {
  jumpCountOverride = true;
  updateJumpPresets();
};
jumpDuration.oninput = () => {
  jumpCountOverride = false;
  updateJumpPresets();
};

const timePresets = presetButtons("run-time-presets", [120, 180, 300, 600, 1200], n => n / 60 + " 分钟", n => {
  distance = undefined;
  durationOverride = true;
  setRunDuration(n);
  updateRunPresets();
});
const distancePresets = presetButtons("run-distance-presets", [400, 800, 1000], n => n + " 米", n => {
  distance = n;
  durationOverride = false;
  setRunDuration(estimates[n]);
  updateRunPresets();
});

function setRunMode(planned: boolean) {
  plannedRun = planned;
  runOpen.setAttribute("aria-pressed", String(!planned));
  runPlanned.setAttribute("aria-pressed", String(planned));
  runningPlan.hidden = !planned;
  const revision = ++estimateRequest;
  if (planned) {
    updateRunPresets();
    void request<{estimates: Record<number, number>; source: string}>("/api/live/running-targets").then(result => {
      if (revision !== estimateRequest) return;
      estimates = result.estimates;
      estimateSource = result.source;
      for (const [meters, button] of distancePresets) {
        button.title = "估计 " + timeLabel(estimates[meters]);
      }
      if (distance !== undefined && !durationOverride) setRunDuration(estimates[distance]);
      updateRunPresets();
    }).catch(() => {});
  }
}

runOpen.onclick = () => setRunMode(false);
runPlanned.onclick = () => setRunMode(true);
runMinutes.oninput = runSeconds.oninput = () => {
  durationOverride = true;
  updateRunPresets();
};

function targetPayload() {
  if (selectedSport() !== "running") {
    if (!plannedJump) return {rhythm_target: "free"};
    if (!jumpDuration.checkValidity()) throw new Error("换算时长须为 30 至 1800 秒之间的整数。");
    const timed = !!jumpDuration.value;
    const useCount = !timed || jumpCountOverride;
    if (useCount && !jumpCount.checkValidity()) throw new Error("目标跳数须为 30 至 2000 之间的整数。");
    return {rhythm_target: "planned", plan_jump_count: useCount ? jumpCount.valueAsNumber : undefined,
      plan_duration_s: timed ? jumpDuration.valueAsNumber : undefined};
  }
  if (!plannedRun) return {rhythm_target: "free"};
  const minutes = runMinutes.valueAsNumber;
  const seconds = runSeconds.valueAsNumber;
  const length = minutes * 60 + seconds;
  if (!runMinutes.checkValidity() || !runSeconds.checkValidity() || !Number.isInteger(length) || length < 60 || length > 3600) {
    throw new Error("跑步目标时长须在 1 至 60 分钟之间。");
  }
  return {rhythm_target: "planned", distance_m: distance,
    plan_duration_s: distance === undefined || durationOverride ? length : undefined};
}

function sportDisplay(sport = selectedSport()) {
  const running = sport === "running";
  if (targetField.dataset.sport !== sport) {
    targetField.dataset.sport = sport;
    jumpTarget.hidden = running;
    runningTarget.hidden = !running;
    jumpDuration.value = "";
    jumpCount.value = "200";
    jumpCountOverride = false;
    setJumpMode(false);
    distance = undefined;
    durationOverride = false;
    estimates = defaultEstimates;
    estimateSource = "default";
    setRunDuration(180);
    setRunMode(false);
  }
  if (primer.dataset.sport !== sport) {
    primer.dataset.sport = sport;
    element("primer-wear").textContent = running ? "戴在右腕" : "戴好腕带";
    element("primer-impact").textContent = running ? "确认落脚" : "确认跳跃";
  }
  stage.dataset.sport = sport;
  element("live-unit").textContent = sports[sport].unit;
  element("live-sport-name").textContent = sports[sport].name;
  element("live-count-unit").textContent = sports[sport].countUnit;
  element("tone-display").hidden = element("rope-instrument").hidden = running;
  element("running-style-label").hidden = !running;
  modeField.options[1].textContent = running ? "纯步点跟随" : "自由跟随";
  runTrial.hidden = !running || !status?.controller || !devicePaired(status);
  element("jump-print").hidden = running;
  runCanvas.hidden = !running;
  sportWear.textContent = running
    ? "把腕带戴在右腕，保持自然摆臂。" + (modeField.value === "motion" ? "音乐会跟随你的步点。" : "音乐会先跟上你的步频，再保持连续主拍。")
    : "戴好腕带，按舒服的速度自然起跳。听到主拍后，试着让下一次落地贴近鼓点。";
  start.textContent = needsAudio ? "启用声音并开始" : "开始" + sports[sport].name;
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

function flushReceipts(onExit = false) {
  if (flushing && !onExit) return flushing;
  if (!pending.size) return Promise.resolve();
  const batches = [...pending];
  pending.clear();
  const sent = (async () => {
    for (const [id, rows] of batches) {
      try {
        for (let i = 0; i < rows.length; i += 40) await request("/api/live/receipts",
          {client, id, receipts: rows.slice(i, i + 40)}, true);
      } catch {
        pending.set(id, [...rows, ...(pending.get(id) ?? [])]);
      }
    }
  })();
  if (onExit) return sent;
  flushing = sent.finally(() => {flushing = undefined;});
  return flushing;
}

function stopAudio(at: number, clearVisual = !status?.guidance) {
  if (clearVisual) {
    showJump();
    showRun();
    lights.forEach(light => light.classList.remove("active"));
    visualPulse = undefined;
  }
  for (const group of audio?.stop() ?? []) {
    if (activeAudioId && group.seq > 0) record(activeAudioId, {...group, at_s: Math.max(0, at), kind: "cutoff"});
    if (group.cancelled) for (const [pulse, seq] of pulses) {
      if (seq === group.seq) pulses.delete(pulse);
    }
  }
}

function takeTime() {
  if (status?.started_mono == null) return 0;
  return (offset == null ? status.server_mono : performance.now() / 1000 + offset) - status.started_mono;
}

function acceptEvent(event: LiveEvent, backlog: boolean) {
  if (event.performance_id !== takeId) {
    takeId = event.performance_id;
    cursor = 0;
  }
  if (event.seq <= cursor) return;
  cursor = event.seq;
  if (!backlog && event.kind === "cutoff" && activeAudioId === event.performance_id) stopAudio(event.at_s);
  if (!event.beat || event.kind !== "beat" || event.target_mono === undefined) return;
  const beat = event.beat;
  if (!backlog && event.performance_id === status?.id && !status.guidance) {
    if (status.sport === "running") showRun(beat.beat, beat.step_spm ?? beat.drum_bpm);
    else showJump(beat.beat, beat.drum_bpm, beat.brightness);
    element<HTMLMeterElement>("live-tone").value = beat.brightness;
    lights.forEach((light, index) => light.classList.toggle("active", index + 1 === beat.beat));
  }
  if (!backlog && !status?.guidance) schedule(event);
}

function schedule(event: LiveEvent) {
  if (!status?.controller || status.id !== event.performance_id || !event.beat || event.target_mono === undefined) return;
  if (receiptTake !== event.performance_id) {
    receiptTake = event.performance_id;
    sounded.clear();
    declined.clear();
    pulses.clear();
  }
  if (sounded.has(event.seq)) return;
  const beat = event.beat;
  const pulse = beat.number == null ? undefined : `${beat.epoch}/${beat.number}`;
  if (pulse && pulses.has(pulse)) return;
  if (status.guidance && event.target_mono <= status.server_mono) return;
  const browserTarget = offset === undefined ? undefined : event.target_mono - offset;
  // Passive beats are announced much closer to the target than the continuous grid.
  const timing = browserTarget === undefined ? undefined : audio?.timing(browserTarget, status.guidance ? .210 : .012);
  activeAudioId = event.performance_id;
  const muted = preferences().mute || status.muted;
  const unavailable = status.guidance && (!status.player_ready || audio?.context.state !== "running");
  const scheduled = !muted && !status.paused && !stopPending && !unavailable
    && timing && (audio?.play(event.seq, beat, timing.at) ?? false);
  if (scheduled) {
    sounded.add(event.seq);
    if (pulse) pulses.set(pulse, event.seq);
  }
  else if (declined.has(event.seq)) return;
  else declined.add(event.seq);
  record(event.performance_id, {seq: event.seq, kind: scheduled ? "scheduled" : "missed",
    reason: muted ? "muted" : status.paused ? "paused" : unavailable ? "player_interrupted"
      : stopPending ? "interrupted" : !scheduled ? "late" : undefined,
    at_s: beat.target_s, clock: timing?.clock, audio_s: timing?.at,
    browser_target_s: browserTarget, server_to_browser_offset_s: offset, output_delay_s: timing?.outputDelay});
}

function devicePaired(current = status) {
  return Boolean(current?.owner && current.sources.some(source => source.ip === current.owner));
}

function route(focus = false) {
  const onLive = location.pathname === "/live" || Boolean(status?.id);
  home.hidden = onLive;
  live.hidden = !onLive;
  document.body.dataset.surface = onLive ? "live" : "home";
  sample.pause();
  if (onLive) {
    const params = new URLSearchParams(location.search);
    const sport = status?.sport ?? homeReady?.sport ?? params.get("sport") ?? localStorage.getItem(scopedKey("sport"));
    sportField.value = sport === "running" ? "running" : "jump-rope";
    if (params.has("device")) element<HTMLDetailsElement>("connection-detail").open = true;
    sportDisplay();
    if (focus) element("live-title").focus({preventScroll: true});
    profileLoad ??= instrument.load().catch(notify);
    void connect().catch(notify);
    void checkReadiness();
  } else {
    desiredControl = false;
    if (focus) element("home-title").focus({preventScroll: true});
    if (status?.controller) {
      stopAudio(takeTime(), true);
      void send("release").then(update).catch(notify);
    }
    ws?.close();
    ws = undefined;
    void loadHome();
  }
  if (!onLive && location.hash === "#sample-strip") {
    requestAnimationFrame(() => {
      element("sample-strip").scrollIntoView({block: "center"});
      (document.querySelector<HTMLButtonElement>(".glass-play button") ?? sampleButton).focus({preventScroll: true});
    });
  } else window.scrollTo(0, 0);
}

async function checkReadiness() {
  if (!account || checking || status?.controller || leaving) return homeReady;
  checking = true;
  try {
    homeReady = await request<Readiness>("/api/live/readiness");
    element("home-resume").hidden = !homeReady.resume;
    const link = element<HTMLAnchorElement>("home-resume");
    if (homeReady.sport) link.href = "/live?sport=" + homeReady.sport;
    if (status && !status.controller && !live.hidden) update(status);
    return homeReady;
  } catch (error) {if (!live.hidden) notify(error);}
  finally {checking = false;}
}

async function loadHome() {
  if (!account || leaving) return;
  await checkReadiness();
  try {
    const [record] = await request<MotionRow[]>(
      "/api/records?from=1970-01-01&limit=1&tz=" + -new Date().getTimezoneOffset());
    element("home-recent").hidden = !record;
    if (!record) return;
    element("recent-detail").textContent = [sportName(record.sport), new Date(record.started).toLocaleDateString(),
      record.sport && record.count != null ? record.count + " " + sports[record.sport].countUnit : "",
      record.effective != null ? timeLabel(record.effective) + " 有效" : "",
      record.take_status === "recoverable" ? "待恢复" : ""].filter(Boolean).join(" · ");
    element<HTMLAnchorElement>("recent-link").href = "/review?id=" + record.id;
  } catch (error) {element("home-status").textContent = String(error);}
}

function update(next: Status) {
  if (status && next.server_mono < status.server_mono) return;
  if (status?.controller && (!next.controller || next.id !== status.id)) {
    stopAudio(next.server_mono - (status.started_mono ?? next.server_mono));
  }
  status = next;
  const pendingTake = !next.controller && homeReady?.resume && !live.hidden ? homeReady.resume : null;
  const online = Boolean(ws && ws.readyState === WebSocket.OPEN);
  const inMotion = Boolean(next.id || pendingTake);
  const canResume = pendingTake && !next.controller_busy && !homeReady?.busy;
  document.body.dataset.recording = String(Boolean(next.id && next.controller));
  preparation.hidden = inMotion;
  active.hidden = !inMotion;
  element("back-home").hidden = inMotion;
  stage.dataset.state = next.state;
  sportField.disabled = styleField.disabled = modeField.disabled = intensityField.disabled = Boolean(inMotion || next.calibrating || next.trial);
  const guideMode = modeField.value === "personal-guide";
  intensityLabel.hidden = !guideMode;
  targetField.disabled = sportField.disabled;
  if (next.sport) sportField.value = next.sport;
  else if (pendingTake && homeReady?.sport) sportField.value = homeReady.sport;
  if (next.id) modeField.value = next.guidance ? "personal-guide" : "motion";
  sportDisplay();
  const sport = next.sport ?? selectedSport();
  const title = element("live-title");
  const titleText = inMotion ? sports[sport].name + "中" : "准备" + sports[sport].name;
  if (title.firstChild?.textContent !== titleText) title.firstChild!.textContent = titleText;
  const paired = devicePaired(next) || !next.controller && homeReady?.paired === true;
  const claimable = next.controller && !!next.listen && !paired && next.sources.length > 0;
  const busy = !next.controller && next.controller_busy;
  const canStart = online && !busy && paired && !inMotion && !next.calibrating && !next.trial;
  control.hidden = paired || next.controller && Boolean(next.listen);
  control.disabled = !online || busy || setupPending;
  listen.disabled = !online || busy || !!next.id || setupPending;
  claim.hidden = !claimable;
  claim.disabled = setupPending;
  audition.hidden = !paired;
  audition.disabled = busy || setupPending;
  start.hidden = !canStart;
  start.disabled = setupPending;
  runTrial.disabled = !paired || setupPending || !!next.calibrating;
  runTrial.textContent = next.trial ? "结束试跑" : "开始试跑";
  element("preparation").dataset.step = paired ? "ready" : claimable ? "claim" : "connect";
  const info = busy ? "设备使用中 · 当前控制页可继续运动。" : !online ? "正在连接本机。"
    : paired ? needsAudio ? "腕带已就绪。点开始并允许浏览器播放声音。"
      : preferences().mute ? "腕带已就绪。已在设置中静音，动作仍会记录。" : "腕带已就绪。可直接开始，也可以先试音。"
      : claimable ? "收到动作信号。选择并认领你的腕带。"
        : next.listen ? "动一动手腕，等腕带出现在这里。" : "打开腕带，连接后轻轻挥腕。";
  const controlStatus = element("control-status");
  if (controlStatus.textContent !== info) controlStatus.textContent = info;
  const step = paired ? 2 : next.listen ? 1 : 0;
  steps.forEach((node, i) => {
    node.classList.toggle("done", i < step);
    if (i === step) node.setAttribute("aria-current", "step");
    else node.removeAttribute("aria-current");
  });
  element("device-choice").hidden = !claimable && !paired;
  const current = sources.value;
  const ids = next.sources.map(source => source.ip);
  if (ids.join() !== [...sources.options].map(option => option.value).join()) {
    sources.replaceChildren(...ids.map(ip => new Option(ip, ip)));
    if (ids.includes(current)) sources.value = current;
    else if (next.owner && ids.includes(next.owner)) sources.value = next.owner;
  }
  sources.disabled = paired;
  const selected = next.sources.find(source => source.ip === sources.value);
  element("device-motion").textContent = selected ? (next.owner === selected.ip ? "已认领 · " : "")
    + Math.round(selected.gyro_dps) + " °/s" : paired ? "已保留认领的腕带" : "等待腕带样本";
  if (next.trial) element("device-motion").textContent = `试跑 · ${next.trial.count} 步` +
    (next.trial.cadence != null ? ` · ${Math.round(next.trial.cadence)} 步/分` : "");
  const enablePlayer = Boolean(next.guidance && next.controller && !next.player_ready && !next.paused);
  resume.hidden = !pendingTake && !enablePlayer;
  resume.disabled = !(canResume || enablePlayer) || setupPending;
  const commands = !next.controller || !next.id || !online || transportPending;
  pause.disabled = end.disabled = mark.disabled = mute.disabled = commands;
  project.disabled = commands;
  if (project.disabled) stopProject.hidden = true;
  pause.dataset.paused = String(next.paused);
  pause.textContent = next.paused ? "继续" : "暂停";
  mute.textContent = next.muted ? "取消静音" : "静音";
  mute.setAttribute("aria-pressed", String(Boolean(next.muted)));
  resync.hidden = !next.guidance;
  resync.disabled = commands || next.paused || !next.guidance?.initial;
  if (inMotion) {
    const elapsed = next.started_mono == null ? 0 : Math.max(0, next.server_mono - next.started_mono);
    const guide = next.guidance;
    const reliable = guide ? guide.visual != null && !next.paused : next.state === "locked";
    const phase = guide && reliable ? "locked" : next.state;
    const reason = guide?.reason ?? next.reason;
    const searching = Boolean(next.id && !reliable && !next.paused && phase !== "lost" && reason !== "signal_gap");
    if (searching !== lastSearching || searchSince === undefined) searchSince = next.server_mono;
    lastSearching = searching;
    const label = pendingTake && !canResume ? "设备使用中 · 等待当前控制页" : motionState({state: phase, sport, reason,
      muted: next.muted || preferences().mute, music_active: guide ? reliable : undefined,
      player_interrupted: Boolean(guide && next.controller && (!next.player_ready || needsAudio))},
      {remote: online, enabled: !pendingTake, waiting: Boolean(searching && next.packets > 10 && next.server_mono - searchSince > 10)});
    const announcement = element("motion-status");
    if (announcement.textContent !== label) announcement.textContent = label;
    const cue = next.paused || !online ? "" : rhythmCue(next.personal_rhythm);
    const cueLine = element("live-rhythm-cue");
    cueLine.hidden = !cue;
    if (cueLine.textContent !== cue) cueLine.textContent = cue;
    const rhythmDetail = element("rhythm-detail");
    const prior = next.personal_rhythm?.prior_median;
    const shift = next.personal_rhythm?.today_offset;
    const source = next.personal_rhythm?.prior_source;
    const reference = source === "running-default" || source === "jumprope-default" ? "默认巡航参考" : source === "cohort" ? "同组巡航参考" : "个人巡航参考";
    rhythmDetail.hidden = prior == null;
    rhythmDetail.textContent = prior == null ? "" : reference + " " + prior.toFixed(1) + " " + sports[sport].unit
      + (shift == null ? "" : " · 今日偏移 " + (shift > 0 ? "+" : "") + shift.toFixed(1) + " " + sports[sport].unit);
    stage.dataset.state = phase;
    stage.dataset.guide = reliable ? "active" : "listening";
    element("live-count").textContent = pendingTake ? "—" : String(next.count);
    element("live-elapsed").textContent = timeLabel(elapsed);
    const showCadence = guide ? !next.paused : reliable;
    element("live-tempo").textContent = online && showCadence && next.cadence != null ? String(Math.round(next.cadence)) : "—";
    element("live-connection").textContent = online ? "本机已连接" : "正在重连本机";
    element("live-state").textContent = states[phase] ?? phase;
    element("take-detail").textContent = next.packets + " 个样本" + (next.jitter_ms == null ? "" : " · 抖动 " + next.jitter_ms + " ms");
    element("guide-meter").hidden = !guide;
    element("guide-output").textContent = guide?.output_period_s ? String(Math.round(60 / guide.output_period_s)) : "—";
    const progress = element<HTMLProgressElement>("guide-progress");
    progress.hidden = !guide || Boolean(guide.initial) || next.paused;
    progress.max = guide?.fit_intervals ?? 9;
    progress.style.setProperty("--parts", String(Math.min(12, progress.max)));
    progress.value = guide?.evidence ?? 0;
    const pulse = reliable ? guide?.visual : undefined;
    if (guide && pulse && visualPulse !== pulse.seq) {
      visualPulse = pulse.seq;
      if (sport === "running") showRun(pulse.beat, pulse.cadence ?? pulse.bpm);
      else showJump(pulse.beat, pulse.bpm, pulse.brightness);
      element<HTMLMeterElement>("live-tone").value = pulse.brightness;
      lights.forEach((light, index) => light.classList.toggle("active", index + 1 === pulse.beat));
    } else if (!reliable) {
      visualPulse = undefined;
      showJump(); showRun();
      lights.forEach(light => light.classList.remove("active"));
    }
  }
  instrument.update(next);
  const wood = element<HTMLSelectElement>("preset-select").querySelector<HTMLOptionElement>('[value="half-time-v1"]');
  const woodName = modeField.value === "personal-guide" ? "木鼓 · 连续主拍" : "半速木鼓";
  if (wood && wood.textContent !== woodName) wood.textContent = woodName;
  if (next.error) notify(next.error);
}

async function connect() {
  await openSession();
  if (leaving || !account || live.hidden || ws) return;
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
    if (status?.pending_beat) schedule(status.pending_beat);
  };
  connection.onclose = event => {
    if (ws !== connection) return;
    ws = undefined;
    if (event.code === 1008) return sessionChanged();
    if (status) {
      stopAudio(takeTime(), true);
      update({...status, controller: false});
    }
    if (!leaving && !live.hidden) setTimeout(() => void connect().catch(notify), 750);
  };
}

async function recoverControl() {
  try {
    await synchronize();
    update(await send("control", {audio_ready: audio?.context.state === "running"}));
  } catch (error) {notify(error);}
}

async function useAudio() {
  if (!audio) {
    audio = new LiveAudio();
    audio.context.onstatechange = () => {
      if (leaving || !status?.controller || !status.id || !status.guidance) return;
      const ready = audio?.context.state === "running";
      if (!ready) stopAudio(takeTime());
      void send("player", {id: status.id, ready}).then(update).catch(notify);
    };
  }
  let deadline: number | undefined;
  try {
    await Promise.race([audio.context.resume(), new Promise<never>((_, reject) => {
      deadline = window.setTimeout(() => reject(new Error("点「启用声音并开始」，允许此页播放声音。")), 1500);
    })]);
  } finally {window.clearTimeout(deadline);}
  refreshVolume();
  if (audio.context.state !== "running") throw new Error("启用声音后即可开始，请检查浏览器播放权限。");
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
  stopPending = stop;
  try {
    const at = status.started_mono == null || offset == null ? status.server_mono - (status.started_mono ?? status.server_mono)
      : performance.now() / 1000 + offset - status.started_mono;
    if (stop) stopAudio(at);
    return await send(action, {id: status.id, ...extra});
  } finally {
    transportPending = false;
    stopPending = false;
  }
}

async function ensureControl() {
  if (!status?.controller) {
    update(await send("control", {audio_ready: audio?.context.state === "running"}));
    desiredControl = true;
  }
  if (offset == null) await synchronize();
}

function configure(action: () => Promise<void>) {
  return handle(async () => {
    if (setupPending) return;
    setupPending = true;
    if (status) update(status);
    try {await action();}
    finally {
      setupPending = false;
      if (status) update(status);
    }
  });
}

async function listenDefault() {
  if (!status?.listen && !status?.id) update(await send("listen", {bind: "0.0.0.0", port: 5005}));
}

async function startMotion() {
  await profileLoad;
  startKey ??= crypto.randomUUID();
  const result = await send("start", {id: startKey, mode: modeField.value,
    guidance_intensity: intensityField.value, ...targetPayload(),
    ...(selectedSport() === "running" ? {preset: styleField.value} : instrument.selection())});
  startKey = undefined;
  update(result);
  if (result.saved) location.assign("/review?id=" + result.saved);
  if (result.id) {
    localStorage.setItem(scopedKey("sport"), selectedSport());
    element("live-title").focus({preventScroll: true});
  }
}

async function unlockForStart() {
  try {
    await useAudio();
    needsAudio = false;
    return true;
  } catch {
    needsAudio = true;
    notify("请点「启用声音并开始」或「启用声音并继续」，允许浏览器播放声音。");
    return false;
  }
}

control.onclick = configure(async () => {
  await ensureControl();
  await listenDefault();
});
element<HTMLFormElement>("listener-form").onsubmit = event => {
  event.preventDefault();
  configure(async () => {
    await ensureControl();
    update(await send("listen", {bind: element<HTMLInputElement>("bind").value.trim(),
      port: element<HTMLInputElement>("port").valueAsNumber}));
  })();
};
claim.onclick = configure(async () => {
  update(await send("claim", {ip: sources.value}));
  requestAnimationFrame(() => {if (!start.hidden) start.focus({preventScroll: true});});
});
audition.onclick = handle(async () => {
  await useAudio();
  audio?.audition(.6);
});
runTrial.onclick = handle(async () => update(await send(status?.trial ? "trial-stop" : "trial-start")));
start.onclick = configure(async () => {
  if (await unlockForStart()) {
    await ensureControl();
    await startMotion();
  }
});
resume.onclick = configure(async () => {
  if (!await unlockForStart()) return;
  await ensureControl();
  if (status?.id && status.guidance && !status.player_ready)
    update(await send("player", {id: status.id, ready: true}));
  element("live-title").focus({preventScroll: true});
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
  if (status?.id) update(await send("resync", {id: status.id}));
});
mark.onclick = handle(async () => {
  if (!status?.id) return;
  await send("mark", {id: status.id, label: "喜欢的片段"});
  message.textContent = "已标记当前片段。";
});
end.onclick = handle(async () => {
  if (!status?.id) return;
  const saved = await changeTransport("end", {include_in_baseline: endIncludeBaseline.checked});
  if (!saved) return;
  await flushReceipts();
  await flushReceipts();
  update(saved);
  if (saved.saved) location.assign("/review?id=" + saved.saved);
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
  else await active.requestFullscreen();
});

const instrument = new Instrument(async (action, values) => update(await send(action, values)),
  async (notes, brightness) => {
    await useAudio();
    audio?.audition(brightness, notes);
  }, notify);
await ready;

const hoverRope = jumpPrint(element<HTMLCanvasElement>("home-rope"));
const hoverRun = jumpPrint(element<HTMLCanvasElement>("home-run"), true);
for (const link of document.querySelectorAll<HTMLAnchorElement>("[data-motion-sport]")) {
  const paint = link.dataset.motionSport === "running" ? hoverRun : hoverRope;
  let step = 0;
  const show = () => paint(step = step % 4 + 1, 113, .55);
  link.addEventListener("pointerenter", show);
  link.addEventListener("focus", show);
  link.addEventListener("pointerleave", () => paint());
  link.addEventListener("blur", () => paint());
  link.onclick = event => {
    if (!account || event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    if (setupPending) return;
    history.pushState(null, "", link.href);
    route(true);
    // This must run inside the tap, before checking the lease or waiting for the socket.
    const audioReady = unlockForStart();
    configure(async () => {
      const available = await audioReady;
      let availability = await request<Readiness>("/api/live/readiness");
      for (const delay of [140, 240, 280]) {
        if (!availability.paired || !availability.busy || availability.resume || status?.controller) break;
        await new Promise(resolve => setTimeout(resolve, delay));
        availability = await request<Readiness>("/api/live/readiness");
      }
      homeReady = availability;
      if (availability.resume || availability.busy && !status?.controller) return;
      await ensureControl();
      if (devicePaired() && available) await startMotion();
      else await listenDefault();
    })();
  };
}

element<HTMLAnchorElement>("back-home").onclick = event => {
  if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
  event.preventDefault();
  history.pushState(null, "", "/");
  if (!status?.id) desiredControl = false;
  route(true);
};
window.addEventListener("popstate", () => route(true));

sampleButton.onclick = async () => {
  if (!sample.paused) {sample.pause(); return;}
  sampleButton.disabled = true;
  try {
    if (!sampleUrl) {
      const score = await request<{duration_s: number; variants: Record<string, Beat[]>}>("/api/composition?id=demo-continuous");
      const guide = score.variants["personal-guide"].filter(beat => beat.cancelled_s === null);
      if (!guide.length) throw new Error("示例暂时无法播放。");
      const from = Math.max(0, guide[0].target_s - .25);
      const end = Math.min(score.duration_s, from + 14);
      sampleBeats = guide.filter(beat => beat.target_s < end).map(beat => ({...beat, target_s: beat.target_s - from,
        cutoff_s: beat.cutoff_s == null ? undefined : beat.cutoff_s - from,
        music: beat.music && {...beat.music, cutoff_s: beat.music.cutoff_s == null ? undefined : beat.music.cutoff_s - from,
          notes: beat.music.notes.map(note => ({...note, start_s: note.start_s - from, end_s: note.end_s - from}))}}));
      sampleUrl = URL.createObjectURL(await renderWav(sampleBeats, end - from));
      sample.src = sampleUrl;
    }
    await sample.play();
  } catch (error) {element("home-status").textContent = String(error);}
  finally {sampleButton.disabled = false;}
};
for (const event of ["play", "pause", "ended"]) sample.addEventListener(event, () => {
  const playing = !sample.paused && !sample.ended;
  element("sample-strip").dataset.playing = String(playing);
  sampleButton.textContent = playing ? "暂停示例" : "试听 ▷";
  sampleButton.setAttribute("aria-pressed", String(playing));
  if (!playing) hoverRope();
});
const sampleProgress = element<HTMLProgressElement>("sample-progress");
const ropePoster = document.querySelector<HTMLElement>('[data-motion-sport="jump-rope"] .door-print');
sample.ontimeupdate = () => {
  if (sample.duration > 0) sampleProgress.value = sample.currentTime / sample.duration;
  if (sample.paused) return;
  const key = sampleBeats.findLastIndex(beat => beat.target_s <= sample.currentTime);
  if (key < 0 || key === sampleKey) return;
  sampleKey = key;
  const beat = sampleBeats[key];
  hoverRope(beat.beat, beat.drum_bpm, beat.brightness);
  if (ropePoster && document.documentElement.dataset.motion !== "reduce"
      && document.documentElement.dataset.lamps !== "off" && !matchMedia("(prefers-reduced-motion: reduce)").matches
      && getComputedStyle(ropePoster).getPropertyValue("--steps")) {
    ropePoster.animate([{translate: "0 0"}, {translate: "0 -3px"}, {translate: "0 0"}],
      {duration: 220, easing: "ease-out"});
  }
};

route();
window.addEventListener("studio-session-ended", () => {
  leaving = true;
  ws?.close();
  void audio?.context.close();
  if (sampleUrl) URL.revokeObjectURL(sampleUrl);
  pending.clear();
});
setInterval(() => void flushReceipts(), 350);
setInterval(() => {if (!live.hidden && !status?.controller) void checkReadiness();}, 800);
setInterval(() => {if (status?.controller && live.hidden === false) void synchronize().catch(notify);}, 12_000);
window.addEventListener("pagehide", () => {
  leaving = true;
  sample.pause();
  stopAudio(takeTime(), true);
  void flushReceipts(true);
  if (status?.controller) void request("/api/live/release", {client}, true).catch(() => {});
  ws?.close();
  ws = undefined;
});
window.addEventListener("pageshow", event => {
  if (event.persisted) {
    leaving = false;
    route();
  }
});
