// BEATDANCE_TEST_URL must point to a Studio instance using a disposable data root.
const assert = require("node:assert/strict");
const {createSocket} = require("node:dgram");
const fs = require("node:fs/promises");
const path = require("node:path");
const test = require("node:test");
const {setTimeout: delay} = require("node:timers/promises");

const base = process.env.BEATDANCE_TEST_URL;
const modulePath = process.env.BEATDANCE_PLAYWRIGHT ?? "playwright";

async function udpMotion() {
  const socket = createSocket("udp4");
  await new Promise(resolve => socket.bind(0, "127.0.0.1", resolve));
  const spare = createSocket("udp4");
  await new Promise(resolve => spare.bind(0, "127.0.0.1", resolve));
  const port = spare.address().port;
  await new Promise(resolve => spare.close(resolve));
  let seq = 0, quiet = false, running = false, streaming = true;
  const began = performance.now();
  let deviceBegan = began;
  const send = () => {
    if (!streaming) return;
    const elapsed = performance.now() - began;
    const phase = elapsed * Math.PI * 2 * 112 / 60_000;
    const ax = quiet || running ? 0 : .16 * Math.sin(phase);
    const stride = elapsed % 360;
    const az = quiet ? 1 : running ? (60 < stride && stride < 130 ? 4.6 : 1) : 1.35 + .95 * Math.cos(phase);
    const gx = quiet || running ? 0 : 200 * Math.sin(phase);
    const gy = quiet ? 0 : running ? 135 * Math.sin(elapsed * Math.PI * 2 / 720) : 56 * Math.cos(phase);
    socket.send(JSON.stringify({v: 1, seq, t_us: Math.round((performance.now() - deviceBegan) * 1000),
      ax, ay: 0, az, gx, gy, gz: 0}), port, "127.0.0.1");
    seq += 1;
  };
  const timer = setInterval(send, 15);
  return {port, running: () => {running = true;}, quiet: enabled => {quiet = enabled;},
    restart: () => {seq = 0; deviceBegan = performance.now();},
    streaming: enabled => {streaming = enabled;},
    stop: () => {clearInterval(timer); socket.close();}};
}

