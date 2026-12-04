import {binary, download, element, ready, request, scopedKey} from "./local.js";
import {sports, sportName, type Sport} from "./sport.js";

type Filter = Sport | "all" | "unclassified";
type Metric = "frequency" | "variation";
type Interval = {start: number; end: number; dt: number; rate: number; run: number};
type Segment = [number, number, string];
interface Row {
  id: string; day: string; sport: Sport | null; started: string; wear: string;
  duration: number; effective: number; coverage: number; count: number;
  frequency: number | null; variation: number | null; interval_count: number;
}
interface Metrics extends Row {
  intervals: Interval[]; timeline: Segment[]; runs: number[]; first: number; last: number;
  arm_count: number; arm_frequency: number | null;
}
interface Detail extends Row {
  metrics: Metrics | null; capture: string | null; detector: string;
  works: {id: string; title: string; revision: string; offset: number; duration: number}[];
}
interface Baseline {
  rows: {day: string; frequency: number; variation: number}[];
  band: {low: number; median: number; high: number} | null;
  broadened: boolean;
  previous: {id: string; day: string} | null;
}
type Point = {x: number; y: number | null; run?: number};
const states: Record<string, string> = {active: "有效运动", pause: "主动暂停", gap: "设备断流", uncertain: "证据不足"};
const input = (id: string) => element<HTMLInputElement>(id);
const select = (id: string) => element<HTMLSelectElement>(id);
const filter = select("rhythm-sport");
const from = input("rhythm-from"), to = input("rhythm-to");
const metric = select("trend-metric");
const trend = element<HTMLCanvasElement>("rhythm-trend");
const comparison = element<HTMLCanvasElement>("comparison-chart");
const compare = select("motion-compare");
const alignment = select("motion-align");
const status = element("rhythm-status");
let rows: Row[] = [];
let detail: Detail | undefined, other: Detail | undefined, baseline: Baseline | undefined;
let applied = "", queryNumber = 0, selectionNumber = 0, compareNumber = 0;
let trendWindow: [number, number] = [0, 1];
let selected: [number, number] | undefined;
let dragStart: number | undefined;

const report = (error: unknown) => {status.textContent = error instanceof Error ? error.message : String(error);};
const shown = (n: number | null | undefined, digits = 1) => n == null ? "—" : n.toFixed(digits);
const signed = (n: number | null) => n == null ? "—" : (n > 0 ? "+" : "") + shown(n);
function middle(values: number[]) {
  const sorted = values.toSorted((a, b) => a - b);
  const i = Math.floor(sorted.length / 2);
  return sorted.length ? sorted.length % 2 ? sorted[i] : (sorted[i - 1] + sorted[i]) / 2 : null;
}
function dispersion(values: number[]) {
  const median = middle(values);
  return median && values.length >= 3 ? 100 * middle(values.map(value => Math.abs(value - median)))! / median : null;
}
function localDate(value: Date) {
  return [value.getFullYear(), String(value.getMonth() + 1).padStart(2, "0"),
    String(value.getDate()).padStart(2, "0")].join("-");
}
function datePreset() {
  const days = Number(select("rhythm-range").value);
  if (!days) return;
  const today = new Date();
  to.value = localDate(today);
  today.setDate(today.getDate() - days + 1);
  from.value = localDate(today);
}

