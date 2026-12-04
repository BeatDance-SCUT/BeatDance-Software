import {jumpPrint} from "./cover.js";
import {sports, type Sport} from "./sport.js";
import {element, openSession} from "./local.js";

const showJump = jumpPrint(element<HTMLCanvasElement>("jump-print"));
const state = element("stage-state");
const tempo = element("stage-tempo");
const unit = element("stage-unit");
const lamps = [...element("stage-lamps").children];
const labels: Record<string, string> = {waiting: "等待演奏", seeking: "寻拍", locked: "锁拍",
  lost: "休止", paused: "暂停", ended: "已结束"};

async function connect() {
  try {
    await openSession();
    const url = new URL("/api/stream?view=stage", location.href);
    url.protocol = "ws:";
    url.searchParams.set("key", new URLSearchParams(location.search).get("key") ?? "");
    const connection = new WebSocket(url);
    connection.onmessage = response => {
      const data = JSON.parse(response.data);
      state.textContent = labels[data.state] ?? data.state;
      const sport = data.visual?.sport as Sport | undefined;
      tempo.textContent = data.visual?.cadence ? String(Math.round(data.visual.cadence)) : "—";
      unit.textContent = sport ? sports[sport].name + " · " + sports[sport].unit : "";
      tempo.parentElement!.dataset.idle = String(!data.visual);
      if (sport === "jump-rope") showJump(data.visual?.beat, data.visual?.bpm, data.visual?.brightness);
      else showJump();
      element("jump-print").hidden = sport === "running";
      lamps.forEach((lamp, i) => lamp.classList.toggle("active", data.visual?.beat === i + 1));
    };
    connection.onclose = reconnect;
  } catch {reconnect();}
}
function reconnect() {
  tempo.parentElement!.dataset.idle = "true";
  showJump();
  state.textContent = "投屏已结束或尚未开启";
  tempo.textContent = "—";
  unit.textContent = "";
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
