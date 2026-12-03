let token = "";
let opening: Promise<void> | undefined;

export async function openSession() {
  opening ??= fetch("/api/session").then(async response => {
    if (!response.ok) throw new Error("无法连接本机服务。");
    token = (await response.json()).token;
  }).catch(error => {
    opening = undefined;
    throw error;
  });
  await opening;
}

export async function request<T>(url: string, payload?: object): Promise<T> {
  await openSession();
  const headers = {"X-Studio-Token": token, "Content-Type": "application/json"};
  const response = await fetch(url, payload === undefined ? {headers}
    : {method: "POST", headers, body: JSON.stringify(payload)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "无法完成操作。");
  return data;
}

export function element<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

export function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

export const timeLabel = (seconds: number) => {
  const rounded = Math.max(0, Math.floor(seconds));
  return Math.floor(rounded / 60) + ":" + (rounded % 60).toString().padStart(2, "0");
};
export async function binary(url: string, upload?: Blob): Promise<Blob> {
  await openSession();
  const response = await fetch(url, upload ? {method: "POST", headers: {"X-Studio-Token": token}, body: upload}
    : {headers: {"X-Studio-Token": token}});
  if (!response.ok) {
    const info = await response.json();
    throw new Error(info.error ?? "文件传输失败。");
  }
  return response.blob();
}

export interface Preferences {reduce: boolean; hideLamps: boolean; mute: boolean; volume: number}
const defaults: Preferences = {reduce: false, hideLamps: false, mute: false, volume: .85};
const preferencesKey = "beatdance-studio-accessibility";
export function preferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(preferencesKey) ?? "{}") as Partial<Preferences>;
    return {...defaults, ...value};
  } catch {return {...defaults};}
}
export function applyPreferences() {
  const settings = preferences();
  document.documentElement.dataset.motion = settings.reduce ? "reduce" : "";
  document.documentElement.dataset.lamps = settings.hideLamps ? "off" : "";
  return settings;
}
export function savePreferences(value: Preferences) {
  localStorage.setItem(preferencesKey, JSON.stringify(value));
  applyPreferences();
}
applyPreferences();
const themeKey = "beatdance-theme";
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const themeButton = element<HTMLButtonElement>("theme");
let preference: string | null = null;
function readTheme() {
  try { preference = localStorage.getItem(themeKey); } catch { /* Use the current tab selection. */ }
}
function applyTheme() {
  const dark = preference === "dark" || (preference !== "light" && systemTheme.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  themeButton.setAttribute("aria-pressed", String(dark));
  themeButton.title = dark ? "切换到亮色" : "切换到暗色";
  element("theme-label").textContent = dark ? "暗色" : "亮色";
  window.dispatchEvent(new Event("studio-theme"));
}
readTheme();
applyTheme();
themeButton.onclick = () => {
  preference = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem(themeKey, preference); } catch { /* Apply locally. */ }
  applyTheme();
};
systemTheme.addEventListener("change", applyTheme);
window.addEventListener("storage", event => {
  if (event.key === themeKey || event.key === null) {readTheme(); applyTheme();}
  if (event.key === preferencesKey || event.key === null) applyPreferences();
});
