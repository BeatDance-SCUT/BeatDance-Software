import { build } from 'esbuild'
import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const out = resolve(process.argv[2] ?? 'dist')
process.chdir(fileURLToPath(new URL('..', import.meta.url)))
const run = (...args) => execFileSync(process.execPath, args, { stdio: 'inherit' })
run('node_modules/typescript/bin/tsc', '-p', 'glass')
await build({
  absWorkingDir: process.cwd(), entryPoints: ['glass/src/mobile.tsx'],
  tsconfig: 'glass/tsconfig.json',
  bundle: true, minify: true, format: 'esm', target: 'es2022',
  outfile: resolve(out, 'glass.js')
})
// SVG image timelines are independent of the page's reduced-motion CSS.
for (const name of ['waves', 'stride', 'orbits', 'steps', 'tab-0', 'tab-1', 'tab-2']) {
  const art = readFileSync(`onyx-${name}.svg`, 'utf8')
  writeFileSync(resolve(out, `${name}-still.svg`), art.replace(/<animate(?:Transform|Motion)?\s[^>]*\/>/g, ''))
}
run('node_modules/@tailwindcss/cli/dist/index.mjs', '-i', 'glass/mobile.css',
    '-o', resolve(out, 'glass.css'), '--minify')
