"""Package the current Studio engine and adapt its browser entry for Android."""

from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "beatdance" / "studio" / "web"


def replace_once(path, old, new):
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise RuntimeError(f"Studio source changed: {path.name} / {old}")
    path.write_text(source.replace(old, new), encoding="utf-8")


def prepare(out):
    out.mkdir(parents=True, exist_ok=True)
    package = out / "beatdance"
    copytree(ROOT / "beatdance", package, dirs_exist_ok=True,
             ignore=ignore_patterns("node_modules", "dist", "glass", "workbench", "__pycache__"))
    web = package / "studio" / "web"
    mobile_web = ROOT / "android" / "web"
    copy2(mobile_web / "mobile-tools.ts", web / "src")
    copy2(mobile_web / "mobile-tools.css", web)
    copy2(mobile_web / "portrait.css", web)
    for page in web.glob("*.html"):
        replace_once(page, 'href="/onyx.css" media="(max-width: 760px)"', 'href="/onyx.css"')
    replace_once(package / "studio" / "live.py",
                 "                        sockets[0].sendto(DISCOVERY_REPLY + probe[1], addr)",
                 "                        allow_discovery = getattr(self, 'allow_discovery', None)\n"
                 "                        if allow_discovery is None or allow_discovery(addr[0]):\n"
                 "                            sockets[0].sendto(DISCOVERY_REPLY + probe[1], addr)")
    replace_once(package / "imu_udp.py", "    gz: float\n\n\nFLAT_AXES",
                 "    gz: float\n    device: str | None = None\n    haptic: tuple | None = None\n\n\nFLAT_AXES")
    replace_once(package / "imu_udp.py",
                 '        return IMUSample(obj["seq"], t_us, *(float(value) for value in values))',
                 '''        device = obj.get("device")
        if not isinstance(device, str) or not re.fullmatch(r"beatdance-[0-9a-f]{12}", device):
            device = None
        haptic = obj.get("haptic")
        if (device is None or not isinstance(haptic, list) or len(haptic) != 6
                or any(type(item) is not int or not 0 <= item < UINT32 for item in haptic)
                or not haptic[0] or haptic[5] > 1):
            haptic = None
        return IMUSample(obj["seq"], t_us, *(float(value) for value in values), device=device, haptic=haptic)''')
    replace_once(package / "studio" / "live.py", "            if ip in self.sources or len(self.sources) < 32:",
                 """            allow_sample = getattr(self, "allow_sample", None)
            if allow_sample is not None and not allow_sample(ip, sample.device):
                return
            if ip in self.sources or len(self.sources) < 32:""")
    replace_once(package / "studio" / "live.py", "            if self.calibration and ip == self.calibration.owner:",
                 """                self.sources[ip].update(device=sample.device, haptic=sample.haptic is not None)
            if self.calibration and ip == self.calibration.owner:""")
    adapt_haptics(package, web)
    replace_once(web / "live.html", '      <p id="home-status"',
                 '      <p id="home-wristband" class="session-message" role="status" hidden></p>\n'
                 '      <p id="home-status"')
    replace_once(web / "src" / "session.ts", "interface Readiness {paired:",
                 "interface Readiness {wristband_online?: boolean; paired:")
    replace_once(web / "src" / "session.ts", "function route(focus = false) {",
                 """let previewActive = false;
function renewPreview(active = !live.hidden && document.visibilityState === "visible" && !leaving) {
  if (!active && !previewActive) return;
  previewActive = active;
  void openSession().then(() => request("/api/live/preview", {active}, !active)).catch(() => {});
}

function route(focus = false) {""")
    replace_once(web / "src" / "session.ts", '  document.body.dataset.surface = onLive ? "live" : "home";',
                 '  document.body.dataset.surface = onLive ? "live" : "home";\n  renewPreview();')
    replace_once(web / "src" / "session.ts", '    element("home-resume").hidden = !homeReady.resume;',
                 '''    const wristband = element("home-wristband");
    wristband.hidden = !homeReady.wristband_online;
    wristband.textContent = homeReady.paired ? "腕带已就绪" : "已发现在线腕带";
    element("home-resume").hidden = !homeReady.resume;''')
    replace_once(web / "src" / "session.ts", "setInterval(() => void flushReceipts(), 350);",
                 """setInterval(() => void flushReceipts(), 350);
setInterval(() => {
  renewPreview();
  if (live.hidden && document.visibilityState === "visible") void checkReadiness();
}, 2000);
document.addEventListener("visibilitychange", () => renewPreview());
window.addEventListener("pagehide", () => renewPreview(false));""")
    replace_once(web / "rhythms.html", '  <link rel="stylesheet" href="/movement.css">',
                 '  <link rel="stylesheet" href="/movement.css">\n  <link rel="stylesheet" href="/portrait.css">')
    replace_once(web / "src" / "session.ts", "const client = crypto.randomUUID();",
                 """const mobileClientKey = "beatdance-android-training-client";
const client = ("BeatDanceAndroid" in window && localStorage.getItem(mobileClientKey)) || crypto.randomUUID();
if ("BeatDanceAndroid" in window) localStorage.setItem(mobileClientKey, client);""")
    replace_once(web / "src" / "session.ts", "function schedule(event: LiveEvent) {",
                 "function schedule(event: LiveEvent) {\n  if ('BeatDanceAndroid' in window) return;")
    replace_once(web / "src" / "session.ts", "function update(next: Status) {",
                 """function update(next: Status) {
  const mobile = (window as Window & {BeatDanceAndroid?: {
    training(client: string, active: boolean, muted: boolean, volume: number): void;
  }}).BeatDanceAndroid;
  if (mobile && next.controller) {
    const choices = preferences();
    mobile.training(client, Boolean(next.id), choices.mute, choices.volume);
  }""")
    replace_once(web / "src" / "session.ts", '    audio.context.onstatechange = () => {',
                 '    audio.context.onstatechange = () => {\n      if ("BeatDanceAndroid" in window) return;')
    replace_once(web / "src" / "session.ts", 'window.addEventListener("pagehide", () => {',
                 'window.addEventListener("pagehide", () => {\n'
                 '  if (document.body.dataset.recording === "true" && "BeatDanceAndroid" in window) return;')
    replace_once(web / "src" / "local.ts", "export function download(blob: Blob, name: string) {",
                 """export function download(blob: Blob, name: string) {
  const native = (window as Window & {BeatDanceAndroid?: {
    startExport(name: string, mime: string): string;
    writeExport(id: string, data: string): void;
    finishExport(id: string): void;
  }}).BeatDanceAndroid;
  if (native) {
    void (async () => {
      const id = native.startExport(name, blob.type);
      for (let offset = 0; offset < blob.size; offset += 196608) {
        const chunk = new Uint8Array(await blob.slice(offset, offset + 196608).arrayBuffer());
        const parts: string[] = [];
        for (let i = 0; i < chunk.length; i += 8192) {
          parts.push(String.fromCharCode(...chunk.subarray(i, i + 8192)));
        }
        native.writeExport(id, btoa(parts.join("")));
      }
      native.finishExport(id);
    })().catch(error => alert(String(error)));
    return;
  }""")
    replace_once(web / "src" / "local.ts", "  if (logout && account) {",
                 "  if (logout && account && !('BeatDanceAndroid' in window)) {")
    replace_once(web / "src" / "local.ts", "type Account =", 'import {installMobileTools} from "./mobile-tools.js";\n\ntype Account =')
    replace_once(web / "src" / "local.ts", "  if (accountLink) accountLink.textContent = account?.name ?? \"登录\";",
                 '  if (accountLink) {\n    accountLink.textContent = account?.name ?? "登录";\n    installMobileTools(accountLink);\n  }')
    tooling = WEB
    if not (WEB / "node_modules" / "esbuild").is_dir():
        tooling = out.parent / "studio-tooling"
        tooling.mkdir(exist_ok=True)
        for name in ("package.json", "package-lock.json"):
            copy2(WEB / name, tooling)
        subprocess.run(["npm.cmd" if sys.platform == "win32" else "npm", "ci"],
                       cwd=tooling, check=True)
        copytree(WEB / "glass", tooling / "glass", dirs_exist_ok=True)
    compiler = tooling / "node_modules" / "typescript" / "bin" / "tsc"
    subprocess.run(["node", str(tooling / "glass" / "build.mjs"), str(web / "dist")], check=True)
    copy2(WEB / "glass" / "LICENSE-liquid-glass", web)
    subprocess.run(["node", str(compiler), "-p", str(web / "tsconfig.json")], check=True)
    data = out / "data" / "examples" / "rope_guidance"
    data.mkdir(parents=True, exist_ok=True)
    copy2(ROOT / "data" / "examples" / "rope_guidance" / "marks.json", data)