function table(target: string, columns: string[], data: (string | Node)[][]) {
  const node = document.createElement("table");
  const head = node.createTHead().insertRow();
  for (const name of columns) {
    const th = document.createElement("th");
    th.scope = "col"; th.textContent = name; head.append(th);
  }
  const body = node.createTBody();
  for (const values of data) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().append(value);
  }
  element(target).replaceChildren(node);
}
function button(label: string, run: () => void) {
  const node = document.createElement("button");
  node.type = "button"; node.textContent = label; node.onclick = run;
  return node;
}
function card(title: string, value: string, definition: string, count: number) {
  const node = document.createElement("details");
  node.className = "panel rhythm-card";
  const summary = document.createElement("summary");
  const heading = document.createElement("span");
  const output = document.createElement("strong");
  heading.textContent = title; output.textContent = value;
  summary.append(heading, output);
  const note = document.createElement("p");
  note.textContent = definition + " · " + count + " 条记录";
  node.append(summary, note);
  return node;
}
function summary(sport: Filter) {
  const recognized = sport === "jump-rope" || sport === "running";
  const included = recognized ? rows.filter(row => row.count > 0).length : rows.length;
  const active = rows.filter(row => row.effective > 0);
  const cards = [card("运动次数", String(included), "每条有确认动作的独立运动记录计一次", included),
    card("有效时长", shown(rows.reduce((sum, row) => sum + (row.effective ?? 0), 0)) + " 秒",
      "累加各连续段内有效动作间隔", active.length)];
  if (recognized) {
    const usable = rows.filter(row => row.frequency != null);
    cards.push(card(sports[sport].count, String(rows.reduce((sum, row) => sum + (row.count ?? 0), 0)),
      "确认的" + (sport === "running" ? "落脚" : "跳跃") + "次数", rows.filter(row => row.count > 0).length),
      card("典型频率", shown(middle(usable.map(row => row.frequency!))) + " " + sports[sport].unit,
        "纳入记录的典型频率中位数。单次值为 60 ÷ 有效间隔中位数", usable.length));
  }
  element("rhythm-summary").replaceChildren(...(sport === "unclassified" ? cards.slice(0, 1) : cards));
}

function chart(canvas: HTMLCanvasElement, series: Point[][], domain: [number, number],
               xlabel: (x: number) => string, unit: string, band?: Baseline["band"], axisMax = 0) {
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = devicePixelRatio || 1;
  canvas.width = Math.round(width * scale); canvas.height = Math.round(height * scale);
  const context = canvas.getContext("2d")!;
  context.scale(scale, scale);
  const style = getComputedStyle(canvas);
  const color = (key: string) => style.getPropertyValue(key).trim();
  const colors = [color("--accent"), color("--kick")];
  const [lo, hi] = domain;
  const left = 45, right = width - 20, top = 28, bottom = height - 28;
  const x = (value: number) => left + (value - lo) / Math.max(.001, hi - lo) * (right - left);
  const maximum = Math.max(1, axisMax, band?.high ?? 0, ...series.flat().map(point => point.y ?? 0));
  const y = (value: number) => bottom - value / (maximum * 1.1) * (bottom - top);
  context.font = "12px system-ui";
  context.fillStyle = color("--ink");
  context.fillText(unit, left, 15);
  if (band) {
    context.fillStyle = color("--tint");
    context.fillRect(left, y(band.high), right - left, y(band.low) - y(band.high));
    context.setLineDash([5, 4]);
    context.strokeStyle = colors[1];
    context.beginPath(); context.moveTo(left, y(band.median)); context.lineTo(right, y(band.median)); context.stroke();
    context.setLineDash([]);
  }
  for (let i = 0; i <= 4; i++) {
    const val = maximum * i / 4;
    const offset = y(val);
    context.strokeStyle = color("--line");
    context.beginPath(); context.moveTo(left, offset); context.lineTo(right, offset); context.stroke();
    context.fillStyle = color("--ink");
    context.fillText(shown(val, maximum < 10 ? 1 : 0), 3, offset + 4);
    const at = lo + (hi - lo) * i / 4;
    context.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
    context.fillText(xlabel(at), x(at), height - 8);
    context.textAlign = "left";
  }
  series.forEach((points, index) => {
    context.strokeStyle = context.fillStyle = colors[index % colors.length];
    context.lineWidth = 2;
    let previous: Point | undefined;
    for (const point of points) {
      if (point.y === null) {previous = undefined; continue;}
      if (previous?.y != null && previous.run === point.run) {
        context.beginPath(); context.moveTo(x(previous.x), y(previous.y));
        context.lineTo(x(point.x), y(point.y)); context.stroke();
      }
      context.beginPath(); context.arc(x(point.x), y(point.y), points.length > 80 ? 1.3 : 3.4, 0, 2 * Math.PI);
      context.fill();
      previous = point;
    }
  });
}
const dayNumber = (day: string) => Date.parse(day) / 86_400_000;
function trendChart() {
  const sport = filter.value as Sport;
  if (!trend.isConnected || !rows.length || !(sport in sports)
      || element("trend-panel").hidden) return;
  const field = metric.value as Metric;
  const [start, end] = trendWindow;
  const points = rows.toReversed().map(row => ({x: dayNumber(row.day), y: row[field]}));
  chart(trend, [points], [start, end], x => new Date(x * 86_400_000).toISOString().slice(5, 10),
    field === "variation" ? "间隔波动率（%）" : sports[sport].unit);
}

