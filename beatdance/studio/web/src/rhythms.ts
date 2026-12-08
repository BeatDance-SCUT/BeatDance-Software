import {binary, download, element, ready, request, scopedKey} from "./local.js";
import {sports, sportName, type Sport} from "./sport.js";
import {drawOverlay, effectiveAxis, trendMessage, trendOverlay, type OverlayPoint, type RhythmTrend} from "./personal-rhythm.js";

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
  baseline: Baseline;
  take_id: string | null; guidance: string | null;
  works: {id: string; title: string; revision: string; offset: number; duration: number}[];
}
interface Baseline {
  trend: RhythmTrend | null;
  rows: {day: string; frequency: number; variation: number}[];
  band: {low: number; median: number; high: number} | null;
  broadened: boolean;
  previous: {id: string; day: string} | null;
}
interface BaselineOverview {
  sport: Sport;
  status: "cold" | "warming" | "ready";
  total_count: number;
  included_count: number;
  excluded_count: number;
  eligible_count: number;
  cruise_median: number | null;
  band: {low: number; median: number; high: number} | null;
  recent_delta: number | null;
  prior_source: string;
  phases: Record<string, number | null>;
}
type Point = {x: number; y: number | null; run?: number};
const states: Record<string, string> = {active: "有效运动", pause: "主动暂停", gap: "设备断流", uncertain: "证据不足"};
const input = (id: string) => element<HTMLInputElement>(id);
const select = (id: string) => element<HTMLSelectElement>(id);
const filter = select("rhythm-sport");
const from = input("rhythm-from"), to = input("rhythm-to");
const range = select("rhythm-range");
const filters = element<HTMLFormElement>("rhythm-filter");
const sportTabs = [...document.querySelectorAll<HTMLButtonElement>("[data-filter-sport]")];
const rangeTabs = [...document.querySelectorAll<HTMLButtonElement>("[data-filter-range]")];
const metric = select("trend-metric");
const trend = element<HTMLCanvasElement>("rhythm-trend");
const comparison = element<HTMLCanvasElement>("comparison-chart");
const compare = select("motion-compare");
const alignment = select("motion-align");
const overlay = select("portrait-overlay");
const status = element("rhythm-status");
let rows: Row[] = [];
let detail: Detail | undefined, other: Detail | undefined, baseline: Baseline | undefined;
let applied = "", queryNumber = 0, selectionNumber = 0, compareNumber = 0;
let trendWindow: [number, number] = [0, 1];
let selected: [number, number] | undefined;
let dragStart: number | undefined;
let brushEnd: number | undefined;
let focusedRecord: Row | undefined;

const report = (error: unknown) => {
  status.classList.remove("portrait-announcement");
  status.textContent = error instanceof Error ? error.message : String(error);
};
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
  const days = Number(range.value);
  if (!days) return;
  const today = new Date();
  to.value = localDate(today);
  today.setDate(today.getDate() - days + 1);
  from.value = localDate(today);
}

