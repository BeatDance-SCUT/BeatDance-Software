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
  let seq = 0, quiet = false;
  const began = performance.now();
  const send = () => {
    const elapsed = performance.now() - began;
    const phase = elapsed * Math.PI * 2 * 112 / 60_000;
    const ax = quiet ? 0 : .16 * Math.sin(phase);
    const az = quiet ? 1 : 1.35 + .95 * Math.cos(phase);
    const gx = quiet ? 0 : 200 * Math.sin(phase);
    const gy = quiet ? 0 : 56 * Math.cos(phase);
    socket.send(JSON.stringify({v: 1, seq, t_us: Math.round(elapsed * 1000), ax, ay: 0, az, gx, gy, gz: 0}), port, "127.0.0.1");
    seq += 1;
  };
  const timer = setInterval(send, 15);
  return {port, quiet: enabled => {quiet = enabled;}, stop: () => {clearInterval(timer); socket.close();}};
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
    assert.equal(data.subarray(0, prefix.length).toString(), prefix);
    if (output) await file.saveAs(path.join(output, file.suggestedFilename()));
    return data;
  };
  const waitText = (page, selector, expected) => page.waitForFunction(
    ([id, text]) => document.querySelector(id)?.textContent.includes(text), [selector, expected], {timeout: 15_000, polling: 100});
  const source = await udpMotion();
  try {
    await page.goto(base + "/");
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
    for (const route of ["/live", "/stage", "/works", "/settings", "/"]) {
      await page.goto(base + route);
      await page.waitForFunction(theme => document.documentElement.dataset.theme === theme, chosenTheme);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), route);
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
    await waitText(other, "#control-status", "本页只读");
    assert.equal(await other.locator("#audition").isDisabled(), true);
    const stage = await context.newPage();
    errors(stage);
    await stage.goto(base + "/stage");
    assert.equal(await stage.locator("audio, #take-control").count(), 0);
    await page.bringToFront();
    await page.locator("#start-take").click();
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

    await page.goto(base + "/settings");
    await checkDownload("#backup", ".zip", "PK");
    await page.locator("#hide-lamps").check();
    await page.goto(base + "/stage");
    assert.equal(await page.locator("#stage-lamps").evaluate(node => getComputedStyle(node).visibility), "hidden");
    if (output) {
      await page.screenshot({path: path.join(output, "stage-desktop.png")});
      await page.setViewportSize({width: 390, height: 844});
      await page.goto(base + "/settings");
      await page.screenshot({path: path.join(output, "settings-mobile.png")});
    }
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(outside, []);
    console.log("Live software receipts:", scheduled.length, "scheduled", log.receipts.length, "total");
  } finally {
    source.stop();
    await browser.close();
  }
});