function recordTable(sport: Filter) {
  const isSport = sport === "jump-rope" || sport === "running";
  const selectRow = (row: Row) => button(row.day, () => void openRecord(row.id).catch(report));
  const columns = sport === "all" ? ["日期", "运动", "有效时长（秒）"]
    : sport === "unclassified" ? ["日期", "待分类记录"]
    : ["日期", "有效时长（秒）", sports[sport].count, sports[sport].unit, "间隔波动率（%）", "有效间隔", "覆盖率"];
  table("record-table", columns, rows.map(row => {
    if (sport === "all") return [row.day, sportName(row.sport), shown(row.effective)];
    if (!isSport) return [row.day, selectRow(row)];
    return [selectRow(row), shown(row.effective), String(row.count), shown(row.frequency), shown(row.variation),
      String(row.interval_count), shown(row.coverage * 100, 0) + "%"];
  }));
}
async function refresh(keepId?: string) {
  const serial = ++queryNumber;
  ++selectionNumber; ++compareNumber;
  detail = other = baseline = undefined;
  element("record-detail").hidden = element("compare-panel").hidden = true;
  const sport = filter.value as Filter;
  const params = new URLSearchParams({sport, from: from.value, to: to.value, tz: String(-new Date().getTimezoneOffset())});
  applied = "?" + params;
  element<HTMLButtonElement>("rhythm-export").disabled = true;
  element("trend-panel").hidden = true;
  element("rhythm-summary").replaceChildren();
  element("record-table").replaceChildren();
  status.textContent = "正在读取运动记录。";
  const results = await request<Row[]>("/api/rhythms" + applied);
  if (serial !== queryNumber) return;
  rows = results;
  const start = dayNumber(params.get("from")!);
  trendWindow = [start, Math.max(start + 1, dayNumber(params.get("to")!))];
  element<HTMLButtonElement>("rhythm-export").disabled = false;
  const isSport = sport === "jump-rope" || sport === "running";
  element("trend-panel").hidden = !isSport || !rows.length;
  const begin = element<HTMLAnchorElement>("new-motion");
  begin.href = isSport ? "/live?sport=" + sport : "/live";
  begin.textContent = isSport ? "开始" + sports[sport].name : "开始运动";
  if (isSport) localStorage.setItem(scopedKey("sport"), sport);
  summary(sport); recordTable(sport); trendChart();
  status.textContent = rows.length ? "" : "这个日期范围内没有符合条件的记录。";
  if (keepId && rows.some(row => row.id === keepId)) await openRecord(keepId);
}

