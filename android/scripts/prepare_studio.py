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
             ignore=ignore_patterns("node_modules", "dist", "workbench", "__pycache__"))
    web = package / "studio" / "web"
    mobile_web = ROOT / "android" / "web"
    copy2(mobile_web / "mobile-tools.ts", web / "src")
    copy2(mobile_web / "mobile-tools.css", web)
    copy2(mobile_web / "portrait.css", web)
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
    compiler = WEB / "node_modules" / "typescript" / "bin" / "tsc"
    if not compiler.is_file():
        tooling = out.parent / "studio-tooling"
        tooling.mkdir(exist_ok=True)
        for name in ("package.json", "package-lock.json"):
            copy2(WEB / name, tooling)
        subprocess.run(["npm.cmd" if sys.platform == "win32" else "npm", "ci"],
                       cwd=tooling, check=True)
        compiler = tooling / "node_modules" / "typescript" / "bin" / "tsc"
    subprocess.run(["node", str(compiler), "-p", str(web / "tsconfig.json")], check=True)
    data = out / "data" / "examples" / "rope_guidance"
    data.mkdir(parents=True, exist_ok=True)
    copy2(ROOT / "data" / "examples" / "rope_guidance" / "marks.json", data)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
