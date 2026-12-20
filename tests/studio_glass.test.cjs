// Use a disposable Studio server. The public home page requires no device or account.
const assert = require("node:assert/strict");
const test = require("node:test");
const base = process.env.BEATDANCE_TEST_URL;

test("Onyx glass controls stay aligned and restore desktop controls on resize", {skip: !base}, async () => {
  const {chromium} = require(process.env.BEATDANCE_PLAYWRIGHT ?? "playwright");
  const browser = await chromium.launch({executablePath: process.env.BEATDANCE_BROWSER_EXE});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 800}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", entry => {
      if (entry.text().includes("Content Security Policy")) errors.push(entry.text());
    });
    await page.goto(base + "/");
    for (const width of [320, 375, 393, 430, 1280, 320]) {
      await page.setViewportSize({width, height: 800});
      if (width > 760) {
        await page.locator(".glass-root").first().waitFor({state: "detached"});
        assert.ok(await page.locator("#home-audition").isVisible());
        assert.equal(await page.locator(".mast nav a:visible").count(), 3);
        continue;
      }
      const play = page.locator(".glass-play button");
      await play.waitFor();
      await page.locator(".glass-dock a").first().waitFor();
      assert.equal(await page.locator("nav a:visible").count(), 3);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const poster = await page.locator(".sample-print").boundingBox();
      const button = await play.boundingBox();
      assert.ok(button.x >= poster.x && button.y >= poster.y);
      assert.ok(button.x + button.width <= poster.x + poster.width);
      assert.ok(button.y + button.height <= poster.y + poster.height);
      await play.click({trial: true});
      await page.locator('.glass-dock a[href="/records"]').click({trial: true});
    }
    const background = () => page.locator(".sample-print").evaluate(el => getComputedStyle(el).backgroundImage);
    await page.emulateMedia({reducedMotion: "reduce"});
    assert.match(await background(), /waves-still\.svg/);
    await page.emulateMedia({reducedMotion: "no-preference"});
    assert.match(await background(), /onyx-waves\.svg/);
    await page.evaluate(() => document.documentElement.dataset.motion = "reduce");
    assert.match(await background(), /waves-still\.svg/);
    for (const name of ["waves", "steps", "stride", "orbits", "tab-0", "tab-1", "tab-2"]) {
      const [animated, still] = await Promise.all([
        page.request.get(base + "/onyx-" + name + ".svg"),
        page.request.get(base + "/dist/" + name + "-still.svg"),
      ]);
      assert.ok(animated.ok() && still.ok(), name);
      assert.match(await animated.text(), /<animate/);
      assert.doesNotMatch(await still.text(), /<animate/);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});