function histogram(data: Metrics) {
  const field = select("histogram-metric").value === "rate" && detail?.sport === "running" ? "rate" : "dt";
  const values = data.intervals.map(interval => interval[field]);
  const target = element("motion-histogram");
  target.replaceChildren();
  if (!values.length) {target.textContent = "资料不足，缺少连续有效间隔。"; return;}
  const min = Math.min(...values), max = Math.max(...values);
  const width = Math.max(field === "dt" ? .02 : 2, (max - min) / 9);
  const bins = Array<number>(Math.floor((max - min) / width) + 1).fill(0);
  for (const value of values) bins[Math.min(bins.length - 1, Math.floor((value - min) / width))]++;
  const largest = Math.max(...bins);
  bins.forEach((count, i) => {
    const row = document.createElement("div");
    const title = document.createElement("span");
    const bar = document.createElement("meter");
    const number = document.createElement("span");
    const digits = field === "dt" ? 2 : 0;
    title.textContent = shown(min + i * width, digits) + "–" + shown(min + (i + 1) * width, digits)
      + (field === "dt" ? " 秒" : " 步/分");
    bar.max = largest; bar.value = count; bar.setAttribute("aria-label", title.textContent);
    number.textContent = String(count);
    row.append(title, bar, number); target.append(row);
  });
}
function related(detail: Detail, interval?: [number, number], target = "motion-works") {
  const root = element(target);
  const links = detail.works.flatMap(work => {
    const start = interval ? Math.max(0, interval[0] - work.offset) : 0;
    const end = interval ? Math.min(work.duration, interval[1] - work.offset) : work.duration;
    if (interval && end - start < .035) return [];
    const anchor = document.createElement("a");
    anchor.href = "/works?" + new URLSearchParams({id: work.id, revision: work.revision,
      ...(interval ? {start: String(start), end: String(Math.max(end, start + .04))} : {})});
    anchor.textContent = (interval ? "试听选段 · " : "打开 · ") + work.title + " · " + work.revision.slice(0, 6);
    return [anchor];
  });
  root.replaceChildren(...links);
  if (!links.length) root.textContent = interval ? "所选区间没有覆盖它的作品版本。" : "这次运动还没有关联作品。";
}
function showSegment(segment: Segment) {
  if (!detail) return;
  selected = [segment[0], segment[1]];
  element("segment-detail").textContent = shown(segment[0], 2) + "–" + shown(segment[1], 2) + " 秒 · " + states[segment[2]];
  related(detail, selected);
  compareChart();
}
function openDetail(record: Detail) {
  detail = record;
  selected = undefined;
  element("record-detail").hidden = false;
  element("classify-record").hidden = record.sport != null;
  element("record-title").textContent = sportName(record.sport) + " · " + new Date(record.started).toLocaleString();
  const data = record.metrics;
  element("record-metrics").hidden = !data;
  element("record-evidence").textContent = data
    ? record.wear + " · " + record.detector + " · 总时长 " + shown(data.duration) + " 秒 · 有效 "
      + shown(data.effective) + " 秒 · " + data.interval_count + " 个有效间隔 · 覆盖 " + shown(data.coverage * 100, 0)
      + "% " + (data.interval_count ? "" : "· 资料不足，缺少连续有效动作")
    : "请确认运动类型。确认后可按项目回看有效间隔。";
  if (!data) return;
  element("histogram-choice").hidden = record.sport !== "running";
  histogram(data);
  element("motion-run-info").textContent = record.sport === "running"
    ? "完整摆臂 " + data.arm_count + " 次 · " + (data.arm_frequency == null ? "资料不足，缺少连续完整周期" : shown(data.arm_frequency) + " 次/分")
    : data.runs.length + " 个连续跳段 · 最长 " + shown(Math.max(0, ...data.runs)) + " 秒";
  element("segment-detail").textContent = "选择时间线或区间表中的一段。";
  const segments = element("motion-timeline");
  segments.replaceChildren(...data.timeline.map(segment => {
    const node = button("", () => showSegment(segment));
    node.className = "motion-" + segment[2];
    node.style.flexGrow = String(segment[1] - segment[0]);
    node.title = states[segment[2]] + " · " + shown(segment[0], 2) + "–" + shown(segment[1], 2) + " 秒";
    node.setAttribute("aria-label", node.title);
    return node;
  }));
  table("motion-segments", ["区间（秒）", "类型"], data.timeline.map(segment => [
    button(shown(segment[0], 2) + "–" + shown(segment[1], 2), () => showSegment(segment)), states[segment[2]]]));
  element<HTMLButtonElement>("motion-raw").disabled = !record.capture;
  related(record);
}