function syncFilters() {
  element("portrait-hero").dataset.sport = filter.value;
  for (const tab of sportTabs) tab.setAttribute("aria-pressed", String(tab.dataset.filterSport === filter.value));
  for (const tab of rangeTabs) tab.setAttribute("aria-pressed", String(tab.dataset.filterRange === range.value));
  element("rhythm-dates").hidden = range.value !== "custom";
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
function card(index: number, title: string, value: string, definition: string, count: number, unit = "") {
  const node = document.createElement("details");
  node.className = "panel rhythm-card";
  node.style.setProperty("--card-index", String(index));
  const summary = document.createElement("summary");
  const heading = document.createElement("span");
  const output = document.createElement("strong");
  heading.textContent = title; output.textContent = value;
  if (unit) {
    const label = document.createElement("small");
    label.textContent = unit;
    output.append(label);
  }
  const print = document.createElement("span");
  print.className = "metric-print";
  print.setAttribute("aria-hidden", "true");
  print.append(...Array.from({length: 5}, () => document.createElement("i")));
  summary.append(heading, output, print);
  const note = document.createElement("p");
  note.textContent = definition + " · " + count + " 条记录";
  node.append(summary, note);
  return node;
}
function summary(sport: Filter) {
  const recognized = sport === "jump-rope" || sport === "running";
  const included = recognized ? rows.filter(row => row.count > 0).length : rows.length;
  const active = rows.filter(row => row.effective > 0);
  const cards = [card(0, "运动次数", String(included), "每条有确认动作的独立运动记录计一次", included, "次"),
    card(1, "有效时长", shown(rows.reduce((sum, row) => sum + (row.effective ?? 0), 0)),
      "累加各连续段内有效动作间隔", active.length, "秒")];
  if (recognized) {
    const usable = rows.filter(row => row.frequency != null);
    cards.push(card(2, sports[sport].count, String(rows.reduce((sum, row) => sum + (row.count ?? 0), 0)),
      "确认的" + (sport === "running" ? "落脚" : "跳跃") + "次数", rows.filter(row => row.count > 0).length),
      card(3, "典型频率", shown(middle(usable.map(row => row.frequency!))),
        "纳入记录的典型频率中位数。单次值为 60 ÷ 有效间隔中位数", usable.length, sports[sport].unit));
  }
  element("rhythm-summary").replaceChildren(...(sport === "unclassified" ? cards.slice(0, 1) : cards));
}

const plotPadding = {left: 47, right: 20, top: 31, bottom: 30};
function chart(canvas: HTMLCanvasElement, series: Point[][], domain: [number, number],
               xlabel: (x: number) => string, unit: string, band?: Baseline["band"], reference: OverlayPoint[] = []) {
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = devicePixelRatio || 1;
  const w = Math.round(width * scale), h = Math.round(height * scale);
  if (canvas.width !== w || canvas.height !== h) {canvas.width = w; canvas.height = h;}
  const context = canvas.getContext("2d")!;
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.lineWidth = 1;
  context.setLineDash([]);
  context.clearRect(0, 0, width, height);
  const style = getComputedStyle(canvas);
  const color = (key: string) => style.getPropertyValue(key).trim();
  const colors = [color("--accent"), color("--melody")];
  const [lo, hi] = domain;
  const {left, top} = plotPadding;
  const right = width - plotPadding.right, bottom = height - plotPadding.bottom;
  const x = (value: number) => left + (value - lo) / Math.max(.001, hi - lo) * (right - left);
  const maximum = curveMaximum(series, band, reference);
  const y = (value: number) => bottom - value / (maximum * 1.1) * (bottom - top);
  context.font = "11px Consolas, 'Microsoft YaHei UI', monospace";
  context.fillStyle = color("--muted");
  context.fillText(unit, left, 17);
  if (band) {
    context.fillStyle = color("--tint");
    context.fillRect(left, y(band.high), right - left, y(band.low) - y(band.high));
    context.setLineDash([5, 4]);
    context.strokeStyle = colors[1];
    context.beginPath(); context.moveTo(left, y(band.median)); context.lineTo(right, y(band.median)); context.stroke();
    context.setLineDash([]);
  }
  const ticks = width < 430 ? 3 : 4;
  for (let i = 0; i <= ticks; i++) {
    const val = maximum * i / ticks;
    const offset = y(val);
    context.strokeStyle = color("--line");
    context.beginPath(); context.moveTo(left, offset); context.lineTo(right, offset); context.stroke();
    context.fillStyle = color("--muted");
    context.fillText(shown(val, maximum < 10 ? 1 : 0), 9, offset + 4);
    const at = lo + (hi - lo) * i / ticks;
    context.textAlign = i === 0 ? "left" : i === ticks ? "right" : "center";
    context.fillText(xlabel(at), x(at), height - 9);
    context.textAlign = "left";
  }
  const isTrend = canvas === trend;
  if (isTrend && dragStart !== undefined && brushEnd !== undefined) {
    const first = left + (right - left) * Math.min(dragStart, brushEnd);
    const last = left + (right - left) * Math.max(dragStart, brushEnd);
    context.fillStyle = color("--tint");
    context.fillRect(first, top, last - first, bottom - top);
    context.strokeStyle = color("--accent");
    context.setLineDash([3, 4]);
    context.strokeRect(first, top, last - first, bottom - top);
    context.setLineDash([]);
  }
  const selectedX = isTrend && focusedRecord ? x(dayNumber(focusedRecord.day)) : undefined;
  if (selectedX !== undefined) {
    context.strokeStyle = color("--tint-line");
    context.lineWidth = 1;
    context.beginPath(); context.moveTo(selectedX, top); context.lineTo(selectedX, bottom); context.stroke();
  }
  drawOverlay(context, reference, x, y, overlay.value === "cohort" ? color("--warm") : color("--tint-line"), color("--tint"));
  series.forEach((points, index) => {
    context.strokeStyle = context.fillStyle = colors[index % colors.length];
    context.lineWidth = 2.2;
    context.lineJoin = context.lineCap = "round";
    context.setLineDash(index === 1 ? [4, 3] : []);
    let previous: Point | undefined;
    context.beginPath();
    for (const point of points) {
      if (point.y === null) {previous = undefined; continue;}
      if (previous?.y == null || previous.run !== point.run) context.moveTo(x(point.x), y(point.y));
      else context.lineTo(x(point.x), y(point.y));
      previous = point;
    }
    context.stroke();
    context.setLineDash([]);
    if (!isTrend && points.length > 80) return;
    for (const point of points) {
      if (point.y === null) continue;
      const px = x(point.x), py = y(point.y);
      if (index === 1) {context.fillRect(px - 2, py - 2, 4, 4); continue;}
      context.beginPath(); context.arc(px, py, selectedX === px ? 6 : isTrend ? 3.6 : 2.3, 0, 2 * Math.PI);
      context.fill();
      context.save();
      context.lineWidth = 1.5;
      context.strokeStyle = color("--panel");
      context.stroke();
      context.restore();
    }
  });
}
function curveMaximum(series: Point[][], band: Baseline["band"] | undefined, reference: OverlayPoint[]) {
  return Math.max(1, band?.high ?? 0, ...series.flat().map(point => point.y ?? 0),
    ...reference.map(point => point.high ?? point.rate ?? 0));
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

async function refresh(keepId?: string, against?: string, at?: number, until?: number) {
  const serial = ++queryNumber;
  ++selectionNumber; ++compareNumber;
  detail = other = baseline = undefined;
  focusedRecord = undefined;
  dragStart = brushEnd = undefined;
  element("trend-flag").hidden = element("comparison-flag").hidden = true;
  element("record-detail").hidden = element("compare-panel").hidden = true;
  element("portrait-empty").hidden = true;
  syncFilters();
  const sport = filter.value as Filter;
  const params = new URLSearchParams({sport, from: from.value, to: to.value, tz: String(-new Date().getTimezoneOffset())});
  applied = "?" + params;
  element<HTMLButtonElement>("rhythm-export").disabled = true;
  element("trend-panel").hidden = true;
  element("rhythm-summary").replaceChildren();
  filters.setAttribute("aria-busy", "true");
  report("正在读取运动记录。");
  const results = await request<Row[]>("/api/rhythms" + applied).finally(() => {
    if (serial === queryNumber) filters.removeAttribute("aria-busy");
  });
  if (serial !== queryNumber) return;
  rows = results;
  const start = dayNumber(params.get("from")!);
  trendWindow = [start, Math.max(start + 1, dayNumber(params.get("to")!))];
  element<HTMLButtonElement>("rhythm-export").disabled = false;
  const isSport = sport === "jump-rope" || sport === "running";
  element("trend-panel").hidden = !isSport || !rows.length;
  void loadOverview(isSport ? sport : undefined, serial);
  element("portrait-empty").hidden = !!rows.length;
  document.querySelector<HTMLButtonElement>("#widen-range")!.hidden = range.value === "30";
  element("rhythm-date-caption").textContent = (params.get("from") ?? "") + "  →  " + (params.get("to") ?? "");
  const begin = element<HTMLAnchorElement>("new-motion");
  begin.href = isSport ? "/live?sport=" + sport : "/live";
  begin.textContent = isSport ? "开始" + sports[sport].name : "开始运动";
  if (isSport) localStorage.setItem(scopedKey("sport"), sport);
  element<HTMLAnchorElement>("portrait-records").href = "/records?" + new URLSearchParams({sport: isSport ? sport : "any", range: "custom", from: from.value, to: to.value});
  summary(sport); trendChart();
  status.classList.toggle("portrait-announcement", !rows.length);
  status.textContent = rows.length ? "" : "这个日期范围内没有符合条件的记录。";
  if (keepId) await navigateRecord(keepId, against, at, until);
  else history.replaceState(null, "", "/rhythms" + applied);
}

async function loadOverview(sport: Sport | undefined, serial: number) {
  const card = element("baseline-overview");
  if (!sport) {card.hidden = true; return;}
  try {
    const data = await request<BaselineOverview>("/api/rhythms/overview?sport=" + sport);
    if (serial !== queryNumber) return;
    const unit = sports[sport].unit;
    const statusLabels = {cold: "冷启动中（0/3）", warming: `样本积累中（${data.eligible_count}/3）`, ready: "个人基线已就绪"};
    const sourceLabels: Record<string, string> = {
      "running-default": "默认先验", "jumprope-default": "默认先验",
      "cohort": "人群先验", "personal-plus-default": "个人 + 默认融合", "personal-plus-cohort": "个人 + 人群融合",
    };
    element("overview-status-badge").textContent = `${statusLabels[data.status]} · ${sourceLabels[data.prior_source] ?? data.prior_source}`;
    const items: [string, string, string][] = [
      ["当前巡航基线", data.cruise_median == null ? "—" : shown(data.cruise_median), unit],
      ["中间 50% 区间", data.band ? `${shown(data.band.low)}–${shown(data.band.high)}` : "—", unit],
      ["纳入基线记录", `${data.eligible_count}/${data.total_count}`, "轮"],
      ["近期趋势变化", data.recent_delta == null ? "—" : signed(data.recent_delta), unit],
    ];
    element("overview-readouts").replaceChildren(...items.map(([title, value, suffixText]) => {
      const box = document.createElement("div");
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      const small = document.createElement("small");
      dt.textContent = title;
      dd.textContent = value;
      if (value !== "—") {small.textContent = suffixText; dd.append(small);}
      box.append(dt, dd);
      return box;
    }));
    const startVal = data.phases.start == null ? "—" : `${shown(data.phases.start)} ${unit}`;
    element("overview-note").textContent = `起动参考 ${startVal} · 已排除 ${data.excluded_count} 轮未纳入记录（可在单次复盘页随时调整）`;
    card.hidden = false;
  } catch {
    card.hidden = true;
  }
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
    const bar = document.createElement("span");
    const number = document.createElement("span");
    const digits = field === "dt" ? 2 : 0;
    title.textContent = shown(min + i * width, digits) + "–" + shown(min + (i + 1) * width, digits)
      + (field === "dt" ? " 秒" : " 步/分");
    bar.className = "histogram-bar";
    bar.style.setProperty("--amount", String(count / largest));
    bar.style.setProperty("--row-index", String(i));
    bar.setAttribute("aria-hidden", "true");
    number.textContent = String(count);
    row.append(title, bar, number); target.append(row);
  });
}
function reviewLink(record: Detail, interval?: [number, number], text?: string) {
  const link = document.createElement("a");
  const query = new URLSearchParams({id: record.id, back: location.pathname + location.search});
  if (interval) {
    query.set("t", interval[0].toFixed(3));
    query.set("end", interval[1].toFixed(3));
  }
  link.href = "/review?" + query;
  link.className = "movement-link";
  link.textContent = text ?? (interval ? "复盘这一段 ↗" : "打开这次运动 ↗");
  return link;
}
function related(detail: Detail, interval?: [number, number], target = "motion-works") {
  if (target === "motion-works") {
    element("motion-guidance").replaceChildren(reviewLink(detail, interval));
  }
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
  const state = new URLSearchParams(location.search);
  state.set("t", segment[0].toFixed(3));
  state.set("end", segment[1].toFixed(3));
  history.replaceState(null, "", "/rhythms?" + state);
  element("motion-timeline").querySelectorAll("button").forEach(node => {
    node.setAttribute("aria-pressed", String(node.dataset.start === String(segment[0])
      && node.dataset.end === String(segment[1])));
  });
  element("segment-detail").textContent = shown(segment[0], 2) + "–" + shown(segment[1], 2) + " 秒 · " + states[segment[2]];
  related(detail, selected);
  compareChart();
}
function openDetail(record: Detail) {
  detail = record;
  selected = undefined;
  element("record-detail").hidden = false;
  element("record-detail").dataset.entering = "true";
  element("classify-record").hidden = record.sport != null;
  element("record-title").textContent = sportName(record.sport) + " · " + new Date(record.started).toLocaleString();
  const data = record.metrics;
  element("record-metrics").hidden = !data;
  element("record-evidence").textContent = data
    ? record.wear + " · " + record.detector + " · 总时长 " + shown(data.duration) + " 秒 · 有效 "
      + shown(data.effective) + " 秒 · " + data.interval_count + " 个有效间隔 · 覆盖 " + shown(data.coverage * 100, 0)
      + "% " + (data.interval_count ? "" : "· 资料不足，缺少连续有效动作")
    : "请确认运动类型。确认后可按项目回看有效间隔。";
  if (!data) {
    related(record);
    return;
  }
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
    node.setAttribute("aria-pressed", "false");
    node.dataset.start = String(segment[0]); node.dataset.end = String(segment[1]);
    return node;
  }));
  table("motion-segments", ["区间（秒）", "类型"], data.timeline.map(segment => [
    button(shown(segment[0], 2) + "–" + shown(segment[1], 2), () => showSegment(segment)), states[segment[2]]]));
  element<HTMLButtonElement>("motion-raw").disabled = !record.capture;
  related(record);
}

