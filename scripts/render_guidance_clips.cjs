// Render the paired offline plans through Studio's Web Audio engine.
const {spawnSync} = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");

async function main() {
  const [url, plans, output] = process.argv.slice(2);
  if (!url || !plans || !output) {
    throw new Error("Usage: node scripts/render_guidance_clips.cjs STUDIO_URL PLAN_DIR OUTPUT_DIR");
  }
  const {chromium} = require(process.env.BEATDANCE_PLAYWRIGHT ?? "playwright");
  const browser = await chromium.launch({channel: process.env.BEATDANCE_BROWSER ?? "msedge", headless: true});
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), "beatdance-guide-"));
  try {
    const page = await browser.newPage({acceptDownloads: true});
    await page.goto(url);
    await fs.mkdir(output, {recursive: true});
    for (const name of (await fs.readdir(plans)).filter(item => item.endsWith(".json")).sort()) {
      const plan = JSON.parse(await fs.readFile(path.join(plans, name), "utf8"));
      const [download] = await Promise.all([page.waitForEvent("download"), page.evaluate(async data => {
        const {renderWav} = await import("/dist/audio.js");
        const url = URL.createObjectURL(await renderWav(data.beats, data.duration, data.song ?? false));
        const link = document.createElement("a");
        link.href = url;
        link.download = "guide.wav";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }, plan)]);
      const wav = path.join(scratch, "guide.wav");
      await download.saveAs(wav);
      const target = path.join(output, name.replace(/\.json$/, ".mp3"));
      const encode = spawnSync("ffmpeg", ["-v", "error", "-y", "-i", wav, "-ac", "1", "-b:a", "64k", target], {encoding: "utf8"});
      if (encode.error || encode.status !== 0) throw new Error(encode.error ?? encode.stderr);
      await fs.unlink(wav);
    }
  } finally {
    await browser.close();
    await fs.unlink(path.join(scratch, "guide.wav")).catch(error => {if (error.code !== "ENOENT") throw error;});
    await fs.rmdir(scratch);
  }
}

main().catch(error => {console.error(error.message); process.exitCode = 1;});
