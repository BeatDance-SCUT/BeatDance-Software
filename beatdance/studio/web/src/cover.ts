// Render a ribbed tubular knot once. Playback motion uses compositor transforms.
export function drawCover(canvas: HTMLCanvasElement) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  type Vec = [number, number, number];
  const tau = Math.PI * 2;
  const center = (t: number): Vec => [
    (1.32 + 0.57 * Math.cos(3 * t)) * Math.cos(2 * t),
    (1.32 + 0.57 * Math.cos(3 * t)) * Math.sin(2 * t),
    0.68 * Math.sin(3 * t),
  ];
  const unit = ([x, y, z]: Vec): Vec => {
    const d = Math.hypot(x, y, z);
    return [x / d, y / d, z / d];
  };
  const cross = (a: Vec, b: Vec): Vec => [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
  const rotate = ([x, y, z]: Vec): Vec => {
    const yy = y * 0.84 - z * 0.543,
      zz = y * 0.543 + z * 0.84;
    return [x * 0.94 - yy * 0.342, x * 0.342 + yy * 0.94, zz];
  };
  const rings = 240,
    sides = 44;
  const mesh = Array.from({ length: rings }, (_, ring) => {
    const t = (tau * ring) / rings;
    const p = center(t),
      next = center(t + 0.0001);
    const tangent = unit([next[0] - p[0], next[1] - p[1], next[2] - p[2]]);
    const a = unit(cross(tangent, [0, 0, 1]));
    const b = cross(tangent, a);
    return Array.from({ length: sides }, (_, side) => {
      const angle = (side * tau) / sides;
      const n = a.map(
        (v, i) => v * Math.cos(angle) + b[i] * Math.sin(angle),
      ) as Vec;
      const xyz = rotate(p.map((v, i) => v + 0.345 * n[i]) as Vec);
      return {
        x: 375 + xyz[0] * 146,
        y: 255 - xyz[1] * 131,
        z: xyz[2],
        n: rotate(n),
      };
    });
  });
  const faces = mesh
    .flatMap((ring, i) =>
      ring.map((v, j) => {
        const next = mesh[(i + 1) % rings],
          k = (j + 1) % sides;
        const vertices = [v, next[j], next[k], ring[k]];
        const [nx, ny, nz] = v.n;
        const light = Math.max(0, -0.42 * nx + 0.66 * ny + 0.62 * nz);
        const edge = Math.pow(1 - Math.abs(nz), 2.8);
        const glint = Math.pow(
          Math.max(0, -0.29 * nx + 0.41 * ny + 0.867 * nz),
          12,
        );
        const rib = Math.cos((i * Math.PI) / 2) * 3;
        const hue = 248 + 44 * nx + 20 * ny + 13 * Math.sin((i * tau) / rings);
        const lum = Math.min(
          97,
          20 + 41 * light + 29 * glint + 25 * edge + rib,
        );
        return {
          vertices,
          depth: vertices.reduce((s, p) => s + p.z, 0),
          color: "hsl(" + hue + " 88% " + lum + "%)",
        };
      }),
    )
    .sort((a, b) => a.depth - b.depth);
  for (const face of faces) {
    ctx.beginPath();
    for (const [i, p] of face.vertices.entries()) {
      if (i === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    }
    ctx.closePath();
    ctx.fillStyle = ctx.strokeStyle = face.color;
    ctx.lineWidth = 0.8;
    ctx.fill();
    ctx.stroke();
  }
}