def adapt_haptics(package, web):
    live = package / "studio" / "live.py"
    replace_once(live, "from .continuous import ", "from mobile_haptics import COLUMNS, MotionFilter, sample_columns\n\nfrom .continuous import ")
    replace_once(live, "            self.writer = csv.DictWriter(self.csv, fieldnames=RAW_COLUMNS)",
                 """            self.writer = csv.DictWriter(self.csv, fieldnames=RAW_COLUMNS + list(COLUMNS))
            self.haptics = self.sample_route = None
            self.motion_filter = MotionFilter()""")
    replace_once(live, '            self.reason = data["reason"]',
                 '''            self.reason = data["reason"]
        if self.haptics is not None:
            self.haptics.event(self, event, now)''')
    replace_once(live, "                                  t_us=sample.t_us, t_ms=sample.t_us // 1000, **dict(zip(FLAT_AXES, axes))))",
                 """                                  t_us=sample.t_us, t_ms=sample.t_us // 1000,
                                  **dict(zip(FLAT_AXES, axes)), **markers))
        axes = self.motion_filter.apply(clock.segment, device_s, axes, markers["haptic_filter"])""")
    replace_once(live, "        self.writer.writerow(dict(host_s=time(), seg=clock.segment, time=device_s, seq=sample.seq,",
                 """        markers = sample_columns(sample)
        self.writer.writerow(dict(host_s=time(), seg=clock.segment, time=device_s, seq=sample.seq,""")
    replace_once(live, "        self.fit.push(device_s - self.map_shift, now)",
                 """        self.fit.push(device_s - self.map_shift, now)
        if self.haptics is not None and self.sample_route is not None:
            sock, address = self.sample_route
            fitted = self.fit.to_host(device_s - self.map_shift)
            self.haptics.sample(self, sample, address, sock, now, fitted)""")
    replace_once(live, "        if self.pause or not (sounding or self.guided):\n            return",
                 """        if self.pause or not (sounding or self.guided):
            if self.haptics is not None and self.sample_route is not None:
                sock, address = self.sample_route
                self.haptics.sample(self, sample, address, sock, now, None)
            return""")
    replace_once(live, "                        self.accept(sample, addr[0], sockets[0])",
                 "                        self.accept(sample, addr[0], sockets[0], addr)")
    replace_once(live, "def accept(self, sample, ip, sock):", "def accept(self, sample, ip, sock, address=None):")
    replace_once(live, "                    self.take.push(sample, now, self.controller is not None)",
                 """                    self.take.sample_route = sock, address
                    self.take.push(sample, now, self.controller is not None)""")
    replace_once(live, "                self.take = Take(self.journal, self.recordings, key, snapshot, self.owner, monotonic(), started_utc=cutoff)",
                 """                self.take = Take(self.journal, self.recordings, key, snapshot, self.owner, monotonic(), started_utc=cutoff)
                self.take.haptics = getattr(self, "haptics", None)""")
    replace_once(live, '        take, self.take = self.take, None',
                 '''        take, self.take = self.take, None
        if take is not None and take.haptics is not None:
            take.haptics.change_take(None, monotonic())''')
    replace_once(live, "            take.finish(now, status, include_in_baseline=include_in_baseline)",
                 """            if take.haptics is not None:
                take.haptics.change_take(None, now)
            take.finish(now, status, include_in_baseline=include_in_baseline)""")
    replace_once(live, "                    take = self.take\n                    if take:",
                 """                    take = self.take
                    haptics = getattr(self, "haptics", None)
                    if haptics is not None:
                        haptics.tick(take, self.controller, now)
                    if take:""")
    replace_once(live, '            "muted": bool(take and take.muted),',
                 '''            "muted": bool(take and take.muted),
            "haptic_enabled": bool(getattr(self, "haptics", None) and self.haptics.enabled),
            "haptic_supported": bool(take and self.sources.get(take.owner, {}).get("haptic")),''')

    captures = package / "capture_store.py"
    replace_once(captures, "from .imu_udp import ", "from mobile_haptics import COLUMNS\n\nfrom .imu_udp import ")
    replace_once(captures, '    if reader.fieldnames in (RAW_COLUMNS, RAW_COLUMNS_WITHOUT_TIME):',
                 '    if reader.fieldnames in (RAW_COLUMNS, RAW_COLUMNS_WITHOUT_TIME, RAW_COLUMNS + list(COLUMNS)):')
    replace_once(captures, '            previous = values\n            rows.append(values)\n        except (ValueError, TypeError, OverflowError) as exc:\n            raise ValueError(f"CSV line {line}: {exc}") from exc\n    return normalize_frame',
                 '''            if "haptic_token" in row:
                values.update({key: integer(row[key], key) for key in COLUMNS})
                if any(not 0 <= values[key] < UINT32 for key in COLUMNS) or values["haptic_active"] > 1:
                    raise ValueError("invalid haptic marker")
            previous = values
            rows.append(values)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"CSV line {line}: {exc}") from exc
    return normalize_frame''')
    rhythm = package / "studio" / "rhythm.py"
    replace_once(rhythm, "from ..counting import ", "from mobile_haptics import MotionFilter\n\nfrom ..counting import ")
    replace_once(rhythm,
                 '    for segment, time, *axes in frame[["segment", "time", *AXES]].itertuples(index=False, name=None):\n        yield MotionSample(int(segment), float(time), tuple(map(float, axes)))',
                 '''    motion = MotionFilter()
    marked = "haptic_filter" in frame.columns
    columns = ["segment", "time", *AXES] + (["haptic_filter"] if marked else [])
    for segment, time, *values in frame[columns].itertuples(index=False, name=None):
        axes = tuple(map(float, values[:6]))
        if marked:
            axes = motion.apply(int(segment), float(time), axes, values[6])
        yield MotionSample(int(segment), float(time), axes)''')

    replace_once(web / "live.html", 'id="mute-take" aria-pressed="false">静音</button>',
                 '''id="mute-take" aria-pressed="false">静音</button>
            <button type="button" id="haptic-take" aria-pressed="false" hidden>腕带振动</button>''')
    session = web / "src" / "session.ts"
    replace_once(session, "  muted?: boolean;", "  muted?: boolean;\n  haptic_enabled?: boolean;\n  haptic_supported?: boolean;")
    replace_once(session, 'const mute = element<HTMLButtonElement>("mute-take");',
                 '''const mute = element<HTMLButtonElement>("mute-take");
const haptic = element<HTMLButtonElement>("haptic-take");''')
    replace_once(session, '  mute.setAttribute("aria-pressed", String(Boolean(next.muted)));',
                 '''  mute.setAttribute("aria-pressed", String(Boolean(next.muted)));
  haptic.hidden = !next.id || !next.controller;
  haptic.disabled = commands || !next.haptic_supported;
  haptic.textContent = next.haptic_supported ? (next.haptic_enabled ? "关闭腕带振动" : "开启腕带振动") : "振动需新版腕带";
  haptic.setAttribute("aria-pressed", String(Boolean(next.haptic_enabled && next.haptic_supported)));''')
    replace_once(session, "resync.onclick = handle(async () => {",
                 '''haptic.onclick = handle(async () => {
  if (status?.id && status.haptic_supported) {
    update(await send("haptic", {id: status.id, enabled: !status.haptic_enabled}));
  }
});
resync.onclick = handle(async () => {''')


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
