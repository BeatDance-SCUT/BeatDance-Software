import {LiveAudio} from "./audio.js";
import {binary, download, element, preferences, request, savePreferences} from "./local.js";

interface Storage {
  counts: {takes: number; works: number; profiles: number; revisions: number};
  exports: {id: string; title: string; format: string; size: number}[];
  raw_bytes: number;
  database_bytes: number;
  free_bytes: number;
  restore_pending: boolean;
  restore_result?: string;
}

const input = (id: string) => element<HTMLInputElement>(id);
const status = (text: unknown) => {element("settings-status").textContent = text instanceof Error ? text.message : String(text);};
const mb = (bytes: number) => (bytes / 1_000_000).toFixed(1) + " MB";
const run = (job: () => Promise<unknown>) => () => void job().catch(status);
const bind = (id: string, job: () => Promise<unknown>) => {element<HTMLButtonElement>(id).onclick = run(job);};
const json = (data: object) => new Blob([JSON.stringify(data)], {type: "application/json"});
let audio: LiveAudio | undefined;

const initial = preferences();
input("reduce-motion").checked = initial.reduce;
input("hide-lamps").checked = initial.hideLamps;
input("mute-live").checked = initial.mute;
input("live-volume").value = String(initial.volume);
function updatePreferences() {
  const choice = {reduce: input("reduce-motion").checked, hideLamps: input("hide-lamps").checked,
    mute: input("mute-live").checked, volume: input("live-volume").valueAsNumber};
  savePreferences(choice);
  audio?.setVolume(choice.mute ? 0 : choice.volume);
}
function showVolume() {
  document.querySelector<HTMLElement>(".speaker-print")!.style.setProperty("--volume", input("live-volume").value);
  element("volume-label").textContent = Math.round(input("live-volume").valueAsNumber * 100) + "%";
}
showVolume();
input("live-volume").addEventListener("input", showVolume);
for (const id of ["reduce-motion", "hide-lamps", "mute-live", "live-volume"]) input(id).oninput = updatePreferences;

async function storage() {
  const [info, works] = await Promise.all([request<Storage>("/api/storage"),
    request<{id: string; title: string; archived: number}[]>("/api/works")]);
  const total = info.database_bytes + info.raw_bytes;
  const strip = document.querySelector<HTMLElement>(".storage-strip")!;
  strip.style.setProperty("--database-share", (total ? 100 * info.database_bytes / total : 0) + "%");
  strip.hidden = total === 0;
  element("storage-summary").textContent = info.counts.works + " 个作品 · " + info.counts.takes + " 次演奏 · 索引 "
    + mb(info.database_bytes) + " · 原始记录 " + mb(info.raw_bytes) + " · 磁盘可用 " + mb(info.free_bytes);
  element("restore-status").textContent = info.restore_result ?? (info.restore_pending ? "已安排在下次启动还原。" : "");
  element("cancel-restore").hidden = !info.restore_pending;
  const rows = (id: string, files: {id: string; label: string}[], endpoint: string, warning: string) => {
    const list = element(id);
    list.replaceChildren(...files.map(file => {
      const row = document.createElement("div");
      const title = document.createElement("span");
      const remove = document.createElement("button");
      row.className = "take-row";
      title.textContent = file.label;
      remove.type = "button";
      remove.textContent = "清理";
      remove.setAttribute("aria-label", "清理 " + file.label);
      remove.onclick = run(async () => {
        if (!confirm(warning + "\n" + file.label)) return;
        await request("/api/storage/" + endpoint, {id: file.id});
        await storage();
        status("已清理。");
      });
      row.append(title, remove);
      return row;
    }));
    if (!files.length) list.textContent = "没有可清理的条目。";
  };
  rows("export-files", info.exports.map(file => ({id: file.id, label: file.title + " · " + file.format + " · " + mb(file.size)})),
    "delete-export", "删除生成的文件？可以从原版本重新导出。");
  rows("archive-files", works.filter(work => work.archived).map(work => ({id: work.id, label: work.title})),
    "delete-archived", "删除已归档作品和全部改编版本？");
}

bind("output-test", async () => {
  audio ??= new LiveAudio();
  await audio.context.resume();
  audio.setVolume(preferences().volume);
  audio.audition(.75);
  const speaker = document.querySelector<HTMLElement>(".speaker-print")!;
  if (!preferences().reduce && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    speaker.querySelectorAll("i").forEach((ring, i) => {
      ring.getAnimations().forEach(animation => animation.cancel());
      ring.animate([{opacity: .15, translate: "-4px 0"}, {opacity: 1, translate: "0 0"}],
        {duration: 420, delay: i * 85});
    });
  }
  const context = audio.context;
  const output = context.outputLatency ? " · 输出延迟估计 " + Math.round(context.outputLatency * 1000) + " ms" : "";
  element("output-detail").textContent = context.state === "running"
    ? "已触发试音 · " + context.sampleRate + " Hz" + output : "音频未启动，请检查浏览器和系统输出。";
});
bind("diagnostic", async () => {
  const info = await request<Storage>("/api/storage");
  const clock = await request<{server_mono: number}>("/api/clock");
  const summary = {version: "1.0.0", protocol: "UDP v1", sound: "beatdance-synth-v1", browser: navigator.userAgent,
    clock: Number.isFinite(clock.server_mono), storage: info.counts, audio: audio ? {
      sample_rate: audio.context.sampleRate, state: audio.context.state,
      base_latency_s: audio.context.baseLatency, output_latency_s: audio.context.outputLatency,
    } : null};
  download(new Blob([JSON.stringify(summary, null, 2)], {type: "application/json"}), "BeatDance-diagnostic.json");
});
bind("backup", async () => {
  status("正在生成备份。");
  const data = await binary("/api/storage/backup", json({raw: input("backup-raw").checked}));
  download(data, "BeatDance-backup-" + new Date().toISOString().slice(0, 10) + ".zip");
  status("备份已生成。");
});
bind("restore", async () => {
  const file = input("restore-file").files?.[0];
  if (!file) throw new Error("请先选择备份 ZIP。");
  if (file.size > 350_000_000) throw new Error("备份超过 350 MB。");
  if (!confirm("在下次启动时用此备份替换本机作品库索引？")) return;
  status("正在校验备份。");
  const response = await binary("/api/storage/restore", new Blob([file], {type: "application/zip"}));
  const info = JSON.parse(await response.text());
  await storage();
  status("已校验 " + info.files + " 项。请退出本机服务，再从启动入口打开 BeatDance Studio。");
});
bind("cancel-restore", async () => {
  await request("/api/storage/cancel-restore", {});
  await storage();
  status("已取消还原。");
});
void storage().catch(status);
