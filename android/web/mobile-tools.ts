type Recording = {id: string; started: string; sport: string};
type Reply = {status?: string; login?: string; connected?: boolean; recovery?: string; rows?: Recording[]; error?: string};
type Android = {
  cloudRequest(id: string, action: string, payload: string): void;
  pairRequest(id: string, ap: string, code: string, ssid: string, password: string): void;
  appearance(dark: boolean): void;
};

export function installMobileTools(accountLink: HTMLElement) {
  const native = (window as Window & {BeatDanceAndroid?: Android}).BeatDanceAndroid;
  if (!native) return;
  const android: Android = native;
  const followTheme = () => android.appearance(document.documentElement.dataset.theme === "dark");
  window.addEventListener("studio-theme", followTheme);
  followTheme();

  const stylesheet = document.createElement("link");
  stylesheet.rel = "stylesheet";
  stylesheet.href = "/mobile-tools.css";
  document.head.append(stylesheet);

  const dialog = document.createElement("dialog");
  dialog.className = "mobile-tools";
  dialog.setAttribute("aria-labelledby", "mobile-tool-title");
  dialog.innerHTML = `
    <header class="mobile-tool-header">
      <h2 id="mobile-tool-title"></h2>
      <button type="button" data-close>关闭</button>
    </header>
    <div class="mobile-tool-content"></div>
    <p class="mobile-tool-status" role="status" aria-live="polite" hidden></p>`;
  document.body.append(dialog);
  const title = dialog.querySelector("h2")!;
  const content = dialog.querySelector<HTMLElement>(".mobile-tool-content")!;
  const status = dialog.querySelector<HTMLElement>(".mobile-tool-status")!;
  const pending = new Map<string, (reply: Reply) => void>();
  let view = 0;

  window.addEventListener("beatdance-mobile-reply", event => {
    const {id, reply} = (event as CustomEvent<{id: string; reply: Reply}>).detail;
    pending.get(id)?.(reply);
  });
  dialog.querySelector<HTMLButtonElement>("[data-close]")!.onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    view++;
    for (const finish of pending.values()) finish({error: "操作面板已关闭。"});
    content.replaceChildren();
    message("");
  });

  function message(value: string, error = false) {
    status.textContent = value;
    status.dataset.error = String(error);
    status.hidden = !value;
  }

  function call(start: (id: string) => void): Promise<Reply> {
    const id = crypto.randomUUID();
    return new Promise((resolve, reject) => {
      pending.set(id, reply => {
        pending.delete(id);
        if (reply.error) reject(new Error(reply.error));
        else resolve(reply);
      });
      try { start(id); }
      catch (error) { pending.delete(id); reject(error); }
    });
  }

  function cloud(action: string, payload: Record<string, string> = {}) {
    return call(id => android.cloudRequest(id, action, JSON.stringify(payload)));
  }

  async function task<T>(label: string, run: () => Promise<T>, done: (result: T) => void) {
    const current = view;
    message(label);
    content.inert = true;
    try {
      const value = await run();
      if (view === current) {
        message("");
        done(value);
      }
    } catch (error) {
      if (view === current) message(error instanceof Error ? error.message : String(error), true);
    } finally {
      if (view === current) content.inert = false;
    }
  }

  function open(label: string) {
    view++;
    content.inert = false;
    content.replaceChildren();
    title.textContent = label;
    message("");
    if (!dialog.open) dialog.showModal();
  }

  function field(form: HTMLFormElement | HTMLFieldSetElement, label: string, name: string, options: {
    secret?: boolean; optional?: boolean; placeholder?: string; min?: number; max?: number; completion?: string;
  } = {}) {
    const row = document.createElement("label");
    row.textContent = label;
    const input = document.createElement("input");
    input.name = name;
    input.type = options.secret ? "password" : "text";
    input.setAttribute("autocomplete", options.completion ?? "off");
    input.autocapitalize = "none";
    input.spellcheck = false;
    input.required = !options.optional;
    if (options.placeholder) input.placeholder = options.placeholder;
    if (options.min) input.minLength = options.min;
    if (options.max) input.maxLength = options.max;
    row.append(input);
    form.append(row);
  }

  function button(label: string, action?: () => void, primary = false) {
    const node = document.createElement("button");
    node.type = action ? "button" : "submit";
    node.textContent = label;
    if (primary) node.className = "mobile-tool-primary";
    if (action) node.onclick = action;
    return node;
  }

  function paragraph(text: string) {
    const node = document.createElement("p");
    node.textContent = text;
    return node;
  }

  function openPair() {
    open("腕带配网");
    content.append(paragraph("长按腕带 BOOT 进入配网模式。热点名称和密码可从固件串口读取。"));
    const form = document.createElement("form");
    const wristband = document.createElement("fieldset");
    const network = document.createElement("fieldset");
    const wristbandTitle = document.createElement("legend");
    const networkTitle = document.createElement("legend");
    wristbandTitle.textContent = "腕带的临时热点";
    networkTitle.textContent = "腕带要加入的网络";
    wristband.append(wristbandTitle);
    network.append(networkTitle);
    field(wristband, "热点名称", "ap", {placeholder: "BeatDance-xxxxxx", max: 32});
    field(wristband, "配网密码", "code", {secret: true, min: 8, max: 63});
    field(network, "Wi-Fi 或手机热点名称", "ssid", {max: 32});
    field(network, "目标网络密码（开放网络可留空）", "password", {secret: true, optional: true, min: 8, max: 63});
    form.append(wristband, network, paragraph("使用本机热点时，先关闭热点，发送配置后再打开。"), button("发送配置", undefined, true));
    form.onsubmit = event => {
      event.preventDefault();
      const data = new FormData(form);
      const value = (name: string) => String(data.get(name) ?? "");
      void task("正在寻找腕带热点…", () => call(id => android.pairRequest(id, value("ap").trim(), value("code"), value("ssid"), value("password"))), result => {
        message(result.status ?? "腕带配网完成。");
        form.reset();
      });
    };
    content.append(form);
  }

  function openCloud() {
    open("云同步");
    void task("正在读取本机同步状态…", () => cloud("status"), showCloud);
  }

  function showCloud(info: Reply) {
    content.replaceChildren();
    if (!info.connected) {
      content.append(paragraph("登录后可同步训练记录和作品。离线时，资料会保存在本机。"));
      const actions = document.createElement("div");
      actions.className = "mobile-tool-actions";
      actions.append(button("登录", () => accountForm("login"), true), button("注册", () => accountForm("register")),
        button("用恢复码重置密码", () => accountForm("recover")));
      content.append(actions);
      return;
    }
    content.append(paragraph(`已连接账号 ${info.login ?? ""}`));
    const actions = document.createElement("div");
    actions.className = "mobile-tool-actions";
    actions.append(button("立即同步", () => perform("sync"), true),
      button("按需下载训练采样", listRecordings), button("重新登录", () => accountForm("login")),
      button("退出云同步", () => void task("正在退出…", () => cloud("logout"), result => {
        showCloud({connected: false});
        message(result.status ?? "已退出云同步。");
      })));
    content.append(actions);
  }

  function accountForm(action: "login" | "register" | "recover") {
    title.textContent = {login: "登录云同步", register: "注册云账号", recover: "重置云账号密码"}[action];
    message("");
    content.replaceChildren(paragraph("继续后，此手机上的训练、作品和偏好会并入该账号。"));
    const form = document.createElement("form");
    field(form, "登录名", "login", {completion: "username", min: 3, max: 32});
    field(form, action === "recover" ? "新密码" : "密码", "password",
      {secret: true, completion: action === "login" ? "current-password" : "new-password", min: 8, max: 128});
    if (action === "recover") field(form, "恢复码", "code", {secret: true, min: 64, max: 64});
    const actions = document.createElement("div");
    actions.className = "mobile-tool-actions";
    actions.append(button("确认并继续", undefined, true), button("返回", openCloud));
    form.append(actions);
    form.onsubmit = event => {
      event.preventDefault();
      const payload = Object.fromEntries(new FormData(form).entries()) as Record<string, string>;
      void task("正在连接云账号…", () => cloud(action, payload), info => {
        title.textContent = "云同步";
        showCloud({connected: true, login: info.login});
        message(info.recovery ? `请妥善保存恢复码：\n${info.recovery}` : "云账号已连接。");
      });
    };
    content.append(form);
  }

  function listRecordings() {
    void task("正在读取训练列表…", () => cloud("recordings"), result => {
      title.textContent = "下载原始采样";
      content.replaceChildren();
      for (const item of result.rows ?? []) {
        const date = item.started.replace("T", " ").slice(0, 16);
        const sport = item.sport === "running" ? "跑步" : item.sport === "jump-rope" ? "跳绳" : "待分类";
        content.append(button(`${date} · ${sport}`, () => perform("download", {id: item.id})));
      }
      if (!result.rows?.length) content.append(paragraph("暂无可下载的训练。请先同步资料。"));
      content.append(button("返回云同步", openCloud));
    });
  }

  function perform(action: string, payload: Record<string, string> = {}) {
    void task(action === "download" ? "正在下载采样…" : "正在同步…", () => cloud(action, payload), info => {
      message(info.status ?? "操作已完成。");
    });
  }

  function entry(link: HTMLElement, label: string, action: () => void) {
    link.textContent = label;
    link.setAttribute("aria-haspopup", "dialog");
    link.onclick = event => { event.preventDefault(); action(); };
  }

  const pair = document.createElement("a");
  pair.className = "account-tool";
  pair.href = "#wristband";
  accountLink.before(pair);
  accountLink.setAttribute("href", "#cloud-sync");
  entry(pair, "腕带配网", openPair);
  entry(accountLink, "云同步", openCloud);
}