async function openRecord(id: string, against?: string) {
  const serial = ++selectionNumber;
  ++compareNumber;
  detail = other = baseline = undefined;
  element("compare-panel").hidden = true;
  const record = await request<Detail>("/api/rhythms/" + id);
  if (serial !== selectionNumber) return;
  openDetail(record);
  if (!record.sport || !record.metrics) return;
  const history = rows.filter(row => row.id !== id && row.sport === record.sport);
  element("compare-panel").hidden = false;
  const result = await request<Baseline>("/api/rhythms/" + id + "/baseline");
  if (serial !== selectionNumber) return;
  baseline = result;
  const previous = result.previous;
  compare.replaceChildren(new Option("单次曲线", ""), new Option("近期个人基准", "baseline"),
    ...(previous ? [new Option("上一次 · " + previous.day, previous.id)] : []),
    ...history.filter(row => row.id !== previous?.id).map(row => new Option("自选 · " + row.day, row.id)));
  compare.value = against ?? "";
  await updateComparison();
}
async function updateComparison() {
  const serial = ++compareNumber;
  const current = detail;
  const compareId = compare.value;
  const record = compareId && compareId !== "baseline" ? await request<Detail>("/api/rhythms/" + compareId) : undefined;
  if (serial !== compareNumber || current !== detail) return;
  other = record?.sport === current?.sport ? record : undefined;
  compareChart();
}
function compareChart() {
  if (!comparison.isConnected || !detail?.metrics || !detail.sport || element("compare-panel").hidden) return;
  const main = detail.metrics, match = other?.metrics;
  const relative = alignment.value === "relative";
  const bounds = (m: Metrics) => Math.max(.001, m.last - m.first);
  const points = (m: Metrics) => m.intervals.map(interval => ({
    x: (interval.end - m.first) * (relative ? 100 / bounds(m) : 1),
    y: interval.rate, run: interval.run,
  }));
  const width = Math.max(bounds(main), match ? bounds(match) : 0);
  const band = compare.value === "baseline" ? baseline?.band : null;
  chart(comparison, [points(main), ...(match ? [points(match)] : [])], [0, relative ? 100 : width],
    x => shown(x, relative ? 0 : 1) + (relative ? "%" : " 秒"), sports[detail.sport].unit, band);
  const speed = select("compare-speed").value;
  const a = main.intervals, b = match?.intervals ?? [];
  const values = (side: Interval[], peer: Interval[], data: Metrics) => {
    const lo = Math.min(...peer.map(item => item.rate)) * .98;
    const hi = Math.max(...peer.map(item => item.rate)) * 1.02;
    return side.filter(interval => {
    if (speed === "all") return true;
    if (speed === "segment") {
      if (!selected) return false;
      const ratio = relative ? bounds(data) / bounds(main) : 1;
      return interval.start >= data.first + (selected[0] - main.first) * ratio
        && interval.end <= data.first + (selected[1] - main.first) * ratio;
    }
      return interval.rate >= lo && interval.rate <= hi;
    }).map(item => item.dt);
  };
  const m = match ? dispersion(values(a, b, main)) : main.variation;
  const n = match ? dispersion(values(b, a, match)) : null;
  const delta = (a: number | null, b: number | null) => a != null && b != null ? a - b : null;
  const base = element("baseline-note");
  base.textContent = baseline?.band
    ? "个人基准 " + shown(baseline.band.low) + "–" + shown(baseline.band.high) + " " + sports[detail.sport].unit
      + " · " + baseline.rows.length + " 条 · " + baseline.rows.map(row => row.day).join("、")
      + (baseline.broadened ? "。同佩戴样本不足，已纳入其他佩戴配置。" : "。")
    : "个人基准资料不足。已有 " + (baseline?.rows.length ?? 0) + " 条可比较记录，至少需要 3 条。";
  element("comparison-delta").textContent = match
    ? "相对 " + new Date(other!.started).toLocaleDateString() + " · 典型频率 " + signed(delta(main.frequency, match.frequency))
      + " " + sports[detail.sport].unit + " · 有效时长 " + signed(main.effective - match.effective) + " 秒 · 波动率 "
      + (m == null || n == null ? "资料不足，每侧需至少 3 个符合条件的间隔" : signed(m - n) + " 个百分点")
    : band ? "相对个人基准中位数 " + signed(delta(main.frequency, band.median)) + " " + sports[detail.sport].unit
    : "典型频率 " + shown(main.frequency) + " " + sports[detail.sport].unit + " · 间隔波动率 " + shown(main.variation) + "%";
  const legend = element("comparison-legend");
  legend.replaceChildren(button("当前 · " + new Date(detail.started).toLocaleDateString(), () => {
    element("record-detail").scrollIntoView();
  }));
  if (other && match) {
    const id = other.id, mainId = detail.id;
    legend.append(button("参照 · " + new Date(other.started).toLocaleDateString(), () => void openRecord(id, mainId).catch(report)));
  }
  table("comparison-table", ["指标", "当前", match ? "参照" : "个人基准", "差值"],
    [["典型频率", shown(main.frequency), shown(match?.frequency ?? band?.median), signed(delta(main.frequency, match?.frequency ?? band?.median ?? null))],
      ["有效时长（秒）", shown(main.effective), shown(match?.effective), signed(delta(main.effective, match?.effective ?? null))],
      ["波动率（%）", shown(m), shown(n), signed(delta(m, n))],
      ["有效间隔数", String(main.interval_count), match ? String(match.interval_count) : "—", "—"]]);
}