async function openRecord(id: string, against?: string, at?: number, until?: number) {
  const serial = ++selectionNumber;
  ++compareNumber;
  detail = other = baseline = undefined;
  element("compare-panel").hidden = true;
  element("comparison-flag").hidden = true;
  const record = await request<Detail>("/api/rhythms/" + id);
  if (serial !== selectionNumber) return;
  const state = new URLSearchParams(applied);
  state.set("id", record.id);
  if (against) state.set("compare", against);
  if (at != null && Number.isFinite(at)) state.set("t", String(at));
  if (until != null && Number.isFinite(until)) state.set("end", String(until));
  history.replaceState(null, "", "/rhythms?" + state);
  openDetail(record);
  if (!record.sport || !record.metrics) return;
  const candidates = rows.filter(row => row.id !== id && row.sport === record.sport);
  element("compare-panel").hidden = false;
  element("compare-panel").dataset.entering = "true";
  const result = record.baseline;
  baseline = result;
  overlay.options[2].hidden = !result.trend?.cohort;
  overlay.options[1].disabled = !result.trend?.history_count;
  element("portrait-overlay-label").hidden = !result.trend?.history_count && !result.trend?.cohort;
  if (overlay.selectedOptions[0]?.hidden || overlay.selectedOptions[0]?.disabled) overlay.value = "off";
  const previous = result.previous;
  compare.replaceChildren(new Option("单次曲线", ""), new Option("近期个人基准", "baseline"),
    ...(previous ? [new Option("上一次 · " + previous.day, previous.id)] : []),
    ...candidates.filter(row => row.id !== previous?.id).map(row => new Option("自选 · " + row.day, row.id)));
  if (against && against !== "baseline" && ![...compare.options].some(option => option.value === against)) {
    compare.add(new Option("书签中的参照", against));
  }
  compare.value = against ?? "";
  if (at != null) {
    const part = record.metrics.timeline.find(([start, end]) => start <= at && at <= end);
    if (until != null && Number.isFinite(at) && Number.isFinite(until) && until > at) {
      showSegment([Math.max(0, at), Math.min(record.metrics.duration, until), part?.[2] ?? "uncertain"]);
    } else if (part) showSegment(part);
  }
  await updateComparison();
}
async function navigateRecord(id: string, against?: string, at?: number, until?: number) {
  await openRecord(id, against, at, until);
  if (detail?.id !== id) return;
  const target = element(against ? "compare-panel" : "record-detail");
  if (!target.hidden) {
    const reduced = document.documentElement.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({behavior: reduced ? "instant" : "smooth", block: "start"});
  }
}
async function updateComparison() {
  const serial = ++compareNumber;
  const current = detail;
  const compareId = compare.value;
  const record = compareId && compareId !== "baseline" ? await request<Detail>("/api/rhythms/" + compareId) : undefined;
  if (serial !== compareNumber || current !== detail) return;
  other = record?.sport === current?.sport ? record : undefined;
  const state = new URLSearchParams(location.search);
  if (compareId) state.set("compare", compareId);
  else state.delete("compare");
  history.replaceState(null, "", "/rhythms?" + state);
  compareChart();
}
function comparisonData(main: Metrics, match?: Metrics | null) {
  const relative = alignment.value === "relative";
  const width = Math.max(.001, main.duration, match?.duration ?? 0);
  const span = relative ? 100 : width;
  const points = (m: Metrics) => {
    const axis = effectiveAxis(m.intervals);
    return m.intervals.map(interval => ({
      x: relative ? 100 * axis.progress(interval.end) : interval.end,
      y: interval.rate, run: interval.run,
    }));
  };
  const series = [points(main), ...(match ? [points(match)] : [])];
  const band = compare.value === "baseline" ? baseline?.band : null;
  const reference = overlay.value === "off" ? []
    : trendOverlay(baseline?.trend, overlay.value === "cohort" ? "cohort" : "personal", relative);
  return {relative, span, series, band, reference};
}

