type Account = {id: string; login: string; name: string; preferences: string};
export let account: Account | null = null;
let token = "";
let ended = false;
const browserSessions = new BroadcastChannel("beatdance-session");
const revisions = new AbortController();

export function sessionChanged(destination = "/account") {
  if (ended) return;
  ended = true;
  if (account) localStorage.removeItem(scopedKey("profile"));
  revisions.abort();
  window.dispatchEvent(new Event("studio-session-ended"));
  for (const media of document.querySelectorAll<HTMLMediaElement>("audio,video")) {
    media.pause();
    media.removeAttribute("src");
    media.load();
  }
  document.querySelector("main")?.replaceChildren();
  location.replace(destination);
}

browserSessions.onmessage = () => sessionChanged();
export function notifySessionChange() { browserSessions.postMessage("changed"); }

export async function refreshSession() {
  const response = await fetch("/api/session", {signal: revisions.signal});
  if (!response.ok) throw new Error("无法连接本机服务。");
  const session = await response.json();
  token = session.token;
  account = session.account;
}
const opening = refreshSession();
export async function openSession() {
  await opening;
  if (ended) throw new Error("登录会话已结束。");
}

const privatePage = ["/live", "/review", "/works", "/records", "/rhythms", "/settings"].includes(location.pathname);
export const ready = openSession().then(async () => {
  if (!account && privatePage) {
    sessionChanged("/account?next=" + encodeURIComponent(location.pathname + location.search));
    // Initializers on the protected page wait for the replacement navigation.
    await new Promise<void>(() => {});
  }
  if (account) {
    const saved = JSON.parse(account.preferences) as {accessibility?: Preferences; theme?: string};
    if (saved.accessibility && !localStorage.getItem(preferencesKey())) {
      localStorage.setItem(preferencesKey(), JSON.stringify(saved.accessibility));
    }
    if (saved.theme && !localStorage.getItem(themeKey())) localStorage.setItem(themeKey(), saved.theme);
  }
  readTheme();
  applyTheme();
  applyPreferences();
  const accountLink = document.getElementById("account-link");
  if (accountLink) accountLink.textContent = account?.name ?? "登录";
  const logout = document.getElementById("logout");
  if (logout && account) {
    logout.hidden = false;
    logout.onclick = async () => {
      if (document.body.dataset.recording === "true" && !confirm("保存现场草稿并退出？")) return;
      try {
        await request("/api/account/logout", {});
        notifySessionChange();
        sessionChanged();
      } catch (error) { alert(String(error)); }
    };
  }
});
async function validateSession() {
  await openSession();
  const response = await fetch("/api/session", {signal: revisions.signal});
  if (response.ok && (await response.json()).token !== token) sessionChanged();
}
window.addEventListener("pageshow", event => {
  if (event.persisted) void validateSession().catch(() => sessionChanged());
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void validateSession().catch(() => sessionChanged());
});

export async function request<T>(url: string, payload?: object, keepalive = false): Promise<T> {
  await openSession();
  const headers = {"X-Studio-Token": token, "Content-Type": "application/json"};
  const signal = revisions.signal;
  const response = await fetch(url, payload === undefined ? {headers, signal}
    : {method: "POST", headers, signal, keepalive, body: JSON.stringify(payload)});
  const data = await response.json();
  if (response.status === 401 && (account || privatePage)) sessionChanged();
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
  const options = {headers: {"X-Studio-Token": token}, signal: revisions.signal};
  const response = await fetch(url, upload ? {...options, method: "POST", body: upload} : options);
  if (response.status === 401 && (account || privatePage)) sessionChanged();
  if (!response.ok) {
    const info = await response.json();
    throw new Error(info.error ?? "文件传输失败。");
  }
  return response.blob();
}

export interface Preferences {reduce: boolean; hideLamps: boolean; mute: boolean; volume: number}
const defaults: Preferences = {reduce: false, hideLamps: false, mute: false, volume: .85};
const preferencesKey = () => scopedKey("accessibility");
export const scopedKey = (key: string) => "beatdance-" + (account?.id ?? "public") + "-" + key;
export function preferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(preferencesKey()) ?? "{}") as Partial<Preferences>;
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
  localStorage.setItem(preferencesKey(), JSON.stringify(value));
  applyPreferences();
  if (account) void request("/api/account/preferences", {accessibility: value}).catch(() => {});
}
applyPreferences();
const themeKey = () => scopedKey("theme");
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const themeButton = element<HTMLButtonElement>("theme");
let preference: string | null = null;
function readTheme() {
  try { preference = localStorage.getItem(themeKey()); } catch { /* Use the current tab selection. */ }
}
const onyx = document.querySelector<HTMLLinkElement>('link[href="/onyx.css"]');
const mobileLayout = matchMedia(onyx ? onyx.media || "all" : "not all");
mobileLayout.addEventListener("change", applyTheme);
if (onyx) {
  const loadMotion = () => {
    if (!mobileLayout.matches) return;
    mobileLayout.removeEventListener("change", loadMotion);
    void import("./kinetic.js").then(module => module.attach(mobileLayout));
  };
  mobileLayout.addEventListener("change", loadMotion);
  loadMotion();
}
if (document.querySelector(".mast nav")) {
  const loadControls = () => {
    if (!mobileLayout.matches) return;
    mobileLayout.removeEventListener("change", loadControls);
    const modulePath = "/dist/glass.js";
    void import(modulePath).then(module => module.attach(mobileLayout)).catch(error => console.error("移动控件加载失败", error));
  };
  mobileLayout.addEventListener("change", loadControls);
  loadControls();
}
function applyTheme() {
  const dark = preference === "dark" || (preference !== "light" && (mobileLayout.matches || systemTheme.matches));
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
  try { localStorage.setItem(themeKey(), preference); } catch { /* Apply locally. */ }
  if (account) void request("/api/account/preferences", {theme: preference}).catch(() => {});
  applyTheme();
};
systemTheme.addEventListener("change", applyTheme);
window.addEventListener("storage", event => {
  if (event.key === themeKey() || event.key === null) {readTheme(); applyTheme();}
  if (event.key === preferencesKey() || event.key === null) applyPreferences();
});