function timelinePoint(canvas: HTMLCanvasElement, event: PointerEvent | MouseEvent) {
  const box = canvas.getBoundingClientRect();
  return Math.max(0, Math.min(1, (event.clientX - box.left - 45) / (box.width - 65)));
}
trend.onpointerdown = event => {dragStart = timelinePoint(trend, event); trend.setPointerCapture(event.pointerId);};
trend.onpointerup = event => {
  if (!rows.length) return;
  const end = timelinePoint(trend, event), start = dragStart ?? end;
  const [low, high] = trendWindow, span = high - low;
  const a = low + Math.min(start, end) * span, b = low + Math.max(start, end) * span;
  const picked = rows.filter(row => dayNumber(row.day) >= a - .04 * span && dayNumber(row.day) <= b + .04 * span);
  const nearest = rows.reduce((best, row) => Math.abs(dayNumber(row.day) - b) < Math.abs(dayNumber(best.day) - b) ? row : best);
  if (Math.abs(start - end) > .025 && picked.length > 1) void openRecord(picked[0].id, picked.at(-1)!.id).catch(report);
  else void openRecord(nearest.id).catch(report);
};
comparison.onclick = event => {
  if (!detail?.metrics) return;
  const position = timelinePoint(comparison, event), bounds = (m: Metrics) => m.last - m.first;
  const box = comparison.getBoundingClientRect();
  const maxLength = Math.max(bounds(detail.metrics), other?.metrics ? bounds(other.metrics) : 0);
  const maximum = Math.max(1, ...(detail.metrics.intervals.map(item => item.rate)),
    ...(other?.metrics?.intervals.map(item => item.rate) ?? []),
    compare.value === "baseline" ? baseline?.band?.high ?? 0 : 0);
  const candidates = [detail, other].flatMap(record => {
    const data = record?.metrics;
    if (!record || !data) return [];
    const at = data.first + position * (alignment.value === "relative" ? bounds(data) : maxLength);
    const interval = data.intervals.find(item => item.start <= at && item.end >= at);
    if (!interval) return [];
    const plottedY = box.height - 28 - interval.rate / (maximum * 1.1) * (box.height - 56);
    return [{record, interval, distance: Math.abs(event.clientY - box.top - plottedY)}];
  }).sort((a, b) => a.distance - b.distance);
  const chosen = candidates[0];
  if (!chosen) return;
  const {record, interval} = chosen;
  if (record === detail) showSegment([interval.start, interval.end, "active"]);
  related(record, [interval.start, interval.end], "comparison-link");
};
compare.onchange = () => void updateComparison().catch(report);
alignment.onchange = select("compare-speed").onchange = compareChart;
select("histogram-metric").onchange = () => {if (detail?.metrics) histogram(detail.metrics);};
metric.onchange = trendChart;
new ResizeObserver(trendChart).observe(trend);
new ResizeObserver(compareChart).observe(comparison);
window.addEventListener("studio-theme", () => {trendChart(); compareChart();});