function compareChart() {
  if (!comparison.isConnected || !detail?.metrics || !detail.sport || element("compare-panel").hidden) return;
  const main = detail.metrics, match = other?.metrics;
  const {relative, span, series, band, reference} = comparisonData(main, match);
  chart(comparison, series, [0, span], x => shown(x, relative ? 0 : 1) + (relative ? "%" : " 秒"),
    sports[detail.sport].unit, band, reference);
  const speed = select("compare-speed").value;
  const a = main.intervals, b = match?.intervals ?? [];
  const mainAxis = effectiveAxis(a);
  const values = (side: Interval[], peer: Interval[], data: Metrics) => {
    const lo = Math.min(...peer.map(item => item.rate)) * .98;
    const hi = Math.max(...peer.map(item => item.rate)) * 1.02;
    const axis = effectiveAxis(data.intervals);
    const window = selected && relative && data !== main
      ? selected.map(time => axis.at(mainAxis.progress(time)) ?? 0) : selected;
    return side.filter(interval => {
      if (speed === "all") return true;
      if (speed === "segment") {
        return window != null && interval.start >= window[0] && interval.end <= window[1];
      }
      return interval.rate >= lo && interval.rate <= hi;
    }).map(item => item.dt);
  };
  const m = match ? dispersion(values(a, b, main)) : main.variation;
  const n = match ? dispersion(values(b, a, match)) : null;
  const delta = (a: number | null, b: number | null) => a != null && b != null ? a - b : null;
  const base = element("baseline-note");
  base.hidden = compare.value !== "baseline";
  element("portrait-trend-note").textContent = trendMessage(baseline?.trend);
  base.textContent = baseline?.band
    ? "个人基准 " + shown(baseline.band.low) + "–" + shown(baseline.band.high) + " " + sports[detail.sport].unit
      + " · " + baseline.rows.length + " 条 · " + baseline.rows.map(row => row.day).join("、")
      + (baseline.broadened ? "。同佩戴样本不足，已纳入其他佩戴配置。" : "。")
    : "个人基准资料不足。已有 " + (baseline?.rows.length ?? 0) + " 条可比较记录，至少需要 3 条。";
  const useDelta = Boolean(match || band);
  const unit = sports[detail.sport].unit;
  const readouts = [
    ["典型频率", useDelta ? signed(delta(main.frequency, match?.frequency ?? band?.median ?? null)) : shown(main.frequency), unit],
    ["有效时长", match ? signed(main.effective - match.effective) : shown(main.effective), "秒"],
    ["间隔波动率", match ? signed(delta(m, n)) : shown(m), match ? "个百分点" : "%"],
  ];
  element("comparison-delta").textContent = match
    ? "相对 " + new Date(other!.started).toLocaleDateString() + " 的变化"
      + (m == null || n == null ? "。每侧至少需要 3 个符合条件的间隔，才会显示波动率差值。" : "")
    : band ? "典型频率相对个人基准中位数的变化" : "所选记录的节奏";
  element("compare-readouts").replaceChildren(...readouts.map(([title, value, unit]) => {
    const item = document.createElement("div");
    const heading = document.createElement("dt");
    const number = document.createElement("dd");
    const suffix = document.createElement("small");
    heading.textContent = title; number.textContent = value;
    if (value !== "—") {suffix.textContent = unit; number.append(suffix);}
    item.append(heading, number);
    return item;
  }));
  const legend = element("comparison-legend");
  legend.replaceChildren(button("当前 · " + new Date(detail.started).toLocaleDateString(), () => {
    element("record-detail").scrollIntoView();
  }));
  const sources = element("comparison-link");
  sources.replaceChildren(reviewLink(detail, selected, "打开本次运动 ↗"));
  if (other && match) {
    const id = other.id, mainId = detail.id;
    legend.append(button("参照 · " + new Date(other.started).toLocaleDateString(), () => void openRecord(id, mainId).catch(report)));
    sources.append(reviewLink(other, undefined, "打开参照运动与音乐 ↗"));
  }
  table("comparison-table", ["指标", "当前", match ? "参照" : "个人基准", "差值"],
    [["典型频率", shown(main.frequency), shown(match?.frequency ?? band?.median), signed(delta(main.frequency, match?.frequency ?? band?.median ?? null))],
      ["有效时长（秒）", shown(main.effective), shown(match?.effective), signed(delta(main.effective, match?.effective ?? null))],
      ["波动率（%）", shown(m), shown(n), signed(delta(m, n))],
      ["有效间隔数", String(main.interval_count), match ? String(match.interval_count) : "—", "—"]]);
}

