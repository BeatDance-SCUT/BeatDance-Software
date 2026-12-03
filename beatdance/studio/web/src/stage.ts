import {jumpPrint} from "./cover.js";
import {element, openSession} from "./local.js";

const showJump = jumpPrint(element<HTMLCanvasElement>("jump-print"));
const state = element("stage-state");
const tempo = element("stage-tempo");
const tone = element<HTMLMeterElement>("stage-tone");
const lamps = [...element("stage-lamps").children];
const labels: Record<string, string> = {waiting: "等待演奏", seeking: "寻拍", locked: "锁拍",
  lost: "休止", paused: "暂停", ended: "已结束"};

async function connect() {
  try {
    await openSession();
    const url = new URL("/api/stream?view=stage", location.href);
    url.protocol = "ws:";
    const connection = new WebSocket(url);
    connection.onmessage = response => {
      const data = JSON.parse(response.data);
      state.textContent = labels[data.state] ?? data.state;
      tempo.textContent = data.visual ? String(Math.round(data.visual.bpm)) : "—";
      tempo.parentElement!.dataset.idle = String(!data.visual);
      showJump(data.visual?.beat, data.visual?.bpm, data.visual?.brightness);
      tone.value = data.visual?.brightness ?? 0;
      lamps.forEach((lamp, i) => lamp.classList.toggle("active", data.visual?.beat === i + 1));
    };
    connection.onclose = reconnect;
  } catch {reconnect();}
}
function reconnect() {
  tempo.parentElement!.dataset.idle = "true";
  showJump();
  state.textContent = "正在重连";
  tempo.textContent = "—";
  tone.value = 0;
  lamps.forEach(lamp => lamp.classList.remove("active"));
  setTimeout(() => void connect(), 1500);
}
element<HTMLButtonElement>("full-stage").onclick = () => {
  if (document.fullscreenElement) void document.exitFullscreen();
  else void document.querySelector("main")?.requestFullscreen();
};
document.addEventListener("fullscreenchange", () => {
  element("full-stage").textContent = document.fullscreenElement ? "退出全屏" : "全屏投影";
});
void connect();
