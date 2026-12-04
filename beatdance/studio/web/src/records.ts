import {element, ready, request, timeLabel} from "./local.js";
import {localDate, type MotionRow} from "./motion-data.js";
import {sports, sportName} from "./sport.js";

const form = element<HTMLFormElement>("records-filter");
const project = element<HTMLSelectElement>("records-sport");
const from = element<HTMLInputElement>("records-from");
const to = element<HTMLInputElement>("records-to");
const groups = element("record-groups");
const message = element("records-status");
const choices = [...document.querySelectorAll<HTMLButtonElement>("[data-days]")];
let range = "30";
let serial = 0;

function setRange(value: string) {
  range = value;
  element("records-dates").hidden = range !== "custom";
  for (const option of choices) option.setAttribute("aria-pressed", String(option.dataset.days === range));
  if (range === "custom") return;
  const today = new Date();
  to.value = localDate(today);
  if (range !== "all") today.setDate(today.getDate() - (Number(range) - 1));
  from.value = range === "all" ? "1970-01-01" : localDate(today);
}

function render(rows: MotionRow[]) {
  const sorted = new Map<string, MotionRow[]>();
  for (const row of rows) {
    if (!sorted.has(row.day)) sorted.set(row.day, []);
    sorted.get(row.day)!.push(row);
  }
  const back = location.pathname + location.search;
  groups.replaceChildren(...Array.from(sorted, ([day, records], index) => {
    const section = document.createElement("section");
    section.className = "record-day";
    const title = document.createElement("h2");
    title.textContent = day.replaceAll("-", " · ");
    const list = document.createElement("ul");
    for (const record of records) {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = "/review?" + new URLSearchParams({id: record.id, back});
      link.className = "record-slip";
      link.dataset.sport = record.sport ?? "unknown";
      const icon = document.createElement("span");
      icon.className = "record-sigil";
      icon.setAttribute("aria-hidden", "true");
      icon.append(document.createElement("i"), document.createElement("b"));
      const title = document.createElement("strong");
      title.textContent = sportName(record.sport);
      const info = document.createElement("small");
      const started = new Date(record.started);
      info.textContent = started.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
      if (record.take_status === "recoverable") info.textContent += " · 待恢复";
      const label = document.createElement("span");
      label.className = "record-name";
      label.append(title, info);
      const values = document.createElement("span");
      values.className = "record-values";
      const duration = document.createElement("span");
      duration.textContent = record.effective == null ? "—" : timeLabel(record.effective) + " 有效";
      const count = document.createElement("b");
      count.textContent = record.sport && record.count != null ? record.count + " " + sports[record.sport].countUnit : "待确认";
      values.append(duration, count);
      const arrow = document.createElement("span");
      arrow.className = "record-arrow";
      arrow.textContent = "↗";
      arrow.setAttribute("aria-hidden", "true");
      link.append(icon, label, values, arrow);
      item.append(link);
      list.append(item);
    }
    section.style.setProperty("--reveal", `${Math.min(index, 5) * 42}ms`);
    section.append(title, list);
    return section;
  }));
  element("records-empty").hidden = rows.length !== 0;
}

async function refresh() {
  const query = new URLSearchParams({sport: project.value, from: from.value, to: to.value,
    tz: String(-new Date().getTimezoneOffset())});
  const canonical = new URLSearchParams(query);
  canonical.set("range", range);
  history.replaceState(null, "", "?" + canonical);
  const key = ++serial;
  element("records-empty").hidden = true;
  form.setAttribute("aria-busy", "true");
  message.textContent = "正在读取记录。";
  try {
    const rows = await request<MotionRow[]>("/api/records?" + query);
    if (key !== serial) return;
    render(rows);
    message.textContent = "";
  } catch (error) {
    if (key === serial) {groups.replaceChildren(); message.textContent = error instanceof Error ? error.message : String(error);}
  } finally {if (key === serial) form.removeAttribute("aria-busy");}
}

for (const choice of choices) choice.onclick = () => {
  setRange(choice.dataset.days!);
  if (range === "custom") {from.focus(); return;}
  void refresh();
};
project.onchange = () => {if (form.reportValidity()) void refresh();};
form.onsubmit = event => {event.preventDefault(); void refresh();};
element<HTMLFormElement>("record-import").onsubmit = async event => {
  event.preventDefault();
  const field = element<HTMLInputElement>("record-import-file");
  const file = field.files?.[0];
  if (!file) return;
  try {
    if (file.size > 12_000_000) throw new Error("CSV 超过 12 MB。");
    const csv = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
    const stamp = element<HTMLInputElement>("record-import-time").value;
    const result = await request<{id: string}>("/api/rhythms/import", {csv,
      sport: element<HTMLSelectElement>("record-import-sport").value,
      synthetic: element<HTMLInputElement>("record-import-example").checked,
      started: stamp ? new Date(stamp).toISOString() : null});
    location.assign("/review?" + new URLSearchParams({id: result.id, back: location.pathname + location.search}));
  } catch (error) {message.textContent = error instanceof Error ? error.message : String(error);}
};

await ready;
const query = new URLSearchParams(location.search);
const sport = query.get("sport");
if ([...project.options].some(option => option.value === sport)) project.value = sport!;
setRange("30");
if (choices.some(option => option.dataset.days === query.get("range"))) setRange(query.get("range")!);
if (range === "custom") {
  from.value = query.get("from") ?? from.value;
  to.value = query.get("to") ?? to.value;
}
if (form.checkValidity()) await refresh();