function timelinePoint(canvas: HTMLCanvasElement, event: PointerEvent | MouseEvent) {
  const box = canvas.getBoundingClientRect();
  const usable = box.width - plotPadding.left - plotPadding.right;
  return Math.max(0, Math.min(1, (event.clientX - box.left - plotPadding.left) / usable));
}
function flag(canvas: HTMLCanvasElement, name: string, position: number, label: string) {
  const node = element(name);
  const width = canvas.getBoundingClientRect().width;
  const at = plotPadding.left + position * (width - plotPadding.left - plotPadding.right);
  node.textContent = label;
  node.hidden = false;
  const half = Math.min(width / 2, node.offsetWidth / 2 + 7);
  node.style.setProperty("--flag-left", Math.max(half, Math.min(width - half, at)) + "px");
}
const trendDay = (position: number) => trendWindow[0] + (trendWindow[1] - trendWindow[0]) * position;
const isoDay = (value: number) => new Date(value * 86_400_000).toISOString().slice(0, 10);
function pointAt(position: number) {
  const target = trendDay(position);
  return rows.reduce((best, row) => Math.abs(dayNumber(row.day) - target) < Math.abs(dayNumber(best.day) - target) ? row : best);
}
function previewRecord(row: Row) {
  focusedRecord = row;
  const field = metric.value as Metric;
  const sport = filter.value as Sport;
  const rate = row[field];
  flag(trend, "trend-flag", (dayNumber(row.day) - trendWindow[0]) / (trendWindow[1] - trendWindow[0]),
    row.day + " · " + (rate == null ? "资料不足" : shown(rate) + (field === "variation" ? " %" : " " + sports[sport].unit)));
  trendChart();
}
function clearTrend() {
  focusedRecord = undefined;
  dragStart = brushEnd = undefined;
  element("trend-flag").hidden = true;
  trendChart();
}
trend.onpointerdown = event => {
  if (!rows.length || event.button !== 0) return;
  dragStart = brushEnd = timelinePoint(trend, event);
  trend.setPointerCapture(event.pointerId);
};
trend.onpointermove = event => {
  if (!rows.length || element("trend-panel").hidden) return;
  const at = timelinePoint(trend, event);
  if (dragStart !== undefined) {
    brushEnd = at;
    flag(trend, "trend-flag", at, isoDay(trendDay(Math.min(dragStart, at))) + " → " + isoDay(trendDay(Math.max(dragStart, at))));
    trendChart();
  } else {
    const row = pointAt(at);
    if (focusedRecord !== row) previewRecord(row);
  }
};
trend.onpointerleave = () => {if (dragStart === undefined) clearTrend();};
trend.onpointercancel = clearTrend;
trend.onblur = clearTrend;
trend.onpointerup = event => {
  if (!rows.length || dragStart === undefined) return;
  const end = timelinePoint(trend, event), start = dragStart ?? end;
  const span = trendWindow[1] - trendWindow[0];
  const a = trendDay(Math.min(start, end)), b = trendDay(Math.max(start, end));
  const picked = rows.filter(row => dayNumber(row.day) >= a - .04 * span && dayNumber(row.day) <= b + .04 * span);
  clearTrend();
  if (Math.abs(start - end) > .025 && picked.length > 1) void navigateRecord(picked[0].id, picked.at(-1)!.id).catch(report);
  else void navigateRecord(pointAt(end).id).catch(report);
};
trend.onkeydown = event => {
  if (!rows.length) return;
  if (event.key === "Escape") {clearTrend(); return;}
  if (event.key === "Enter") {void navigateRecord((focusedRecord ?? rows[0]).id).catch(report); return;}
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  event.preventDefault();
  const index = focusedRecord ? rows.indexOf(focusedRecord) + (event.key === "ArrowLeft" ? 1 : -1) : 0;
  previewRecord(rows[Math.max(0, Math.min(rows.length - 1, index))]);
};
function comparisonPoint(event: MouseEvent) {
  if (!detail?.metrics) return;
  const position = timelinePoint(comparison, event);
  const box = comparison.getBoundingClientRect();
  const {relative, span, series, band, reference} = comparisonData(detail.metrics, other?.metrics);
  const maximum = curveMaximum(series, band, reference);
  const candidates = [detail, other].flatMap(record => {
    const data = record?.metrics;
    if (!record || !data) return [];
    const at = relative ? effectiveAxis(data.intervals).at(position) : position * span;
    if (at === undefined) return [];
    const interval = data.intervals.find(item => item.start - 1e-8 <= at && item.end + 1e-8 >= at);
    if (!interval) return [];
    const floor = box.height - plotPadding.bottom;
    const plottedY = floor - interval.rate / (maximum * 1.1) * (floor - plotPadding.top);
    return [{record, interval, distance: Math.abs(event.clientY - box.top - plottedY)}];
  }).sort((a, b) => a.distance - b.distance);
  return candidates[0];
}
comparison.onpointermove = event => {
  if (event.pointerType === "touch") return;
  const chosen = comparisonPoint(event);
  if (!chosen || !chosen.record.sport) {element("comparison-flag").hidden = true; return;}
  flag(comparison, "comparison-flag", timelinePoint(comparison, event),
    (chosen.record === detail ? "当前 · " : "参照 · ") + shown(chosen.interval.rate)
    + " " + sports[chosen.record.sport].unit + " · " + shown(chosen.interval.start, 2) + " 秒");
};
comparison.onpointerleave = () => {element("comparison-flag").hidden = true;};
comparison.onclick = event => {
  const chosen = comparisonPoint(event);
  if (!chosen) return;
  const {record, interval} = chosen;
  if (record === detail) showSegment([interval.start, interval.end, "active"]);
  related(record, [interval.start, interval.end], "comparison-link");
};
compare.onchange = () => void updateComparison().catch(report);
alignment.onchange = overlay.onchange = select("compare-speed").onchange = compareChart;
select("histogram-metric").onchange = () => {if (detail?.metrics) histogram(detail.metrics);};
metric.onchange = () => {if (focusedRecord) previewRecord(focusedRecord); else trendChart();};
new ResizeObserver(trendChart).observe(trend);
new ResizeObserver(compareChart).observe(comparison);
window.addEventListener("studio-theme", () => {trendChart(); compareChart();});

