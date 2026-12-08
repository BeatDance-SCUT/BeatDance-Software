"""Generate publication-grade academic SVG figures for BeatDance midterm defense."""

from pathlib import Path
from xml.sax.saxutils import escape
import csv
import xml.etree.ElementTree as ET

from beatdance.studio.running_guide import RunningContinuousGuide

ROOT = Path(__file__).resolve().parents[1]
FIG_DIR = ROOT / "docs" / "reports" / "figures"
BENCH_RUN = ROOT / "results" / "running_twostage_benchmark"

PALETTE = {
    "navy": "#1B365D",
    "blue": "#2E86AB",
    "teal": "#2A9D8F",
    "orange": "#D95F02",
    "purple": "#7570B3",
    "slate": "#6C757D",
    "light_bg": "#F8FAFC",
    "grid": "#E2E8F0",
    "border": "#CBD5E1",
    "text": "#0F172A",
    "muted": "#475569",
}

FONT = "'Segoe UI', 'Microsoft YaHei', 'PingFang SC', Arial, sans-serif"
MONO = "'Cascadia Mono', 'Consolas', monospace"


def svg_header(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{escape(title)}">',
        "<defs>",
        '  <style>',
        f'    text {{ font-family: {FONT}; fill: {PALETTE["text"]}; }}',
        f'    .mono {{ font-family: {MONO}; }}',
        '    .title { font-size: 16px; font-weight: 700; }',
        '    .subtitle { font-size: 11.5px; fill: #475569; }',
        '    .panel-title { font-size: 13px; font-weight: 700; fill: #1B365D; }',
        '    .axis-label { font-size: 11px; font-weight: 600; fill: #334155; }',
        '    .tick { font-size: 10px; fill: #475569; }',
        '    .val { font-size: 9.5px; font-weight: 600; fill: #1E293B; }',
        '    .legend { font-size: 10.5px; fill: #1E293B; }',
        '    .box-title { font-size: 11.5px; font-weight: 700; }',
        '    .box-sub { font-size: 9.5px; fill: #475569; }',
        '  </style>',
        '  <marker id="arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        f'    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="{PALETTE["navy"]}"/>',
        '  </marker>',
        '  <marker id="arrow-dash" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">',
        f'    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="{PALETTE["orange"]}"/>',
        '  </marker>',
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>',
    ]


