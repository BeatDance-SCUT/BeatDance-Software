import {type DrumNote} from "./audio.js";
import {element, request, scopedKey} from "./local.js";

interface Calibration {
  low: number;
  high: number;
  fixed: boolean;
}
interface Settings {
  preset: string;
  wear: string;
  sensitivity: number;
  calibration: Calibration | null;
}
interface Profile {id: string; name: string; head: number; parent: number | null; settings: Settings}
interface ProfileVersion {version: number; settings: Settings}
interface CalibrationGroup {profile_id: string; kind: string; cycles: number; wear?: string; gyro?: number; spm?: number}
interface Profiles {
  profiles: Profile[];
  presets: Record<string, string>;
  patterns: Record<string, [DrumNote["track"], number, number][][]>;
  history: ProfileVersion[];
}

export interface InstrumentStatus {
  controller: boolean;
  owner: string | null;
  id: string | null;
  instrument: ({profile: string; profile_version: number | null} & Settings) | null;
  calibrating: CalibrationGroup | null;
  calibrated: CalibrationGroup[];
}

export class Instrument {
  private profiles?: Profiles;
  private status?: InstrumentStatus;
  private select = element<HTMLSelectElement>("profile-select");
  private preset = element<HTMLSelectElement>("preset-select");
  private history = element<HTMLSelectElement>("profile-history");
  private wear = element<HTMLInputElement>("wear");
  private sensitivity = element<HTMLInputElement>("sensitivity");
  private change = 0;

  constructor(
    private live: (action: string, data?: object) => Promise<void>,
    private audition: (notes: DrumNote[], brightness: number) => Promise<void>,
    private notify: (error: unknown) => void,
  ) {
    const use = (action: () => Promise<unknown>) => () => void action().catch(this.notify);
    this.select.onchange = use(async () => {
      localStorage.setItem(scopedKey("profile"), this.select.value);
      await this.load(this.select.value);
    });
    element<HTMLFormElement>("profile-create").onsubmit = event => {
      event.preventDefault();
      use(async () => {
        const input = element<HTMLInputElement>("profile-name");
        const result = await request<{id: string}>("/api/profiles/create", {name: input.value.trim()});
        input.value = "";
        localStorage.setItem(scopedKey("profile"), result.id);
        await this.load(result.id);
        this.notify("档案已建立。");
      })();
    };
    const on = (id: string, action: () => Promise<unknown>) => {
      element<HTMLButtonElement>(id).onclick = use(action);
    };
    on("profile-save", () => this.save("save", this.settings()));
    on("profile-undo", () => this.save("undo", {}));
    on("profile-copy", () => this.save("save", {copy_version: Number(this.history.value)}));
    on("calibration-reset", () => this.save("save", {reset_calibration: true}));
    on("handoff", async () => {
      await this.live("handoff");
      localStorage.removeItem(scopedKey("profile"));
      await this.load("");
      this.notify("腕带已释放。下一位演奏者可选择档案并重新认领。");
    });
    on("tone-light", () => this.preview(.08));
    on("tone-bright", () => this.preview(.92));
    on("calibration-light", () => this.live("calibrate-start", {profile_id: this.select.value, kind: "light", wear: this.wear.value}));
    on("calibration-strong", () => this.live("calibrate-start", {profile_id: this.select.value, kind: "strong", wear: this.wear.value}));
    on("calibration-cancel", () => this.live("calibrate-cancel", {profile_id: this.select.value}));
    on("calibration-stop", () => this.live("calibrate-stop", {profile_id: this.select.value}));
    on("calibration-save", async () => {
      await this.live("calibrate-save", this.profilePayload(this.settings()));
      await this.load(this.select.value);
      this.notify("校准已保存为新版本。");
    });
  }

  selection() {
    return {profile_id: this.select.value || null, preset: this.preset.value || "minimal-duo-v1"};
  }

  private settings() {
    if (!this.wear.reportValidity() || !this.sensitivity.reportValidity()) throw new Error("请检查佩戴配置和灵敏度。");
    return {wear: this.wear.value, preset: this.preset.value, sensitivity: this.sensitivity.valueAsNumber};
  }

  private current() {
    return this.profiles?.profiles.find(profile => profile.id === this.select.value);
  }

  private profilePayload(body: object) {
    const current = this.current();
    if (!current) throw new Error("请先选择个人档案。");
    return {id: current.id, profile_id: current.id, parent: current.head, ...body};
  }