test("Studio movement workspace: private navigation, device flow, review, and music", {skip: !base, timeout: 180_000}, async () => {
  const {chromium} = require(modulePath);
  const channel = process.env.BEATDANCE_BROWSER ?? "msedge";
  const browser = await chromium.launch({channel: channel === "chromium" ? undefined : channel, headless: true,
    executablePath: process.env.BEATDANCE_BROWSER_EXE});
  const context = await browser.newContext({acceptDownloads: true, viewport: {width: 1360, height: 880}});
  const outside = [], pageErrors = [];
  await context.route("**/*", async route => {
    const url = route.request().url();
    if (url.startsWith(base + "/") || url.startsWith("blob:")) return route.continue();
    outside.push(url);
    return route.abort();
  });
  const errors = page => page.on("pageerror", error => pageErrors.push(`${page.url()}\n${error.stack ?? error.message}`));
  const page = await context.newPage();
  errors(page);
  const trackKicks = () => {
    window.liveKicks = [];
    const create = AudioContext.prototype.createBufferSource;
    AudioContext.prototype.createBufferSource = function () {
      const node = create.call(this);
      const start = node.start.bind(node);
      node.start = (when, ...args) => {
        if (Math.abs((node.buffer?.duration ?? 0) - .18) < .001) {
          window.liveKicks.push(when);
          window.liveContext = this;
        }
        return start(when, ...args);
      };
      return node;
    };
  };
  const output = process.env.BEATDANCE_TEST_OUTPUT;
  if (output) await fs.mkdir(output, {recursive: true});
  const checkDownload = async (selector, extension, prefix) => {
    const [file] = await Promise.all([page.waitForEvent("download"), page.locator(selector).click()]);
    assert.ok(file.suggestedFilename().endsWith(extension));
    const data = await fs.readFile(await file.path());
    assert.equal(data.subarray(0, Buffer.byteLength(prefix)).toString(), prefix);
    if (output) await file.saveAs(path.join(output, file.suggestedFilename()));
    return data;
  };
  const waitText = (page, selector, expected) => page.waitForFunction(
    ([id, text]) => document.querySelector(id)?.textContent.includes(text), [selector, expected], {timeout: 15_000, polling: 100});
  const source = await udpMotion();
  async function register(page, name) {
    await page.goto(base + "/account");
    await page.locator('[data-action="register"]').click();
    await page.locator("#login").fill(name);
    await page.locator("#password").fill("browser-test-password");
    await page.locator("#password-toggle").click();
    assert.equal(await page.locator("#password").getAttribute("type"), "text");
    await page.locator("#password-toggle").click();
    await page.locator("#account-submit").click();
    await page.locator("#recovery-value").waitFor({state: "visible"});
    await page.locator("#after-account").click();
    await page.waitForURL(base + "/");
  }
  async function bindWrist(page) {
    await page.locator("#connection-detail summary").click();
    await page.locator("#bind").fill("127.0.0.1");
    await page.locator("#port").fill(String(source.port));
    await page.locator("#listen").click();
    await page.locator("#claim").click();
    await waitText(page, "#control-status", "腕带已就绪");
  }
  try {
    await page.goto(base + "/");
    await page.locator("#home-title").waitFor();
    assert.deepEqual(await page.locator('nav[aria-label="主导航"] a').allTextContents(), ["开始运动", "运动记录", "节律画像"]);
    assert.equal(await page.locator("#timeline").count(), 0);
    await page.locator("#home-audition").press("Enter");
    await page.waitForFunction(() => !document.querySelector("#home-audio").paused);
    await page.locator("#home-audition").click();
    await page.locator('[data-motion-sport="running"]').click();
    await page.waitForURL(/\/account\?next=/);
    assert.equal(new URL(page.url()).searchParams.get("next"), "/live?sport=running");
    await register(page, "browser-a-" + process.pid);
    const secondAccount = await browser.newContext();
    const secondPage = await secondAccount.newPage();
    errors(secondPage);
    await register(secondPage, "browser-b-" + process.pid);
    assert.deepEqual(await (await secondAccount.request.get(base + "/api/works")).json(), []);
    if (output) await page.screenshot({path: path.join(output, "home.png"), fullPage: true, animations: "disabled"});
    await page.goto(base + "/studio");
    for (const force of ["strong", "light"]) {
      await page.locator('[data-force="' + force + '"][type="button"]').click();
      assert.equal(await page.locator(".gesture-sequence").getAttribute("data-force"), force);
    }
    await page.locator("#seek:not(:disabled)").hover();
    assert.ok(await page.locator("#scrub-tip").isVisible());
    const firstTheme = await page.locator("html").getAttribute("data-theme");
    await page.locator("#theme").click();
    const chosenTheme = await page.locator("html").getAttribute("data-theme");
    assert.notEqual(chosenTheme, firstTheme);
    await page.setViewportSize({width: 320, height: 720});
    for (const route of ["/live", "/stage", "/works", "/rhythms", "/settings", "/records", "/"]) {
      await page.goto(base + route);
      await page.waitForFunction(theme => document.documentElement.dataset.theme === theme, chosenTheme);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), route);
      if (route !== "/stage") {
        await page.locator("#logout").waitFor();
        const brand = await page.locator(".top .brand").boundingBox();
        const actions = await page.locator(".account-actions").boundingBox();
        assert.ok(brand.x + brand.width <= actions.x, "mobile header " + route);
      }
      if (output && route === "/") await page.screenshot({path: path.join(output, "home-mobile.png"), fullPage: true, animations: "disabled"});
    }
    await page.setViewportSize({width: 1360, height: 880});
    await page.goto(base + "/studio");
    await page.locator("#save-work").click();
    await page.waitForURL(/\/works\?id=/);
    await page.locator("#work-title").waitFor({state: "visible"});
    await page.locator("#bar-select").selectOption({index: 2});
    await page.locator("#loop").check();
    await page.locator("#play-work").click();
    await waitText(page, "#work-status", "正在试听选段");
    await page.locator("#save-version").click();
    await waitText(page, "#work-status", "已保存新版本");
    await checkDownload("#export-wav", ".wav", "RIFF");
    await checkDownload("#export-midi", ".mid", "MThd");
    const exported = await checkDownload("#export-pack", ".json", "{");
    const work = JSON.parse(exported);
    assert.equal(work.format, "beatdance-work");
    assert.ok(work.content.beats.length > 0);
    assert.equal("raw" in work, false);
    await page.locator("#package-file").setInputFiles({name: "beatdance-work.json", mimeType: "application/json", buffer: exported});
    await waitText(page, "#work-status", "作品包已导入");

    assert.deepEqual(await (await context.request.get(base + "/api/records")).json(), []);
    await page.goto(base + "/");
    await page.locator('[data-motion-sport="jump-rope"]').click();
    await page.waitForURL(/\/live\?sport=jump-rope/);
    await waitText(page, "#live-title", "准备跳绳");
    if (output) await page.screenshot({path: path.join(output, "preparation.png"), fullPage: true, animations: "disabled"});
    await bindWrist(page);
    await page.locator("#sound-options > summary").click();
    await page.locator("#rope-mode").selectOption("motion");
    assert.equal(await page.locator("#jump-open").getAttribute("aria-pressed"), "true");
    await page.locator("#jump-planned").click();
    await page.locator("#jump-count-presets").getByRole("button", {name: "500 跳"}).click();
    assert.equal(await page.locator("#jump-count").inputValue(), "500");
    await page.locator("#jump-time-presets").getByRole("button", {name: "2 分钟"}).click();
    assert.equal(await page.locator("#jump-count").inputValue(), "300");
    await page.locator("#jump-duration").fill("90");
    assert.equal(await page.locator("#jump-count").inputValue(), "225");
    await page.locator("#jump-count").fill("230");
    const other = await context.newPage();
    errors(other);
    await other.goto(base + "/live");
    await waitText(other, "#control-status", "设备使用中");
    assert.equal(await other.locator("#audition").isDisabled(), true);
    await page.bringToFront();
    await page.locator("#start-take:visible:not(:disabled)").press("Enter");
    await page.locator(".activity-options summary").click();
    const [stage] = await Promise.all([page.waitForEvent("popup"), page.locator("#project").click()]);
    errors(stage);
    await stage.waitForURL(/\/stage\?key=/);
    assert.equal(await stage.locator("audio, #take-control").count(), 0);
    await secondPage.goto(stage.url());
    await waitText(secondPage, "#stage-state", "投屏已结束");
    await waitText(page, "#live-state", "锁拍");
    await waitText(stage, "#stage-state", "音乐跟随中");
    await stage.waitForFunction(() => /^\d+$/.test(document.querySelector("#stage-tempo").textContent), undefined, {polling: 100});
    if (output) await stage.screenshot({path: path.join(output, "projection.png"), fullPage: true, animations: "disabled"});
    await page.locator("#mark-take").click();
    await delay(1400);
    source.quiet(true);
    await waitText(page, "#motion-status", "自然复跳");
    if (output) await page.screenshot({path: path.join(output, "live-quiet.png"), fullPage: true, animations: "disabled"});
    source.quiet(false);
    await waitText(page, "#live-state", "锁拍");
    await delay(1400);
    await page.locator("#end-take").press("Enter");
    await page.waitForURL(/\/review\?id=/);
    await page.locator("#review-content").waitFor({state: "visible"});
    await waitText(page, "#review-pairing", "本次未记录引导数据");
    const savedTake = new URL(page.url()).searchParams.get("id");
    const log = await (await context.request.get(base + "/api/takes/" + savedTake)).json();
    assert.deepEqual(log.snapshot.jump_target, {mode: "planned", plan_known: true, jump_count: 230, duration_s: 90,
      estimated_jump_count: 225, count_override: true});
    const scheduled = log.receipts.filter(receipt => receipt.kind === "scheduled");
    assert.ok(scheduled.length >= 2, JSON.stringify(log.receipts));
    assert.ok(log.events.some(event => event.kind === "mark"));
    const targets = log.events.filter(event => event.kind === "beat").map(event => event.target_mono);
    assert.ok(targets.every((target, i) => i === 0 || target - targets[i - 1] > .2));
    await page.locator("#review-edit").click();
    await page.waitForURL(/\/works\?id=/);
    await waitText(page, "#work-meta", "现场版");
    const privateWork = new URL(page.url()).searchParams.get("id");
    const privateRecord = new URL(await page.locator("#linked-record").getAttribute("href"), base).searchParams.get("id");
    assert.equal((await secondAccount.request.get(base + "/api/works/" + privateWork)).status(), 404);
    assert.equal((await secondAccount.request.get(base + "/api/rhythms/" + privateRecord + "/raw")).status(), 404);
    const workBookmark = page.url();
    await page.locator("#linked-record").click();
    await waitText(page, "#review-title", "跳绳复盘");
    await page.goto(workBookmark);
    await waitText(page, "#work-meta", "现场版");
    await page.goto(base + "/rhythms?id=" + privateRecord);
    await waitText(page, "#record-title", "跳绳");
    await page.locator("#rhythm-summary").getByText("运动次数").waitFor();
    await page.locator("#rhythm-trend").focus();
    await page.keyboard.press("ArrowLeft");
    assert.ok(await page.locator("#trend-flag").isVisible());
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#trend-flag").isVisible(), false);
    const portraitCsv = await checkDownload("#rhythm-export", ".csv", "\ufeff");
    assert.ok(portraitCsv.toString().includes(privateRecord));
    await page.locator('[data-filter-sport="running"]').click();
    await waitText(page, "#rhythm-status", "没有符合条件");
    assert.ok(await page.locator("#portrait-empty").isVisible());
    assert.equal(await page.locator("#record-detail").isVisible(), false);
    await page.locator('[data-filter-sport="jump-rope"]').click();
    await page.locator("#rhythm-trend").waitFor({state: "visible"});
    await page.locator("#rhythm-trend").press("Enter");
    await page.locator("#record-title").waitFor({state: "visible"});
    page.once("dialog", dialog => dialog.accept());
    await page.locator("#delete-record").click();
    await waitText(page, "#rhythm-status", "没有符合条件");
    assert.ok(!(await checkDownload("#rhythm-export", ".csv", "\ufeff")).toString().includes(privateRecord));
    await waitText(stage, "#stage-state", "投屏已结束");

    await page.goto(base + "/settings");
    await checkDownload("#backup", ".zip", "PK");
    await page.locator("#hide-lamps").check();
    await page.locator("#reduce-motion").check();
    if (output) {
      await page.bringToFront();
      await page.setViewportSize({width: 390, height: 844});
      await page.screenshot({path: path.join(output, "settings-mobile.png")});
      await page.setViewportSize({width: 1360, height: 880});
    }
    await page.goto(base + "/stage");
    assert.equal(await page.locator("#stage-lamps").evaluate(node => getComputedStyle(node).visibility), "hidden");
    await page.waitForFunction(() => document.documentElement.dataset.motion === "reduce");
    await page.goto(base + "/");
    await page.locator("#logout").click();
    await page.waitForURL(base + "/account");
    await other.waitForURL(base + "/account");
    assert.equal((await context.request.get(base + "/api/works/" + privateWork)).status(), 401);

    await secondPage.goto(base + "/?material=demo-guidance");
    await waitText(secondPage, "#material-title", "找回下一拍");
    await secondPage.locator('[name="variant"][value="personal-guide"]').check();
    await secondPage.locator("#play:not([disabled])").waitFor();
    await secondPage.locator("#cues button", {hasText: "单次慢拍"}).click();
    await secondPage.locator("#play").click();
    await secondPage.waitForFunction(() => !document.querySelector("#preview").paused);
    await secondPage.locator('[name="variant"][value="motion"]').check();
    await secondPage.locator("#play:not([disabled])").waitFor();

    await secondPage.addInitScript(trackKicks);
    await secondPage.goto(base + "/live?sport=jump-rope&device=1");
    await secondPage.locator("#bind").fill("127.0.0.1");
    await secondPage.locator("#port").fill(String(source.port));
    await secondPage.locator("#listen").click();
    await secondPage.locator("#claim").click();
    assert.equal(await secondPage.locator("#rope-mode").inputValue(), "personal-guide");
    await secondPage.locator("#start-take:visible:not(:disabled)").press("Enter");
    await waitText(secondPage, "#motion-status", "正在听你的起始节奏");
    await waitText(secondPage, "#motion-status", "音乐播放中");
    await secondPage.waitForFunction(() => window.liveKicks.length >= 2);
    if (output) {
      await secondPage.screenshot({path: path.join(output, "guided-live.png"), animations: "disabled"});
      await secondPage.setViewportSize({width: 320, height: 720});
      assert.ok(await secondPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await secondPage.screenshot({path: path.join(output, "guided-live-mobile.png"), fullPage: true, animations: "disabled"});
      await secondPage.setViewportSize({width: 1360, height: 880});
    }
    await secondPage.locator(".activity-options summary").click();
    const [guideStage] = await Promise.all([secondPage.waitForEvent("popup"), secondPage.locator("#project").click()]);
    await waitText(guideStage, "#stage-state", "音乐播放中");
    const quietTempo = await secondPage.locator("#live-tempo").textContent();
    source.quiet(true);
    await delay(1400);
    assert.equal(await secondPage.locator("#motion-status").textContent(), "音乐播放中");
    await waitText(secondPage, "#motion-status", "音乐继续，准备好就跟下一拍");
    assert.equal(await secondPage.locator("#live-tempo").textContent(), quietTempo);
    const quietKicks = await secondPage.evaluate(() => window.liveKicks.length);
    await delay(2100);
    assert.ok(await secondPage.evaluate(n => window.liveKicks.length >= n + 3, quietKicks));
    source.quiet(false);
    await waitText(secondPage, "#motion-status", "音乐播放中");
    await delay(900);
    const gapTempo = await secondPage.locator("#live-tempo").filter({hasText: /^11[0-4]$/})
      .textContent({timeout: 15_000});
    source.streaming(false);
    await waitText(secondPage, "#motion-status", "腕带信号中断，音乐继续");
    await waitText(guideStage, "#stage-state", "腕带信号中断，音乐继续");
    const gapCount = await secondPage.locator("#live-count").textContent();
    const gapStart = await secondPage.evaluate(() => window.liveKicks.length);
    const lamp = () => guideStage.locator("#stage-lamps .active").evaluate(el => [...el.parentNode.children].indexOf(el));
    const beforeGapLamp = await lamp();
    await guideStage.waitForFunction(before => [...document.querySelector("#stage-lamps").children]
      .findIndex(el => el.classList.contains("active")) !== before, beforeGapLamp);
    await delay(8000);
    assert.equal(await secondPage.locator("#live-count").textContent(), gapCount);
    assert.equal(await secondPage.locator("#live-tempo").textContent(), gapTempo);
    assert.equal(await guideStage.locator("#stage-tempo").textContent(), gapTempo);
    assert.match(await secondPage.locator("#guide-output").textContent(), /^11[0-4]$/);
    const gapKicks = await secondPage.evaluate(n => window.liveKicks.slice(n), gapStart);
    assert.ok(gapKicks.length >= 14, String(gapKicks.length));
    for (let i = 1; i < gapKicks.length; i++) assert.ok(Math.abs(gapKicks[i] - gapKicks[i - 1] - 60 / 112) < .025);
    source.restart();
    source.streaming(true);
    await waitText(secondPage, "#motion-status", "音乐播放中");
    await secondPage.locator("#resync-take").click();
    await delay(2300);
    await secondPage.locator("#mute-take").click();
    await waitText(secondPage, "#motion-status", "静音");
    const beforeMute = await secondPage.locator("#live-count").textContent();
    await secondPage.waitForFunction(before => document.querySelector("#live-count").textContent !== before, beforeMute);
    await delay(650);
    await secondPage.locator("#mute-take").click();
    await delay(1100);
    await secondPage.locator("#pause-take").press("Enter");
    await waitText(secondPage, "#motion-status", "已暂停");
    const pausedKicks = await secondPage.evaluate(() => window.liveKicks.length);
    await delay(650);
    assert.equal(await secondPage.evaluate(() => window.liveKicks.length), pausedKicks);
    await secondPage.locator("#pause-take").click();
    await secondPage.waitForFunction(n => window.liveKicks.length > n, pausedKicks);
    await secondPage.waitForFunction(n => window.liveContext.currentTime >= window.liveKicks[n] + .08, pausedKicks);
    await secondPage.evaluate(() => window.liveContext.suspend());
    await waitText(secondPage, "#motion-status", "播放器中断");
    await delay(850);
    await secondPage.locator("#enable-resume").click();
    await waitText(secondPage, "#motion-status", "音乐播放中");
    const successor = await secondAccount.newPage();
    errors(successor);
    await successor.addInitScript(trackKicks);
    await successor.goto(base + "/live?sport=jump-rope");
    await waitText(successor, "#motion-status", "设备使用中");
    assert.equal(await successor.evaluate(() => window.liveKicks.length), 0);
    // Navigate the original tab away to exercise pagehide and the server-side lease.
    await secondPage.goto(base + "/records");
    await successor.locator("#enable-resume:visible:not(:disabled)").press("Enter");
    await successor.waitForFunction(() => window.liveKicks.length >= 2);
    await delay(1000);
    await successor.locator("#end-take").press("Enter");
    await successor.waitForURL(/\/review\?id=/);
    await secondPage.goto(successor.url());
    await secondPage.waitForURL(/\/review\?id=/);
    await secondPage.locator("#review-content").waitFor({state: "visible"});
    const reviewId = new URL(secondPage.url()).searchParams.get("id");
    const guided = await (await secondAccount.request.get(base + "/api/takes/" + reviewId)).json();
    assert.equal(guided.snapshot.mode, "personal-guide");
    assert.equal(guided.snapshot.guidance_version, "rope-guide-v3");
    assert.equal(guided.snapshot.rhythm_target, "free");
    assert.ok(guided.events.some(event => event.kind === "guide_phase" && event.stage === "settling"));
    assert.ok(guided.receipts.some(item => item.kind === "scheduled"));
    assert.ok(guided.receipts.some(item => item.reason === "muted"));
    const reasons = guided.events.flatMap(item => item.kind === "guidance" ? [item.guidance.reason] : []);
    for (const reason of ["entry", "motion_stopped", "signal_gap", "device_restart", "accent_next_bar"])
      assert.ok(reasons.includes(reason), reason);
    const player = guided.events.filter(item => item.kind === "transport");
    for (const reason of ["pause", "resume", "audio_suspended", "audio_resumed", "controller_disconnected", "controller_reconnected"])
      assert.ok(player.some(item => item.reason === reason), reason);
    const muteEdges = guided.events.filter(item => item.kind === "mute");
    const steadyGrid = guided.events.filter(item => item.kind === "beat" && item.beat.epoch === 0);
    const origin = steadyGrid[0].beat.target_s;
    const period = 60 / steadyGrid[0].beat.drum_bpm;
    for (const item of steadyGrid)
      assert.ok(Math.abs(item.beat.target_s - (origin + (item.beat.number - 1) * period)) < 1e-8);
    const detail = await (await secondAccount.request.get(base + "/api/records/" + reviewId)).json();
    const guide = detail.take.guide;
    const gap = guide.spans.find(item => item.state === "signal_gap");
    const played = guide.beats.filter(beat => beat.time_s >= gap.start_s && beat.time_s < gap.end_s);
    assert.ok(played.length >= 14);
    assert.ok(played.every(beat => beat.status === "scheduled"), JSON.stringify(played));
    for (let i = 1; i < played.length; i++) assert.equal(played[i].number, played[i - 1].number + 1);
    assert.ok(guide.spans.some(span => span.state === "motion_stopped"));
    assert.ok(guide.spans.some(span => span.state === "player_interrupted"));
    assert.ok(detail.take.playback.every(beat => beat.target_s < muteEdges[0].at_s || beat.target_s >= muteEdges[1].at_s));
    const paused = guide.spans.find(span => span.state === "paused");
    const beforePause = detail.take.playback.findLast(beat => beat.target_s < paused.start_s);
    const afterPause = detail.take.playback.find(beat => beat.target_s >= paused.end_s);
    assert.equal(afterPause.number, beforePause.number + 1);
    const duplicateOnset = detail.take.playback.find((beat, i, all) => i && beat.target_s - all[i - 1].target_s < .20);
    assert.equal(duplicateOnset, undefined);
    const [wav] = await Promise.all([secondPage.waitForEvent("download"), secondPage.locator("#review-wav").click()]);
    const wave = await fs.readFile(await wav.path());
    const rate = wave.readUInt32LE(24);
    const peak = (at, duration) => {
      let max = 0;
      for (let i = Math.round(at * rate); i < Math.round((at + duration) * rate); i++)
        max = Math.max(max, Math.abs(wave.readInt16LE(44 + i * 2)));
      return max;
    };
    for (const beat of played) {
      assert.ok(peak(beat.time_s, .045) > 5000, "kick transient is audible in the rendered WAV");
      assert.ok(peak(beat.time_s + .08, .045) < peak(beat.time_s, .045), "kick peaks near its planned onset");
    }
    console.log("UDP blackout:", played.length, "consecutive main pulses with receipts and WAV transients");
    await secondPage.locator("#review-focus").click();
    const selected = new URL(secondPage.url()).searchParams.get("t");
    assert.ok(Number(selected) > 0);
    await secondPage.locator("#review-assessment summary").click();
    await secondPage.locator('input[name="comfort"]').fill("8");
    await secondPage.getByRole("button", {name: "保存感受"}).click();
    await waitText(secondPage, "#assessment-message", "运动感受已保存");
    await secondPage.reload();
    await secondPage.locator("#review-content").waitFor({state: "visible"});
    assert.equal(new URL(secondPage.url()).searchParams.get("t"), selected);
    assert.equal(await secondPage.locator('input[name="comfort"]').inputValue(), "8");
    assert.ok(Math.abs(Number(await secondPage.locator("#review-seek").inputValue()) - Number(selected)) < .011);
    await secondPage.locator("#review-play").click();
    await secondPage.waitForFunction(() => !document.querySelector("#review-audio").paused);
    if (output) {
      await secondPage.screenshot({path: path.join(output, "guided-review.png"), fullPage: true, animations: "disabled"});
      await secondPage.setViewportSize({width: 320, height: 720});
      assert.ok(await secondPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await secondPage.screenshot({path: path.join(output, "guided-review-mobile.png"), fullPage: true, animations: "disabled"});
      await secondPage.setViewportSize({width: 1360, height: 880});
    }
    const records = await (await secondAccount.request.get(base + "/api/rhythms?sport=jump-rope")).json();
    assert.deepEqual(records.map(row => row.id), [reviewId]);
    const portrait = await (await secondAccount.request.get(base + "/api/rhythms/" + reviewId)).json();
    assert.equal(portrait.guidance, "rope-guide-v3");
    assert.equal(detail.baseline.trend.status, "cold");

    await secondPage.locator("#review-edit").click();
    await waitText(secondPage, "#work-meta", "现场版");
    await secondPage.locator("#save-version").click();
    await waitText(secondPage, "#work-status", "已保存新版本");
    const rangeEnd = secondPage.locator("#range-end");
    const revisionDuration = Number(await rangeEnd.getAttribute("max"));
    assert.ok(revisionDuration > 1.04, "the saved version needs enough audio to trim from one second");
    await secondPage.locator("#range-start").fill("1");
    await rangeEnd.fill(String(Math.min(6, revisionDuration)));
    await secondPage.locator("#save-version").click();
    await waitText(secondPage, "#work-status", "已保存新版本");
    await secondPage.locator("#linked-record").click();
    await secondPage.locator("#review-versions a").nth(2).waitFor();
    assert.equal((await (await secondAccount.request.get(base + "/api/records?sport=jump-rope")).json()).length, 1);
    assert.equal((await (await secondAccount.request.get(base + "/api/rhythms?sport=jump-rope")).json()).length, 1);
    await secondPage.goto(base + "/records?sport=jump-rope");
    await secondPage.locator(".record-slip").first().waitFor();
    assert.equal(await secondPage.locator(".record-slip").count(), 1);
    await secondPage.locator(".record-slip").first().press("Enter");
    await secondPage.waitForURL(/\/review\?id=/);
    assert.equal(new URL(secondPage.url()).searchParams.get("id"), reviewId);
    await secondPage.locator("#review-content").waitFor();
    await secondPage.locator("#review-back").click();
    await secondPage.waitForURL(/\/records\?/);
    assert.equal(new URL(secondPage.url()).searchParams.get("sport"), "jump-rope");

    source.running();
    const runs = [];
    for (let i = 0; i < 2; i++) {
      if (i === 1) await secondPage.addInitScript(() => {
        if (location.pathname !== "/") return;
        const resume = AudioContext.prototype.resume;
        AudioContext.prototype.resume = function () {
          AudioContext.prototype.resume = resume;
          return Promise.reject(new DOMException("Autoplay is blocked", "NotAllowedError"));
        };
      });
      await secondPage.goto(base + "/");
      await secondPage.locator("#recent-link").waitFor();
      await delay(500);
      await secondPage.locator('[data-motion-sport="running"]').press("Enter");
      if (i === 1) {
        await waitText(secondPage, "#start-take", "启用声音并开始");
        await secondPage.locator("#sound-options > summary").click();
        await secondPage.locator("#rope-mode").selectOption("motion");
        await secondPage.getByRole("button", {name: "定目标跑"}).click();
        await secondPage.getByRole("button", {name: "400 米", exact: true}).click();
        await secondPage.locator("#start-take:visible:not(:disabled)").press("Enter");
      }
      await secondPage.locator("#active-motion").waitFor({state: "visible"});
      assert.ok(await secondPage.locator("#run-print").isVisible());
      await waitText(secondPage, "#motion-status", i ? "音乐跟随中" : "音乐播放中");
      if (!i) await waitText(secondPage, "#live-rhythm-cue", "柔性磨合");
      await waitText(secondPage, "#live-unit", "步/分");
      await secondPage.waitForFunction(() => /^\d+$/.test(document.querySelector("#live-tempo").textContent));
      if (!i && output) await secondPage.screenshot({path: path.join(output, "running-live.png"), fullPage: true, animations: "disabled"});
      await delay(1200);
      await secondPage.locator("#end-take").press("Enter");
      await secondPage.waitForURL(/\/review\?id=/);
      await waitText(secondPage, "#review-title", "跑步复盘");
      await waitText(secondPage, "#review-pairing", "摆臂");
      const runId = new URL(secondPage.url()).searchParams.get("id");
      const run = await (await secondAccount.request.get(base + "/api/takes/" + runId)).json();
      assert.ok(run.receipts.some(receipt => receipt.kind === "scheduled"));
      assert.equal(run.snapshot.guidance_version, i ? undefined : "run-guide-v1");
      assert.equal(run.snapshot.rhythm_target, i ? "planned" : "free");
      assert.equal(run.snapshot.running_target.plan_known, Boolean(i));
      runs.push(runId);
    }
    await secondPage.locator("#review-compare").click();
    await waitText(secondPage, "#comparison-delta", "相对");
    await secondPage.getByRole("link", {name: "打开参照运动与音乐 ↗"}).click();
    assert.equal(new URL(secondPage.url()).searchParams.get("id"), runs[0]);
    await secondPage.locator("#review-edit").click();
    await waitText(secondPage, "#work-legend", "步/分");
    assert.ok(!(await secondPage.locator("#work-legend").textContent()).includes("跳/分"));
    if (output) {
      await secondPage.goto(base + "/records");
      await secondPage.locator(".record-slip").nth(2).waitFor();
      await secondPage.screenshot({path: path.join(output, "records.png"), fullPage: true, animations: "disabled"});
    }
    await secondAccount.close();
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(outside, []);
    console.log("Live software receipts:", scheduled.length, "scheduled", log.receipts.length, "total");
  } finally {
    source.stop();
    await browser.close();
  }
});

