Liquid Glass UI is vendored under src/components/liquid-glass from
https://github.com/bilalgursen/liquid-glass/tree/eb79ea775ff7f099145a2731c4468dc756337fbf/src/components/liquid-glass
under LICENSE-liquid-glass. Keep index.ts and its transitive imports byte-identical.
The Studio adapter lives in src/mobile.tsx. Build from web with npm ci and npm run build.
On a kit upgrade check the GLASS_CSS style hash in server.py against the browser CSP report.