def write_svg(path, lines):
    lines.append("</svg>")
    text = "\n".join(lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    ET.parse(path)


def generate_fig1_architecture():
    w, h = 1040, 520
    out = svg_header(w, h, "BeatDance Studio 双层基线与连续引导系统架构图")
    out.append(f'<text x="28" y="34" class="title">Fig. 1  BeatDance Studio 双层个人基线与渐进连续引导端到端架构</text>')
    out.append(f'<text x="28" y="54" class="subtitle">实线模块：主线已上线能力（Two-Stage FPCA + EWMA / Progressive Clock / Trend Baseline）   |   虚线模块：分支原型（人机闭环智能引导）</text>')

    # Legend top-right
    out.append(f'<rect x="740" y="18" width="272" height="42" rx="6" fill="{PALETTE["light_bg"]}" stroke="{PALETTE["border"]}"/>')
    out.append(f'<rect x="754" y="31" width="18" height="12" rx="2" fill="#EBF4F8" stroke="{PALETTE["blue"]}" stroke-width="1.5"/>')
    out.append(f'<text x="778" y="41" class="legend">已实装主线模块</text>')
    out.append(f'<rect x="890" y="31" width="18" height="12" rx="2" fill="#FFF7ED" stroke="{PALETTE["orange"]}" stroke-width="1.5" stroke-dasharray="4 2"/>')
    out.append(f'<text x="914" y="41" class="legend">闭环智能引导分支</text>')

    def box(x, y, bw, bh, title, sub_lines, *, fill="#FFFFFF", stroke=PALETTE["navy"], dashed=False):
        dash = ' stroke-dasharray="6 3"' if dashed else ""
        out.append(f'<rect x="{x}" y="{y}" width="{bw}" height="{bh}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.6"{dash}/>')
        out.append(f'<text x="{x + bw/2:.1f}" y="{y + 22}" text-anchor="middle" class="box-title">{escape(title)}</text>')
        for i, line in enumerate(sub_lines):
            out.append(f'<text x="{x + bw/2:.1f}" y="{y + 39 + i * 14}" text-anchor="middle" class="box-sub">{escape(line)}</text>')

    def arrow(x1, y1, x2, y2, *, dashed=False, label="", lx=None, ly=None):
        color = PALETTE["orange"] if dashed else PALETTE["navy"]
        dash = ' stroke-dasharray="5 3"' if dashed else ""
        marker = "url(#arrow-dash)" if dashed else "url(#arrow)"
        out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1.6"{dash} marker-end="{marker}"/>')
        if label:
            tx = (x1 + x2) / 2 if lx is None else lx
            ty = (y1 + y2) / 2 - 6 if ly is None else ly
            out.append(f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="middle" class="val" fill="{color}">{escape(label)}</text>')

    # Zone backgrounds
    out.append(f'<rect x="28" y="76" width="984" height="114" rx="10" fill="#F8FAFC" stroke="{PALETTE["border"]}"/>')
    out.append(f'<text x="44" y="96" class="panel-title">① 赛前阶段：因果历史检索与目标冻结（Pre-Exercise）</text>')

    out.append(f'<rect x="28" y="206" width="984" height="196" rx="10" fill="#F8FAFC" stroke="{PALETTE["border"]}"/>')
    out.append(f'<text x="44" y="226" class="panel-title">② 运动中阶段：单事件源旁路预测 + 独立连续音乐时钟（In-Motion Real-Time Loop）</text>')

    out.append(f'<rect x="28" y="418" width="984" height="84" rx="10" fill="#F8FAFC" stroke="{PALETTE["border"]}"/>')
    out.append(f'<text x="44" y="438" class="panel-title">③ 赛后阶段：基线准入控制、进度归一化复盘与研究归档（Post-Exercise）</text>')

    # Row 1: Pre-exercise
    box(46, 108, 210, 68, "历史记录库 (SQLite)", ["include_in_baseline = 1", "同协议因果截断 (started < cutoff)"], fill="#FFFFFF", stroke=PALETTE["slate"])
    box(296, 108, 230, 68, "两阶段 FPCA 先验拟合", ["巡航水位 + 起动偏移 + 后程形态", "45天时间衰减 + 长度核 + 收缩"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(566, 108, 200, 68, "开练意图与目标胶囊", ["自由 / 定目标 (距离·时长·跳数)", "引导强度: follow / match / push"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(806, 108, 190, 68, "冻结快照 prior_baseline", ["写入 Take.snapshot", "保证事后复盘绝对因果边界"], fill="#EBF4F8", stroke=PALETTE["navy"])
    arrow(256, 142, 296, 142)
    arrow(526, 142, 566, 142)
    arrow(766, 142, 806, 142)

    # Row 2: In-motion
    box(46, 242, 165, 72, "ESP32 腕带 IMU", ["UDP 5005 · 6轴流", "PacketClock + 漂移拟合"], fill="#FFFFFF", stroke=PALETTE["slate"])
    box(246, 242, 185, 72, "动作检测与边界跟踪", ["Loss Longer / 落脚摆臂", "MotionBoundsTracker"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(470, 242, 235, 72, "三段式连续引导时钟", ["listening → settling (≤4 BPM/bar)", "→ guiding (≤2 BPM/bar) ↔ break_hold"], fill="#EBF4F8", stroke=PALETTE["navy"])
    box(748, 242, 248, 72, "WebSocket + WebAudio", ["提前 ~280 ms 排程 + 音频回执", "/live & /stage 轻量非侵入提示"], fill="#EBF4F8", stroke=PALETTE["teal"])
    arrow(211, 278, 246, 278)
    arrow(431, 278, 470, 278, label="确认事件")
    arrow(705, 278, 748, 278, label="25ms tick")

    # Bypass row inside Row 2
    box(246, 330, 240, 60, "旁路预测 LiveRhythm", ["Two-Stage FPCA + EWMA (默认)", "预留纯 NumPy Residual-GRU 接口"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(530, 330, 260, 60, "人机闭环智能引导 (SmartGuide)", ["锁相度 R · 有符号相位 · 顺应度 · MAD", "四象限决策 + 编曲能量协同"], fill="#FFF7ED", stroke=PALETTE["orange"], dashed=True)
    arrow(338, 314, 338, 330)
    arrow(486, 360, 530, 360, dashed=True, label="掉速/偏移")
    arrow(615, 330, 615, 314, dashed=True, label="小节边界限幅目标", lx=675, ly=324)
    arrow(896, 176, 896, 224, label="")
    out.append(f'<path d="M 896 176 L 896 196 L 588 196 L 588 242" fill="none" stroke="{PALETTE["navy"]}" stroke-width="1.5" marker-end="url(#arrow)"/>')
    out.append(f'<text x="742" y="192" text-anchor="middle" class="val" fill="{PALETTE["navy"]}">起动 ±35% 护栏 &amp; 强度目标</text>')

    # Row 3: Post-exercise
    box(46, 446, 220, 46, "结束准入与轻量反馈", ["是否纳入个人基线 · 偏慢/刚好/偏快"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(300, 446, 225, 46, "研究归档自动落盘", ["rhythm_baseline.json + rhythm_round.json"], fill="#FFFFFF", stroke=PALETTE["slate"])
    box(560, 446, 225, 46, "有效进度趋势基线", ["0.70–1.35× 窗口 · Q25–Q75 区间带"], fill="#EBF4F8", stroke=PALETTE["blue"])
    box(820, 446, 176, 46, "/review &amp; /rhythms", ["我的当前基线看板 · 选段回听"], fill="#EBF4F8", stroke=PALETTE["teal"])
    arrow(266, 469, 300, 469)
    arrow(525, 469, 560, 469)
    arrow(785, 469, 820, 469)

    write_svg(FIG_DIR / "fig1_system_architecture.svg", out)


def generate_fig2_running_benchmark():
    with (BENCH_RUN / "holdout_summary.csv").open(encoding="utf-8") as f:
        holdout = {row["model"]: (float(row["next_mae"]), float(row["horizon_mae"])) for row in csv.DictReader(f)}
    with (BENCH_RUN / "lopo_summary.csv").open(encoding="utf-8") as f:
        lopo = {(row["regime"], row["model"]): row for row in csv.DictReader(f)}

    w, h = 1020, 440
    out = svg_header(w, h, "400m Running Two-Stage Baseline Benchmark")
    out.append('<text x="28" y="32" class="title">Fig. 2  400 米跑步两阶段基线与在线预测基准测试结果（MAE，步/分，越低越好）</text>')
    out.append('<text x="28" y="51" class="subtitle">数据来源：results/running_twostage_benchmark/（4 名受试者 × 8 轮，16 轮拟合 / 8 轮验证 / 8 轮严格留出 + 4 折 LOPO）</text>')

    # Panel A: Holdout summary
    px, py, pw, ph = 70, 92, 420, 270
    out.append('<text x="70" y="80" class="panel-title">(a) 8 轮时间留出测试对比（Next 5s vs 5–30s 均值）</text>')
    models = [
        ("v1 FPCA+recent-3", "FPCA + recent-3"),
        ("v1 FPCA+GRU", "FPCA + GRU"),
        ("2-Stage FPCA", "two-stage FPCA"),
        ("2-Stage + EWMA", "two-stage FPCA + EWMA-decay"),
        ("2-Stage + ResGRU", "two-stage FPCA + residual-over-EWMA GRU"),
    ]
    ymax = 3.0
    for tick in [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0]:
        yy = py + ph - (tick / ymax) * ph
        out.append(f'<line x1="{px}" y1="{yy:.1f}" x2="{px + pw}" y2="{yy:.1f}" stroke="{PALETTE["grid"]}" stroke-width="1"/>')
        out.append(f'<text x="{px - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">{tick:.1f}</text>')
    out.append(f'<line x1="{px}" y1="{py}" x2="{px}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<line x1="{px}" y1="{py + ph}" x2="{px + pw}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<text x="24" y="{py + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 24 {py + ph / 2:.1f})" class="axis-label">MAE (steps/min)</text>')

    group_w = pw / len(models)
    bar_w = 24
    for i, (label, key) in enumerate(models):
        nxt, hor = holdout[key]
        cx = px + (i + 0.5) * group_w
        h1 = (nxt / ymax) * ph
        h2 = (hor / ymax) * ph
        x1, x2 = cx - bar_w - 2, cx + 2
        out.append(f'<rect x="{x1:.1f}" y="{py + ph - h1:.1f}" width="{bar_w}" height="{h1:.1f}" rx="2" fill="{PALETTE["blue"]}"/>')
        out.append(f'<text x="{x1 + bar_w/2:.1f}" y="{py + ph - h1 - 4:.1f}" text-anchor="middle" class="val">{nxt:.2f}</text>')
        out.append(f'<rect x="{x2:.1f}" y="{py + ph - h2:.1f}" width="{bar_w}" height="{h2:.1f}" rx="2" fill="{PALETTE["navy"]}"/>')
        out.append(f'<text x="{x2 + bar_w/2:.1f}" y="{py + ph - h2 - 4:.1f}" text-anchor="middle" class="val">{hor:.2f}</text>')
        out.append(f'<text x="{cx:.1f}" y="{py + ph + 16}" text-anchor="middle" class="tick">{escape(label)}</text>')

    # Legend A
    out.append(f'<rect x="290" y="96" width="194" height="36" rx="5" fill="#FFFFFF" stroke="{PALETTE["border"]}"/>')
    out.append(f'<rect x="300" y="106" width="12" height="12" fill="{PALETTE["blue"]}"/>')
    out.append('<text x="318" y="116" class="legend">下一 5s 窗</text>')
    out.append(f'<rect x="394" y="106" width="12" height="12" fill="{PALETTE["navy"]}"/>')
    out.append('<text x="412" y="116" class="legend">5–30s 均值</text>')

    # Panel B: LOPO cold start curve (5-30s horizon MAE)
    qx, qy, qw, qh = 565, 92, 420, 270
    out.append('<text x="565" y="80" class="panel-title">(b) 4 折 LOPO 跨人冷启动演进（5–30s 预测 MAE）</text>')
    ymax_b = 4.5
    for tick in [0.0, 1.0, 2.0, 3.0, 4.0]:
        yy = qy + qh - (tick / ymax_b) * qh
        out.append(f'<line x1="{qx}" y1="{yy:.1f}" x2="{qx + qw}" y2="{yy:.1f}" stroke="{PALETTE["grid"]}" stroke-width="1"/>')
        out.append(f'<text x="{qx - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">{tick:.1f}</text>')
    out.append(f'<line x1="{qx}" y1="{qy}" x2="{qx}" y2="{qy + qh}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<line x1="{qx}" y1="{qy + qh}" x2="{qx + qw}" y2="{qy + qh}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')

    regimes = [("0_personal", "0 轮个人历史\n(纯冷启动)"), ("1_personal", "1 轮个人历史\n(4 轮全覆盖)"), ("2plus_personal", "2+ 轮个人历史\n(24 轮稳定期)")]
    xs = [qx + qw * 0.16, qx + qw * 0.50, qx + qw * 0.84]
    for xi, (reg, lbl) in zip(xs, regimes):
        p1, p2 = lbl.split("\n")
        out.append(f'<text x="{xi:.1f}" y="{qy + qh + 16}" text-anchor="middle" class="tick">{escape(p1)}</text>')
        out.append(f'<text x="{xi:.1f}" y="{qy + qh + 30}" text-anchor="middle" class="tick">{escape(p2)}</text>')

    series = [
        ("v1 FPCA + GRU", "FPCA + GRU", PALETTE["slate"], "5 3"),
        ("2-Stage + recent-3", "two-stage FPCA + recent-3", PALETTE["orange"], "3 3"),
        ("2-Stage + EWMA", "two-stage FPCA + EWMA-decay", PALETTE["blue"], ""),
        ("2-Stage + ResGRU", "two-stage FPCA + residual-over-EWMA GRU", PALETTE["teal"], ""),
    ]
    for name, mkey, color, dash in series:
        pts = []
        for xi, (reg, _) in zip(xs, regimes):
            raw = lopo[(reg, mkey)]["horizon_mae"]
            if raw:
                val = float(raw)
                yy = qy + qh - (val / ymax_b) * qh
                pts.append((xi, yy, val))
        if len(pts) >= 2:
            d_attr = " ".join(f"{'M' if j == 0 else 'L'} {x:.1f} {y:.1f}" for j, (x, y, _) in enumerate(pts))
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            out.append(f'<path d="{d_attr}" fill="none" stroke="{color}" stroke-width="2.4"{dash_attr}/>')
        for idx, (x, y, val) in enumerate(pts):
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="{color}" stroke="#FFFFFF" stroke-width="1.2"/>')
            dy = -9 if name != "2-Stage + EWMA" else 13
            if name == "v1 FPCA + GRU":
                dy = -8
            out.append(f'<text x="{x:.1f}" y="{y + dy:.1f}" text-anchor="middle" class="val" fill="{color}">{val:.2f}</text>')

    # Legend B
    out.append(f'<rect x="690" y="96" width="290" height="72" rx="5" fill="#FFFFFF" stroke="{PALETTE["border"]}"/>')
    for idx, (name, _, color, dash) in enumerate(series):
        ly = 112 + idx * 15
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(f'<line x1="702" y1="{ly - 3}" x2="724" y2="{ly - 3}" stroke="{color}" stroke-width="2.4"{dash_attr}/>')
        out.append(f'<text x="732" y="{ly}" class="legend">{escape(name)}</text>')

    out.append('<text x="28" y="422" class="subtitle">注：v1 FPCA+GRU 在 0 轮个人历史时无法评分 (0/4)，1 轮时仅能评分 2/4 (MAE=3.81)；两阶段模型在 0/1/2+ 轮均实现 100% 轮次覆盖，且残差 GRU 在 0 轮时自动门控为 0。</text>')
    write_svg(FIG_DIR / "fig2_running_twostage_benchmark.svg", out)


def generate_fig3_jumprope_benchmark():
    # Exact values from results/jumprope_twostage_benchmark/REPORT.md
    categories = [
        "Chronological\n(1 round)",
        "Causal-LOO\n(13 rounds)",
        "LOO Cold 0–1\n(10 rounds)",
        "LOO Trip Restart\n(9 rounds)",
    ]
    methods = [
        ("Two-Stage FPCA + GRU (epoch 0 = EWMA)", [19.460, 17.776, 18.112, 23.733], PALETTE["teal"]),
        ("recent-3", [24.320, 16.882, 16.255, 24.735], PALETTE["blue"]),
        ("current-frequency", [22.581, 15.629, 14.928, 19.799], PALETTE["navy"]),
        ("two-stage FPCA only", [22.548, 29.282, 30.530, 28.188], PALETTE["orange"]),
    ]

    w, h = 920, 420
    out = svg_header(w, h, "Jump-Rope Two-Stage Benchmark")
    out.append('<text x="28" y="32" class="title">Fig. 3  跳绳两阶段基线因果回放对比与 GRU 零修正保护机制（MAE，跳/分）</text>')
    out.append('<text x="28" y="51" class="subtitle">数据来源：results/jumprope_twostage_benchmark/REPORT.md（13 轮真实无反馈录段，5 跳窗预测）</text>')

    px, py, pw, ph = 75, 92, 810, 240
    ymax = 35.0
    for tick in [0, 5, 10, 15, 20, 25, 30, 35]:
        yy = py + ph - (tick / ymax) * ph
        out.append(f'<line x1="{px}" y1="{yy:.1f}" x2="{px + pw}" y2="{yy:.1f}" stroke="{PALETTE["grid"]}" stroke-width="1"/>')
        out.append(f'<text x="{px - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">{tick}</text>')
    out.append(f'<line x1="{px}" y1="{py}" x2="{px}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<line x1="{px}" y1="{py + ph}" x2="{px + pw}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<text x="24" y="{py + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 24 {py + ph / 2:.1f})" class="axis-label">MAE (jumps/min)</text>')

    group_w = pw / len(categories)
    bar_w = 32
    gap = 6
    for i, cat in enumerate(categories):
        cx = px + (i + 0.5) * group_w
        total_w = len(methods) * bar_w + (len(methods) - 1) * gap
        start_x = cx - total_w / 2
        for j, (_, vals, color) in enumerate(methods):
            val = vals[i]
            bh = (val / ymax) * ph
            bx = start_x + j * (bar_w + gap)
            by = py + ph - bh
            out.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" rx="2" fill="{color}"/>')
            out.append(f'<text x="{bx + bar_w/2:.1f}" y="{by - 4:.1f}" text-anchor="middle" class="val">{val:.1f}</text>')
        l1, l2 = cat.split("\n")
        out.append(f'<text x="{cx:.1f}" y="{py + ph + 16}" text-anchor="middle" class="tick">{escape(l1)}</text>')
        out.append(f'<text x="{cx:.1f}" y="{py + ph + 30}" text-anchor="middle" class="tick">{escape(l2)}</text>')

    # Legend
    lx = 100
    for idx, (label, _, color) in enumerate(methods):
        x_pos = lx + (idx % 2) * 390
        y_pos = 382 + (idx // 2) * 18
        out.append(f'<rect x="{x_pos}" y="{y_pos - 10}" width="14" height="11" rx="2" fill="{color}"/>')
        out.append(f'<text x="{x_pos + 20}" y="{y_pos}" class="legend">{escape(label)}</text>')

    # Callout box
    out.append(f'<rect x="520" y="96" width="355" height="44" rx="6" fill="#FFF7ED" stroke="{PALETTE["orange"]}"/>')
    out.append('<text x="532" y="114" class="val" fill="#9A3412">关键结论：样本量不足时验证选出 best_epoch = 0，</text>')
    out.append('<text x="532" y="130" class="val" fill="#9A3412">GRU 门控自动退回 EWMA，防止小样本过拟合破坏节拍。</text>')

    write_svg(FIG_DIR / "fig3_jumprope_benchmark.svg", out)


def generate_fig4_progressive_clock():
    guide = RunningContinuousGuide("dnb", prior_median=170.0)
    t = 0.0
    next_step = 0.2
    dt = 0.025
    obs_series = []
    music_series = []
    phase_spans = []
    last_stage = guide.stage
    stage_start = 0.0

    def target_spm(sec):
        if sec < 6.0:
            return 148.0 + (170.0 - 148.0) * (sec / 6.0)
        if sec < 22.0:
            return 170.0
        if sec < 30.0:
            return None  # 8s wristband signal gap
        if sec < 38.0:
            return 170.0
        return max(154.0, 170.0 - 0.7 * (sec - 38.0))

    while t <= 62.0:
        spm = target_spm(t)
        if spm is None:
            if guide.activity != "signal_gap":
                guide.break_motion(t, "signal_gap")
            next_step = max(next_step, t + 0.05)
        else:
            if guide.activity == "signal_gap":
                guide.set_activity(t, "receiving")
            if t >= next_step:
                guide.observe({"estimated_s": t, "source": "step"}, t, eligible=True)
                if guide.cadence_spm is not None:
                    obs_series.append((t, guide.cadence_spm))
                next_step = t + 60.0 / spm
        for beat, _ in guide.tick(t):
            music_series.append((beat["target_s"], beat["drum_bpm"], guide.support_pulse))
        if guide.stage != last_stage:
            phase_spans.append((stage_start, t, last_stage))
            stage_start = t
            last_stage = guide.stage
        t += dt
    phase_spans.append((stage_start, 62.0, last_stage))

    w, h = 980, 420
    out = svg_header(w, h, "Progressive Continuous Music Clock Continuity")
    out.append('<text x="28" y="32" class="title">Fig. 4  三段式渐进连续引导时钟仿真轨迹（起跑加速 → 8 秒断流保拍 → 后程掉速平滑顺应）</text>')
    out.append('<text x="28" y="51" class="subtitle">直接运行 RunningContinuousGuide (run-guide-v1) 生成 · 独立音乐时钟 25 ms tick，磨合期 ≤4 BPM/bar，稳态 ≤2 BPM/bar</text>')

    px, py, pw, ph = 70, 96, 875, 250
    t_max = 62.0
    y_min, y_max = 140.0, 180.0

    stage_colors = {
        "listening": ("#F1F5F9", "起动跟拍"),
        "settling": ("#EFF6FF", "柔性磨合"),
        "guiding": ("#ECFDF5", "稳定引导"),
        "break_hold": ("#FEF3C7", "断流保拍"),
    }
    for s, e, st in phase_spans:
        x1 = px + (s / t_max) * pw
        x2 = px + (e / t_max) * pw
        bg, lbl = stage_colors.get(st, ("#F8FAFC", st))
        out.append(f'<rect x="{x1:.1f}" y="{py}" width="{max(1.0, x2 - x1):.1f}" height="{ph}" fill="{bg}"/>')
        if x2 - x1 >= 44:
            out.append(f'<text x="{(x1 + x2)/2:.1f}" y="{py + 16}" text-anchor="middle" class="val" fill="{PALETTE["muted"]}">{escape(lbl)}</text>')

    for tick in [140, 150, 160, 170, 180]:
        yy = py + ph - ((tick - y_min) / (y_max - y_min)) * ph
        out.append(f'<line x1="{px}" y1="{yy:.1f}" x2="{px + pw}" y2="{yy:.1f}" stroke="{PALETTE["grid"]}" stroke-width="1"/>')
        out.append(f'<text x="{px - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">{tick}</text>')
    for sec in range(0, 65, 10):
        xx = px + (sec / t_max) * pw
        out.append(f'<line x1="{xx:.1f}" y1="{py}" x2="{xx:.1f}" y2="{py + ph}" stroke="{PALETTE["grid"]}" stroke-width="0.8"/>')
        out.append(f'<text x="{xx:.1f}" y="{py + ph + 16}" text-anchor="middle" class="tick">{sec}s</text>')
    out.append(f'<line x1="{px}" y1="{py}" x2="{px}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<line x1="{px}" y1="{py + ph}" x2="{px + pw}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
    out.append(f'<text x="24" y="{py + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 24 {py + ph / 2:.1f})" class="axis-label">Cadence / Tempo (BPM)</text>')
    out.append(f'<text x="{px + pw / 2:.1f}" y="{py + ph + 34}" text-anchor="middle" class="axis-label">运动时间 (s)</text>')

    # Observed cadence (broken during 22-30s gap)
    obs_segs = [[(x, y) for x, y in obs_series if x < 22.0], [(x, y) for x, y in obs_series if x >= 30.0]]
    for seg in obs_segs:
        if len(seg) < 2:
            continue
        d = " ".join(
            f"{'M' if i == 0 else 'L'} {px + (x / t_max) * pw:.1f} {py + ph - ((y - y_min) / (y_max - y_min)) * ph:.1f}"
            for i, (x, y) in enumerate(seg)
        )
        out.append(f'<path d="{d}" fill="none" stroke="{PALETTE["orange"]}" stroke-width="2" stroke-dasharray="4 2"/>')

    # Music BPM
    d_music = " ".join(
        f"{'M' if i == 0 else 'L'} {px + (x / t_max) * pw:.1f} {py + ph - ((y - y_min) / (y_max - y_min)) * ph:.1f}"
        for i, (x, y, _) in enumerate(music_series)
    )
    out.append(f'<path d="{d_music}" fill="none" stroke="{PALETTE["navy"]}" stroke-width="2.6"/>')

    # Legend
    out.append(f'<rect x="650" y="102" width="286" height="44" rx="5" fill="#FFFFFF" stroke="{PALETTE["border"]}"/>')
    out.append(f'<line x1="664" y1="118" x2="692" y2="118" stroke="{PALETTE["navy"]}" stroke-width="2.6"/>')
    out.append('<text x="698" y="122" class="legend">音乐时钟输出 BPM（连续无断拍）</text>')
    out.append(f'<line x1="664" y1="136" x2="692" y2="136" stroke="{PALETTE["orange"]}" stroke-width="2" stroke-dasharray="4 2"/>')
    out.append('<text x="698" y="140" class="legend">实测步频（断流区间留空）</text>')

    write_svg(FIG_DIR / "fig4_progressive_clock_continuity.svg", out)


def main():
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    generate_fig1_architecture()
    generate_fig2_running_benchmark()
    generate_fig3_jumprope_benchmark()
    generate_fig4_progressive_clock()
    print("Generated 4 academic SVGs in", FIG_DIR)


if __name__ == "__main__":
    main()