test("Studio progressive running and effective-progress review", {skip: !base, timeout: 90_000}, async () => {
  const {chromium} = require(modulePath);
  const channel = process.env.BEATDANCE_BROWSER ?? "msedge";
  const browser = await chromium.launch({channel: channel === "chromium" ? undefined : channel, headless: true,
    executablePath: process.env.BEATDANCE_BROWSER_EXE});
  const context = await browser.newContext({viewport: {width: 1280, height: 840}});
  const page = await context.newPage();
  await page.addInitScript(() => {
    const timestamp = AudioContext.prototype.getOutputTimestamp;
    window.studioAudioTimes = [];
    AudioContext.prototype.getOutputTimestamp = function () {
      const stamp = timestamp.call(this);
      window.studioAudioTimes.push({now: performance.now() / 1000, current: this.currentTime,
        timestamp: stamp.performanceTime / 1000, context: stamp.contextTime,
        baseLatency: this.baseLatency, outputLatency: this.outputLatency, state: this.state});
      if (window.studioAudioTimes.length > 15) window.studioAudioTimes.shift();
      return stamp;
    };
  });
  const source = await udpMotion();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const visibleText = (page, selector, text) => page.waitForFunction(
    ([selector, text]) => document.querySelector(selector)?.textContent.includes(text), [selector, text], {timeout: 10_000});
  try {
    await page.goto(base + "/account");
    await page.locator('[data-action="register"]').click();
    await page.locator("#login").fill("progressive-" + process.pid);
    await page.locator("#password").fill("browser-test-password");
    await page.locator("#account-submit").click();
    await page.locator("#after-account").click();
    await page.waitForURL(base + "/");

    const {token} = await (await context.request.get(base + "/api/session")).json();
    let target, peer;
    for (let index = 0; index < 4; index++) {
      const rows = ["segment,time,ax,ay,az,gx,gy,gz"];
      for (let seq = 0; seq < 2520; seq++) {
        const time = seq / 60, period = .36 + index * .004, phase = time % period;
        const moving = time < 16 || time >= 24;
        const impact = moving && .06 < phase && phase < .13;
        rows.push([0, time, 0, 0, impact ? 4.6 : 1, 0, 135 * Math.sin(Math.PI * time / period), 0].join(","));
      }
      const started = new Date(Date.now() - (4 - index) * 86_400_000).toISOString();
      const response = await context.request.post(base + "/api/rhythms/import", {
        headers: {"X-Studio-Token": token},
        data: {sport: "running", started, csv: Buffer.from(rows.join("\n")).toString("base64")},
      });
      assert.ok(response.ok(), await response.text());
      peer = target;
      target = (await response.json()).id;
    }
    await page.goto(base + "/review?id=" + peer);
    await visibleText(page, "#review-trend-note", "样本积累中（2/3）");
    await page.goto(base + "/review?id=" + target + "&t=7");
    await page.locator("#review-overlay").selectOption("personal");
    await page.locator("#review-axis").selectOption("relative");
    assert.equal(await page.locator("#review-seek").inputValue(), "7");
    const chart = await page.locator("#review-chart").boundingBox();
    await page.locator("#review-chart").click({position: {x: chart.width / 2, y: 30}});
    const position = Number(await page.locator("#review-seek").inputValue());
    assert.ok(position > 23 && position < 28, "effective halfway maps to real time after the stop: " + position);
    await page.goto(base + "/rhythms?id=" + target + "&compare=" + peer);
    await page.locator("#motion-align").selectOption("relative");
    await page.locator("#portrait-overlay").selectOption("personal");
    await visibleText(page, "#portrait-trend-note", "3 次相近时长记录");

    source.running();
    await page.goto(base + "/live?sport=running&device=1");
    await page.locator("#bind").fill("127.0.0.1");
    await page.locator("#port").fill(String(source.port));
    await page.locator("#listen").click();
    await page.locator("#claim").click();
    assert.equal(await page.getByRole("button", {name: "自由跑（不设终点）"}).getAttribute("aria-pressed"), "true");
    assert.ok(await page.locator("#running-plan").isHidden());
    await page.getByRole("button", {name: "定目标跑"}).click();
    await page.getByRole("button", {name: "20 分钟", exact: true}).click();
    assert.equal(await page.locator("#run-minutes").inputValue(), "20");
    await page.getByRole("button", {name: "400 米", exact: true}).click();
    await page.locator("#run-estimate").waitFor({state: "visible"});
    await page.locator("#run-minutes").fill("11");
    await page.locator("#run-seconds").fill("5");
    await page.locator("#start-take:visible:not(:disabled)").click();
    await visibleText(page, "#live-rhythm-cue", "柔性磨合");
    await page.locator(".activity-options summary").click();
    const [stage] = await Promise.all([page.waitForEvent("popup"), page.locator("#project").click()]);
    await visibleText(stage, "#stage-rhythm-cue", "稳定引导");
    const waitForForecast = () => page.waitForFunction(
      () => document.querySelector("#rhythm-detail")?.textContent.includes("今日偏移"),
      undefined, {timeout: 18_000});
    await waitForForecast();
    source.streaming(false);
    await visibleText(stage, "#stage-rhythm-cue", "停顿保拍");
    await delay(8100);
    source.streaming(true);
    await visibleText(stage, "#stage-rhythm-cue", "稳定引导");
    await waitForForecast();
    const audioTimes = await page.evaluate(() => window.studioAudioTimes);
    await page.locator("#end-take").click();
    await page.waitForURL(/\/review\?id=/);
    await visibleText(page, "#review-title", "跑步复盘");
    const key = new URL(page.url()).searchParams.get("id");
    const take = await (await context.request.get(base + "/api/takes/" + key)).json();
    assert.equal(take.snapshot.guidance_version, "run-guide-v1");
    assert.equal(take.snapshot.rhythm_target, "planned");
    assert.equal(take.snapshot.running_target.distance_m, 400);
    assert.equal(take.snapshot.running_target.duration_s, 665);
    const detail = await (await context.request.get(base + "/api/records/" + key)).json();
    const guide = detail.take.guide;
    const gap = guide.spans.find(span => span.state === "signal_gap");
    assert.ok(gap.end_s - gap.start_s >= 8);
    const pulses = guide.beats.filter(beat => gap.start_s <= beat.time_s && beat.time_s < gap.end_s);
    assert.ok(pulses.length >= 20 && pulses.every(beat => beat.status === "scheduled"),
      JSON.stringify({audioTimes, beats: pulses.slice(-3), results: take.receipts.slice(-3)}));
    assert.ok(pulses.every((beat, i) => i === 0 || beat.number === pulses[i - 1].number + 1));
    assert.ok(guide.forecasts.length >= 1);
    assert.deepEqual(errors, []);
    console.log("Running UDP blackout:", pulses.length, "consecutive scheduled main beats");
  } finally {
    source.stop();
    await browser.close();
  }
});