  private async save(action: string, body: object) {
    await request("/api/profiles/" + action, this.profilePayload(body));
    await this.load(this.select.value);
    this.notify("档案偏好已更新。");
  }

  private preview(brightness: number) {
    const pattern = this.profiles?.patterns[this.preset.value]?.[0];
    const notes = pattern?.map(([track, velocity, offset_beats]) => ({track, velocity, offset_beats}));
    return this.audition(notes ?? [], brightness);
  }

  async load(key = localStorage.getItem(scopedKey("profile")) ?? "") {
    const version = ++this.change;
    const data = await request<Profiles>("/api/profiles" + (key ? "?id=" + encodeURIComponent(key) : ""))
      .catch(error => {
        if (!key) throw error;
        localStorage.removeItem(scopedKey("profile"));
        return request<Profiles>("/api/profiles");
      });
    if (version !== this.change) return;
    this.profiles = data;
    this.select.replaceChildren(new Option("访客", ""),
      ...data.profiles.map(profile => new Option(profile.name, profile.id)));
    this.select.value = data.profiles.some(profile => profile.id === key) ? key : "";
    this.preset.replaceChildren(...Object.entries(data.presets).map(([key, name]) => new Option(name, key)));
    this.history.replaceChildren(...data.history.map(row => new Option("v" + row.version + " · " + row.settings.wear, String(row.version))));
    const profile = this.current();
    this.preset.value = profile?.settings.preset ?? "minimal-duo-v1";
    this.wear.value = profile?.settings.wear ?? "默认佩戴";
    this.sensitivity.value = String(profile?.settings.sensitivity ?? 1);
    if (this.status) this.update(this.status);
  }

  update(status: InstrumentStatus) {
    this.status = status;
    const active = status.instrument;
    const profile = this.current();
    const own = !!status.controller && !status.id;
    const editable = own && !!profile;
    const calibrating = status.calibrating;
    const relevant = calibrating?.profile_id === profile?.id ? calibrating : null;
    const groups = status.calibrated.filter(group => group.profile_id === profile?.id && group.wear === this.wear.value.trim());
    this.select.disabled = !!active || !!calibrating;
    this.preset.disabled = !own;
    this.history.disabled = this.wear.disabled = this.sensitivity.disabled = !editable || !!calibrating;
    const button = (id: string, enabled: boolean) => {element<HTMLButtonElement>(id).disabled = !enabled;};
    button("profile-add", !active && !calibrating);
    button("profile-save", editable && !calibrating);
    button("profile-undo", editable && profile?.parent !== null && !calibrating);
    button("profile-copy", editable && this.history.options.length > 1 && !calibrating);
    button("calibration-reset", editable && !!profile?.settings.calibration && !calibrating);
    button("handoff", own && !!status.owner);
    button("tone-light", own);
    button("tone-bright", own);
    button("calibration-light", editable && !!status.owner && !calibrating);
    button("calibration-strong", editable && !!status.owner && !calibrating);
    button("calibration-cancel", editable && !!relevant);
    button("calibration-stop", editable && !!relevant);
    button("calibration-save", editable && groups.length === 2 && !calibrating);
    const settings = active ?? profile?.settings;
    const name = active?.profile ?? profile?.name ?? "访客";
    const version = active?.profile_version ?? profile?.head;
    const calibration = settings?.calibration;
    let tone = "标准音色范围 100–300 °/s";
    if (calibration) tone = calibration.fixed
      ? "动作范围过窄，当前使用固定音色。可重新校准或重置范围。"
      : calibration.low + "–" + calibration.high + " °/s";
    const summary = name + (version ? " · v" + version + " · " + settings?.wear : "") + " · " + tone;
    if (element("instrument-summary").textContent !== summary) element("instrument-summary").textContent = summary;
    const label = (kind: string) => kind === "light" ? "轻挥" : "重挥";
    const progress = relevant ? label(relevant.kind) + "采集中 · " + relevant.cycles + " 个稳定周期"
      : groups.map(group => label(group.kind) + " " + group.cycles + " 周期 · " + group.spm
        + " 跳/分 · " + group.gyro + " °/s").join(" ／ ");
    const view = element("calibration-progress");
    if (view.textContent !== progress) view.textContent = progress;
  }
}
