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
  let seq = 0, quiet = false, running = false;
  const began = performance.now();
  const send = () => {
    const elapsed = performance.now() - began;
    const phase = elapsed * Math.PI * 2 * 112 / 60_000;
    const ax = quiet || running ? 0 : .16 * Math.sin(phase);
    const stride = elapsed % 360;
    const az = quiet ? 1 : running ? (60 < stride && stride < 130 ? 4.6 : 1) : 1.35 + .95 * Math.cos(phase);
    const gx = quiet || running ? 0 : 200 * Math.sin(phase);
    const gy = quiet ? 0 : running ? 135 * Math.sin(elapsed * Math.PI * 2 / 720) : 56 * Math.cos(phase);
    socket.send(JSON.stringify({v: 1, seq, t_us: Math.round(elapsed * 1000), ax, ay: 0, az, gx, gy, gz: 0}), port, "127.0.0.1");
    seq += 1;
  };
  const timer = setInterval(send, 15);
  return {port, running: () => {running = true;}, quiet: enabled => {quiet = enabled;},
    stop: () => {clearInterval(timer); socket.close();}};
}

test("Studio desktop browser: offline edit, live recording, read-only stage, and backup", {skip: !base, timeout: 90_000}, async () => {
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
  const errors = page => page.on("pageerror", error => pageErrors.push(error.message));
  const page = await context.newPage();
  errors(page);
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
  try {
    await register(page, "browser-a-" + process.pid);
    const secondAccount = await browser.newContext();
    const secondPage = await secondAccount.newPage();
    errors(secondPage);
    await register(secondPage, "browser-b-" + process.pid);
    assert.deepEqual(await (await secondAccount.request.get(base + "/api/works")).json(), []);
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
    for (const route of ["/live", "/stage", "/works", "/rhythms", "/settings", "/"]) {
      await page.goto(base + route);
      await page.waitForFunction(theme => document.documentElement.dataset.theme === theme, chosenTheme);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), route);
      if (route !== "/stage") {
        await page.locator("#logout").waitFor();
        const brand = await page.locator(".top .brand").boundingBox();
        const actions = await page.locator(".account-actions").boundingBox();
        assert.ok(brand.x + brand.width <= actions.x, "mobile header " + route);
      }
    }
    await page.setViewportSize({width: 1360, height: 880});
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

    await page.goto(base + "/live");
    await waitText(page, "#live-connection", "本机已连接");
    await page.locator("#take-control").click();
    await waitText(page, "#control-status", "本页可演奏");
    await page.locator("#port").fill(String(source.port));
    await page.locator("#listen").click();
    await page.locator("#claim").click();
    const other = await context.newPage();
    errors(other);
    await other.goto(base + "/live");
    await waitText(other, "#control-status", "设备使用中");
    assert.equal(await other.locator("#audition").isDisabled(), true);
    await page.bringToFront();
    await page.locator("#start-take").click();
    const [stage] = await Promise.all([page.waitForEvent("popup"), page.locator("#project").click()]);
    errors(stage);
    await stage.waitForURL(/\/stage\?key=/);
    assert.equal(await stage.locator("audio, #take-control").count(), 0);
    await secondPage.goto(stage.url());
    await waitText(secondPage, "#stage-state", "投屏已结束");
    await waitText(page, "#live-state", "锁拍");
    await waitText(stage, "#stage-state", "锁拍");
    await stage.waitForFunction(() => /^\d+$/.test(document.querySelector("#stage-tempo").textContent), undefined, {polling: 100});
    await page.locator("#mark-take").click();
    await delay(1400);
    source.quiet(true);
    await waitText(page, "#live-state", "休止");
    source.quiet(false);
    await waitText(page, "#live-state", "锁拍");
    await delay(1400);
    await page.locator("#end-take").click();
    await waitText(page, "#live-message", "已保存");
    const [logFile] = await Promise.all([page.waitForEvent("download"),
      page.getByRole("button", {name: "事件与回执", exact: true}).first().click()]);
    const log = JSON.parse(await fs.readFile(await logFile.path()));
    const scheduled = log.receipts.filter(receipt => receipt.kind === "scheduled");
    assert.ok(scheduled.length >= 2, JSON.stringify(log.receipts));
    assert.ok(log.events.some(event => event.kind === "mark"));
    const targets = log.events.filter(event => event.kind === "beat").map(event => event.target_mono);
    assert.ok(targets.every((target, i) => i === 0 || target - targets[i - 1] > .2));
    await page.getByRole("button", {name: "打开为作品", exact: true}).first().click();
    await page.waitForURL(/\/works\?id=/);
    await waitText(page, "#work-meta", "现场版");
    const privateWork = new URL(page.url()).searchParams.get("id");
    const privateRecord = new URL(await page.locator("#linked-record").getAttribute("href"), base).searchParams.get("id");
    assert.equal((await secondAccount.request.get(base + "/api/works/" + privateWork)).status(), 404);
    assert.equal((await secondAccount.request.get(base + "/api/rhythms/" + privateRecord + "/raw")).status(), 404);
    await page.locator("#linked-record").click();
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
    await page.locator("#record-table button").first().click();
    await waitText(page, "#record-title", "跳绳");
    page.once("dialog", dialog => dialog.accept());
    await page.locator("#delete-record").click();
    await waitText(page, "#rhythm-status", "没有符合条件");
    assert.ok(!(await checkDownload("#rhythm-export", ".csv", "\ufeff")).toString().includes(privateRecord));
    await waitText(stage, "#stage-state", "投屏已结束");

    await page.goto(base + "/settings");
    await checkDownload("#backup", ".zip", "PK");
    await page.locator("#hide-lamps").check();
    if (output) {
      await page.bringToFront();
      await page.setViewportSize({width: 390, height: 844});
      await page.screenshot({path: path.join(output, "settings-mobile.png")});
      await page.setViewportSize({width: 1360, height: 880});
    }
    await page.goto(base + "/stage");
    assert.equal(await page.locator("#stage-lamps").evaluate(node => getComputedStyle(node).visibility), "hidden");
    await page.goto(base + "/");
    await page.locator("#logout").click();
    await page.waitForURL(base + "/account");
    await other.waitForURL(base + "/account");
    assert.equal((await context.request.get(base + "/api/works/" + privateWork)).status(), 401);
    source.running();
    await secondPage.goto(base + "/live?sport=running");
    await waitText(secondPage, "#live-connection", "本机已连接");
    assert.ok(await secondPage.locator("#run-print").isVisible());
    await secondPage.locator("#motion-cue").click();
    await secondPage.waitForFunction(() => document.querySelector("#motion-primer").dataset.cue === "play");
    await secondPage.locator("#take-control").click();
    await waitText(secondPage, "#control-status", "本页可演奏");
    await secondPage.locator("#port").fill(String(source.port));
    await secondPage.locator("#listen").click();
    await secondPage.locator("#claim").click();
    await secondPage.locator("#run-trial").click();
    await waitText(secondPage, "#live-count", "试跑");
    await secondPage.locator("#run-trial").click();
    await secondPage.locator("#start-take").click();
    await waitText(secondPage, "#live-state", "锁拍");
    await waitText(secondPage, "#live-unit", "步/分");
    await delay(900);
    await secondPage.locator("#end-take").click();
    await secondPage.getByRole("button", {name: "打开为作品", exact: true}).first().click();
    await waitText(secondPage, "#work-legend", "步/分");
    assert.ok(!(await secondPage.locator("#work-legend").textContent()).includes("跳/分"));
    await secondAccount.close();
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(outside, []);
    console.log("Live software receipts:", scheduled.length, "scheduled", log.receipts.length, "total");
  } finally {
    source.stop();
    await browser.close();
  }
});
