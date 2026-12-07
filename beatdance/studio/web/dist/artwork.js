const tau = Math.PI * 2;
function disc(ctx, x, y, radius, color) {
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, tau);
    ctx.fill();
}
function stroke(ctx, color, weight, points) {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = weight;
    ctx.moveTo(points[0][0], points[0][1]);
    for (const [x, y] of points.slice(1))
        ctx.lineTo(x, y);
    ctx.stroke();
}
/** One jump per incoming beat. Repeated status packets leave the pose alone. */
export function jumpPrint(canvas) {
    const ctx = canvas.getContext("2d");
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let beat;
    let tone = 0;
    let started = 0;
    let period = 500;
    let frame = 0;
    let width = 0, height = 0;
    const palette = { ink: "", paper: "", rope: "", field: "", hot: "", grid: "" };
    function draw(now) {
        cancelAnimationFrame(frame);
        if (!width || !height)
            return;
        const quiet = reduced.matches || document.documentElement.dataset.motion === "reduce";
        const lamps = document.documentElement.dataset.lamps !== "off";
        const elapsed = (now - started) / period;
        const jumping = beat !== undefined && lamps && !quiet && elapsed >= 0 && elapsed < 1;
        const lift = jumping ? Math.sin(elapsed * Math.PI) ** 1.4 : 0;
        ctx.clearRect(0, 0, width, height);
        const scale = Math.min(width / 370, height / 258);
        ctx.save();
        ctx.translate((width - 370 * scale) / 2, (height - 258 * scale) / 2);
        ctx.scale(scale, scale);
        const { ink, paper, rope, field, hot, grid } = palette;
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        // Offset colour plates and registration lines give the silhouette its depth.
        disc(ctx, 193, 117, 100, field);
        ctx.strokeStyle = grid;
        ctx.lineWidth = 1;
        for (let i = 0; i < 4; i++) {
            ctx.beginPath();
            ctx.ellipse(189, 120, 115 + 9 * i, 84 + 6 * i, -.31, 0, tau);
            ctx.stroke();
        }
        for (const x of [31, 339])
            for (const y of [27, 226]) {
                stroke(ctx, grid, 1, [[x - 4, y], [x + 4, y]]);
                stroke(ctx, grid, 1, [[x, y - 4], [x, y + 4]]);
            }
        const dy = lift * 32;
        const x = 182, y = 118 - dy;
        // The rope passes above the head, then beneath the feet during the jump.
        const sweep = jumping ? -Math.cos(elapsed * tau) : -1;
        ctx.beginPath();
        ctx.moveTo(130, y + 16);
        ctx.bezierCurveTo(62, y + 16 + 142 * sweep, 285, y + 16 + 142 * sweep, 242, y + 10);
        ctx.strokeStyle = rope;
        ctx.lineWidth = 4 + (beat === undefined ? 0 : tone * 2);
        ctx.stroke();
        ctx.fillStyle = grid;
        ctx.beginPath();
        ctx.ellipse(188, 205, 39 - lift * 12, 3, 0, 0, tau);
        ctx.fill();
        stroke(ctx, ink, 13, [[x - 1, y + 21], [x - 14, y + 50], [x + 2 + lift * 8, y + 79 - lift * 10]]);
        stroke(ctx, ink, 9, [[x + 2 + lift * 8, y + 79 - lift * 10], [x + 15 + lift * 8, y + 79 - lift * 10]]);
        stroke(ctx, ink, 13, [[x + 11, y + 19], [x + 29, y + 44], [x + 19 - lift * 8, y + 72 - lift * 13]]);
        stroke(ctx, ink, 9, [[x + 19 - lift * 8, y + 72 - lift * 13], [x + 32 - lift * 8, y + 72 - lift * 13]]);
        stroke(ctx, ink, 10, [[x - 3, y - 19], [x - 25, y + 11], [131, y + 16]]);
        stroke(ctx, ink, 10, [[x + 10, y - 16], [x + 35, y + 11], [241, y + 10]]);
        stroke(ctx, hot, 29, [[x + 3, y - 18], [x + 4, y + 15]]);
        disc(ctx, x + 7, y - 47, 14, ink);
        stroke(ctx, paper, 3, [[x - 4, y - 50], [x + 18, y - 54]]);
        for (let i = 0; i < 4; i++) {
            const cx = 144 + 29 * i;
            ctx.fillStyle = beat === i + 1 && lamps ? hot : grid;
            ctx.fillRect(cx, 233, 20, beat === i + 1 && lamps ? 6 : 3);
        }
        ctx.restore();
        if (jumping)
            frame = requestAnimationFrame(draw);
    }
    function refresh() {
        const style = getComputedStyle(canvas);
        for (const key of Object.keys(palette))
            palette[key] = style.getPropertyValue("--print-" + key).trim();
        const rect = canvas.getBoundingClientRect();
        width = rect.width;
        height = rect.height;
        const ratio = Math.min(devicePixelRatio || 1, 2);
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
        draw(performance.now());
    }
    new ResizeObserver(refresh).observe(canvas);
    new MutationObserver(refresh).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-motion", "data-lamps"] });
    reduced.addEventListener("change", refresh);
    return (next, bpm = 120, brightness = 0) => {
        if (next === beat && tone === brightness)
            return;
        if (next !== beat)
            started = performance.now();
        beat = next;
        tone = brightness;
        period = Math.min(900, 60_000 / Math.max(1, bpm));
        draw(performance.now());
    };
}
/** Print the average pace into the grooves and actual beat positions into the outer rim. */
export function recordSleeve(canvas, stats, beats, duration = 0) {
    const ctx = canvas.getContext("2d");
    const size = 192;
    canvas.width = canvas.height = size;
    const tones = ["#ccaaff", "#ff9872", "#a9d9b5", "#e5ce70"];
    const paper = tones[Math.abs(Math.round(stats.bpm ?? 0) + stats.bars) % tones.length];
    ctx.fillStyle = paper;
    ctx.fillRect(0, 0, size, size);
    ctx.save();
    ctx.translate(85, 101);
    disc(ctx, 0, 0, 76, "#262635");
    const grooves = 4 + Math.min(7, Math.floor(stats.bars / 2));
    for (let i = 0; i < grooves; i++) {
        ctx.beginPath();
        ctx.strokeStyle = i % 3 === 0 ? paper : "#656370";
        ctx.lineWidth = i % 3 === 0 ? 2 : 1;
        const offset = (stats.tone?.[1] ?? .5) * i * .34;
        ctx.arc(0, 0, 34 + 38 * i / grooves, offset, offset + tau * .86);
        ctx.stroke();
    }
    disc(ctx, 0, 0, 24, paper);
    disc(ctx, 0, 0, 5, "#262635");
    if (beats && duration > 0) {
        const rim = new Float32Array(96);
        for (const b of beats) {
            if (b.cancelled_s != null)
                continue;
            const i = Math.max(0, Math.min(95, Math.floor(96 * b.target_s / duration)));
            rim[i] = Math.max(rim[i], .18 + b.brightness * .82);
        }
        rim.forEach((strength, i) => {
            if (!strength)
                return;
            const a = tau * i / rim.length;
            stroke(ctx, "#262635", 2, [[78 * Math.cos(a), 78 * Math.sin(a)],
                [(79 + strength * 8) * Math.cos(a), (79 + strength * 8) * Math.sin(a)]]);
        });
    }
    ctx.restore();
    ctx.fillStyle = "#262635";
    for (let i = 0; i < Math.min(12, stats.beats); i++)
        ctx.fillRect(157 + (i % 4) * 5, 7 + Math.floor(i / 4) * 4, 3, 2);
}
