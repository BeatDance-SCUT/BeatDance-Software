import {account, element, notifySessionChange, ready, refreshSession, request} from "./local.js";

const input = (id: string) => element<HTMLInputElement>(id);
const credentials = element<HTMLFormElement>("credentials");
const rename = element<HTMLFormElement>("rename-account");
const operation = element<HTMLSelectElement>("operation");
const status = element("account-status");
const next = new URLSearchParams(location.search).get("next") ?? "/";
const destination = next.startsWith("/") && !next.startsWith("//") && !next.includes("\\") ? next : "/";

function refresh() {
  const mode = operation.value;
  const code = mode === "setup" || mode === "recover";
  element("register-name").hidden = mode !== "register";
  element("code-label").hidden = !code;
  element("setup-help").hidden = mode !== "setup";
  element("code-title").textContent = mode === "setup" ? "初始化码" : "恢复码";
  input("code").required = code;
  input("password").autocomplete = mode === "login" ? "current-password" : "new-password";
  input("password").minLength = mode === "login" ? 1 : 8;
  if (mode === "setup") input("login").value = "admin";
  input("login").readOnly = mode === "setup";
}

operation.onchange = refresh;
refresh();
await ready;
credentials.hidden = !!account;
rename.hidden = !account;
if (account) input("current-name").value = account.name;

credentials.onsubmit = async event => {
  event.preventDefault();
  const submit = credentials.querySelector("button")!;
  submit.disabled = true;
  try {
    const result = await request<{recovery: string | null}>("/api/account/" + operation.value, {
      login: input("login").value, name: input("display-name").value,
      password: input("password").value, code: input("code").value,
    });
    credentials.reset();
    await refreshSession();
    notifySessionChange();
    if (!result.recovery) return location.replace(destination);
    credentials.hidden = true;
    status.textContent = "";
    element("offline-recovery").hidden = false;
    element("recovery-value").textContent = result.recovery;
    element<HTMLAnchorElement>("after-account").href = destination;
  } catch (error) {status.textContent = (error as Error).message;}
  finally {submit.disabled = false;}
};

rename.onsubmit = async event => {
  event.preventDefault();
  try {
    const result = await request<{name: string}>("/api/account/name", {name: input("current-name").value});
    input("current-name").value = result.name;
    status.textContent = "显示名已保存。";
  } catch (error) {status.textContent = (error as Error).message;}
};
