import { account, element, notifySessionChange, ready, refreshSession, request } from "./local.js";
const input = (id) => element(id);
const credentials = element("credentials");
const rename = element("rename-account");
const status = element("account-status");
const print = element("account-print");
const password = input("password");
const toggle = element("password-toggle");
const choices = [...credentials.querySelectorAll("[data-action]")];
const submit = element("account-submit");
const labels = {
    login: ["登录 Studio", "登录后可继续上次的运动与编曲。", "登录"],
    register: ["创建本机账户", "设置登录名和密码，建立自己的工作区。", "创建账户"],
    recover: ["恢复账户", "输入保存的离线恢复码，为账户设置新密码。", "重设密码"],
    setup: ["初始化管理员", "初始化后即可查看升级前的作品和运动记录。", "初始化 admin"],
};
let mode = "login";
const next = new URLSearchParams(location.search).get("next") ?? "/";
const destination = next.startsWith("/") && !next.startsWith("//") && !next.includes("\\") ? next : "/";
function heading(title, hint) {
    const dot = document.createElement("span");
    dot.className = "brand-dot";
    dot.textContent = ".";
    element("account-title").replaceChildren(title, dot);
    element("account-hint").textContent = hint;
}
function show(mode) {
    const code = mode === "setup" || mode === "recover";
    print.dataset.mode = mode;
    const [title, hint, action] = labels[mode];
    heading(title, hint);
    submit.firstElementChild.textContent = action;
    status.textContent = "";
    for (const choice of choices)
        choice.setAttribute("aria-pressed", String(choice.dataset.action === mode));
    element("register-name").hidden = mode !== "register";
    element("code-label").hidden = !code;
    element("setup-help").hidden = mode !== "setup";
    element("code-title").textContent = mode === "setup" ? "初始化码" : "恢复码";
    input("code").required = code;
    password.autocomplete = mode === "login" ? "current-password" : "new-password";
    password.minLength = mode === "login" ? 1 : 8;
    if (mode === "setup")
        input("login").value = "admin";
    input("login").readOnly = mode === "setup";
}
for (const choice of choices)
    choice.onclick = () => {
        mode = choice.dataset.action;
        show(mode);
    };
toggle.onclick = () => {
    const visible = password.type === "password";
    password.type = visible ? "text" : "password";
    toggle.setAttribute("aria-pressed", String(visible));
    toggle.textContent = visible ? "隐藏" : "显示";
};
show(mode);
await ready;
credentials.hidden = !!account;
rename.hidden = !account;
if (account) {
    print.dataset.mode = "active";
    heading("本机账户", "管理此设备上显示的名称。");
    input("current-name").value = account.name;
}
credentials.onsubmit = async (event) => {
    event.preventDefault();
    submit.disabled = true;
    for (const choice of choices)
        choice.disabled = true;
    credentials.setAttribute("aria-busy", "true");
    status.textContent = "正在处理…";
    try {
        const result = await request("/api/account/" + mode, {
            login: input("login").value, name: input("display-name").value,
            password: input("password").value, code: input("code").value,
        });
        credentials.reset();
        await refreshSession();
        notifySessionChange();
        if (!result.recovery)
            return location.replace(destination);
        credentials.hidden = true;
        status.textContent = "";
        print.dataset.mode = "active";
        heading("保存离线恢复码", "进入工作区前，请保存这组恢复码。");
        element("offline-recovery").hidden = false;
        element("recovery-value").textContent = result.recovery;
        element("after-account").href = destination;
        element("copy-recovery").focus();
    }
    catch (error) {
        status.textContent = error.message;
    }
    finally {
        submit.disabled = false;
        for (const choice of choices)
            choice.disabled = false;
        credentials.removeAttribute("aria-busy");
    }
};
element("copy-recovery").onclick = async () => {
    try {
        await navigator.clipboard.writeText(element("recovery-value").textContent ?? "");
        status.textContent = "恢复码已复制。";
    }
    catch {
        status.textContent = "无法写入剪贴板。请选择恢复码并手动复制。";
    }
};
rename.onsubmit = async (event) => {
    event.preventDefault();
    try {
        const result = await request("/api/account/name", { name: input("current-name").value });
        input("current-name").value = result.name;
        status.textContent = "显示名已保存。";
    }
    catch (error) {
        status.textContent = error.message;
    }
};
