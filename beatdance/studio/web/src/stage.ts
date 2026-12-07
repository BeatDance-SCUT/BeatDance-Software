import {jumpPrint} from "./cover.js";
import {motionState} from "./motion-state.js";
import {rhythmCue} from "./personal-rhythm.js";
import {sports, type Sport} from "./sport.js";
import {element, ready, timeLabel} from "./local.js";

const showJump = jumpPrint(element<HTMLCanvasElement>("jump-print"));
const runCanvas = element<HTMLCanvasElement>("run-print");
const showRun = jumpPrint(runCanvas, true);
const stage = runCanvas.closest<HTMLElement>(".live-stage")!;
const state = element("stage-state");
const cue = element("stage-rhythm-cue");
const tempo = element("stage-tempo");
const unit = element("stage-unit");
const lamps = [...element("stage-lamps").children];
let last: number | string | undefined;

async function connect() {
  try {
    await ready;
    const url = new URL("/api/stream?view=stage", location.href);
    url.protocol = "ws:";
    url.searchParams.set("key", new URLSearchParams(location.search).get("key") ?? "");
    const connection = new WebSocket(url);
    connection.onmessage = response => {
      const data = JSON.parse(response.data);
      const sport = data.sport as Sport | undefined;
      const label = motionState(data, {remote: true, actionable: false});
      if (state.textContent !== label) state.textContent = label;
      const hint = data.state === "paused" ? "" : rhythmCue(data.personal_rhythm);
      cue.hidden = !hint;
      if (cue.textContent !== hint) cue.textContent = hint;
      stage.dataset.state = data.state;
      if (sport) stage.dataset.sport = sport;
      const showCadence = data.music_active == null ? data.state === "locked" : data.state !== "paused";
      tempo.textContent = showCadence && data.cadence != null ? String(Math.round(data.cadence)) : "—";
      element("stage-music").hidden = data.music_active == null;
      element("stage-bpm").textContent = data.visual?.bpm == null ? "—" : String(Math.round(data.visual.bpm));
      unit.textContent = sport ? sports[sport].unit : "";
      element("stage-sport").textContent = sport ? sports[sport].name : "只读投屏";
      element("stage-count").textContent = sport ? String(data.count) : "—";
      element("stage-count-unit").textContent = sport ? sports[sport].countUnit : "";
      element("stage-elapsed").textContent = timeLabel(data.elapsed);
      if (data.visual?.seq !== last) {
        last = data.visual?.seq;
        if (sport === "jump-rope" && data.visual) showJump(data.visual.beat, data.visual.bpm, data.visual.brightness);
        else showJump();
        if (sport === "running" && data.visual) showRun(data.visual.beat, data.visual.cadence ?? data.visual.bpm);
        else showRun();
      }
      element("jump-print").hidden = sport !== "jump-rope";
      runCanvas.hidden = sport !== "running";
      lamps.forEach((lamp, i) => lamp.classList.toggle("active", data.visual?.beat === i + 1));
    };
    connection.onclose = reconnect;
  } catch {reconnect();}
}
function reconnect() {
  showJump();
  showRun();
  stage.dataset.state = "ended";
  state.textContent = "投屏已结束或尚未开启";
  cue.hidden = true;
  tempo.textContent = "—";
  unit.textContent = "";
  element("stage-count").textContent = "—";
  element("stage-elapsed").textContent = "—";
  element("stage-sport").textContent = "只读投屏";
  element("stage-count-unit").textContent = "";
  element("stage-music").hidden = true;
  delete stage.dataset.sport;
  element("jump-print").hidden = runCanvas.hidden = true;
  lamps.forEach(lamp => lamp.classList.remove("active"));

}
element<HTMLButtonElement>("full-stage").onclick = () => {
  if (document.fullscreenElement) void document.exitFullscreen();
  else void document.querySelector("main")?.requestFullscreen();
};
document.addEventListener("fullscreenchange", () => {
  element("full-stage").textContent = document.fullscreenElement ? "退出全屏" : "全屏投影";
});
void connect();