element<HTMLFormElement>("rhythm-filter").onsubmit = event => {event.preventDefault(); void refresh().catch(report);};
filter.onchange = () => void refresh().catch(report);
select("rhythm-range").onchange = () => {datePreset(); void refresh().catch(report);};
from.onchange = to.onchange = () => {select("rhythm-range").value = "custom";};
element<HTMLButtonElement>("rhythm-export").onclick = async () => {
  try {download(await binary("/api/rhythms/csv" + applied), "BeatDance-" + filter.value + "-records.csv");}
  catch (error) {report(error);}
};
element<HTMLButtonElement>("motion-raw").onclick = async () => {
  if (!detail) return;
  try {download(await binary("/api/rhythms/" + detail.id + "/raw"), "BeatDance-" + detail.sport + "-motion-raw.csv");}
  catch (error) {report(error);}
};
element<HTMLButtonElement>("delete-record").onclick = async () => {
  if (!detail || !confirm("从运动画像中删除此记录？")) return;
  try {await request("/api/rhythms/delete", {id: detail.id}); await refresh();}
  catch (error) {report(error);}
};
element<HTMLFormElement>("classify-record").onsubmit = async event => {
  event.preventDefault();
  if (!detail) return;
  try {
    const id = detail.id, sport = select("classify-sport").value;
    await request("/api/rhythms/classify", {id, sport}); filter.value = sport; await refresh(id);
  } catch (error) {report(error);}
};
element<HTMLFormElement>("rhythm-import").onsubmit = async event => {
  event.preventDefault();
  const file = input("raw-csv").files?.[0], stamp = input("import-time").value;
  if (!file) return;
  try {
    if (file.size > 12_000_000) throw new Error("CSV 超过 12 MB。");
    const csv = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = reject; reader.readAsDataURL(file);
    });
    const sport = select("import-sport").value;
    const synthetic = input("import-synthetic").checked;
    const result = await request<{id: string}>("/api/rhythms/import", {csv, sport, synthetic,
      started: stamp ? new Date(stamp).toISOString() : null});
    input("raw-csv").value = "";
    filter.value = sport;
    await refresh(result.id);
    if (synthetic) report("已导入，可到素材编曲试听。");
    else if (!detail) await openRecord(result.id);
  } catch (error) {report(error);}
};

await ready;
datePreset();
filter.value = localStorage.getItem(scopedKey("sport")) === "running" ? "running" : "jump-rope";
const id = new URLSearchParams(location.search).get("id");
try {
  const initial = id ? await request<Detail>("/api/rhythms/" + id) : undefined;
  if (initial) {
    filter.value = initial.sport ?? "unclassified";
    const day = localDate(new Date(initial.started));
    if (day < from.value) from.value = day;
    if (day > to.value) to.value = day;
    select("rhythm-range").value = "custom";
  }
  await refresh(id ?? undefined);
} catch (error) {report(error);}