filters.onsubmit = event => {event.preventDefault(); void refresh().catch(report);};
for (const tab of sportTabs) tab.onclick = () => {
  if (filter.value === tab.dataset.filterSport || !filters.reportValidity()) return;
  filter.value = tab.dataset.filterSport!;
  void refresh().catch(report);
};
function changeRange(value: string) {
  range.value = value;
  syncFilters();
  if (value === "custom") {from.focus(); return;}
  datePreset();
  void refresh().catch(report);
}
for (const tab of rangeTabs) tab.onclick = () => changeRange(tab.dataset.filterRange!);
element<HTMLButtonElement>("widen-range").onclick = () => changeRange("30");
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
await ready;
datePreset();
filter.value = localStorage.getItem(scopedKey("sport")) === "running" ? "running" : "jump-rope";
const initialQuery = new URLSearchParams(location.search);
const id = initialQuery.get("id");
const initialSport = initialQuery.get("sport");
if (initialSport === "running" || initialSport === "jump-rope") filter.value = initialSport;
const savedFrom = initialQuery.get("from"), savedTo = initialQuery.get("to");
if (savedFrom && savedTo) {from.value = savedFrom; to.value = savedTo; range.value = "custom";}
try {
  const initial = id ? await request<Detail>("/api/rhythms/" + id) : undefined;
  if (initial) {
    filter.value = initial.sport ?? "unclassified";
    const day = localDate(new Date(initial.started));
    if (day < from.value) from.value = day;
    if (day > to.value) to.value = day;
    range.value = "custom";
  }
  await refresh(id ?? undefined, initialQuery.get("compare") ?? undefined,
    initialQuery.has("t") ? Number(initialQuery.get("t")) : undefined,
    initialQuery.has("end") ? Number(initialQuery.get("end")) : undefined);
} catch (error) {report(error);}
