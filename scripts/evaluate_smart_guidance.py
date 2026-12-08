"""Evaluate 4-persona closed-loop smart guidance and generate fig5_smart_guidance_closed_loop.svg."""

import json
from pathlib import Path
from xml.sax.saxutils import escape
import xml.etree.ElementTree as ET

from scripts.generate_midterm_svgs import PALETTE, svg_header, write_svg
from tests.test_smart_guidance import simulate_persona

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "results" / "smart_guidance_sim"
FIG_PATH = ROOT / "docs" / "reports" / "figures" / "fig5_smart_guidance_closed_loop.svg"


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    configs = [
        ("EasySync", "push", "(a) EasySync（高同步 · 轻度超越档推速）"),
        ("Strained", "push", "(b) Strained（勉强跟上 · 滞后触发原地稳拍）"),
        ("LateFatigue", "match", "(c) LateFatigue（后程疲劳 · 平滑让步接住）"),
        ("Desynced", "push", "(d) Desynced（人拍脱锁 · 退回极简伴奏）"),
    ]
    traces = {}
    summary = []
    for persona, intensity, title in configs:
        guide, music_trace, user_trace, responses = simulate_persona(persona, duration_s=58.0, prior_bpm=170.0, intensity=intensity)
        traces[persona] = (title, music_trace, user_trace, responses)
        summary.append({
            "persona": persona,
            "intensity": intensity,
            "final_music_bpm": round(music_trace[-1][1], 2),
            "final_user_bpm": round(user_trace[-1][1], 2),
            "final_arrangement": guide.arrangement_mode,
            "quadrants": [r["quadrant"] for r in responses],
            "mean_lock_r": round(sum(r["lock_r"] for r in responses) / len(responses), 3) if responses else None,
        })
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    w, h = 1020, 620
    out = svg_header(w, h, "Smart Guidance 4-Persona Closed-Loop Simulation")
    out.append('<text x="28" y="32" class="title">Fig. 5  人机闭环智能引导四类虚拟用户仿真曲线（Probe-and-Verify 四象限控制器）</text>')
    out.append('<text x="28" y="51" class="subtitle">基于 RunningContinuousGuide + SmartGuidanceController 闭环仿真（先验基线 = 170 BPM，初始步频 = 168 spm）</text>')

    quad_bg = {
        "synced_easy": ("#ECFDF5", "同步推进"),
        "strained_hold": ("#FEF3C7", "吃力稳拍"),
        "fatigued_yield": ("#FEE2E2", "疲劳让步"),
        "desynced_follow": ("#F1F5F9", "脱锁极简"),
    }

    pw, ph = 420, 200
    positions = [(68, 92), (555, 92), (68, 355), (555, 355)]
    t_max = 58.0
    y_min, y_max = 150.0, 180.0

    for (persona, _, _), (px, py) in zip(configs, positions):
        title, music_trace, user_trace, responses = traces[persona]
        out.append(f'<text x="{px}" y="{py - 12}" class="panel-title">{escape(title)}</text>')

        # Shade phrase quadrant decisions
        for idx, resp in enumerate(responses):
            s = resp["at_s"]
            e = responses[idx + 1]["at_s"] if idx + 1 < len(responses) else t_max
            x1 = px + (s / t_max) * pw
            x2 = px + (e / t_max) * pw
            bg, lbl = quad_bg.get(resp["quadrant"], ("#F8FAFC", resp["quadrant"]))
            out.append(f'<rect x="{x1:.1f}" y="{py}" width="{max(1.0, x2 - x1):.1f}" height="{ph}" fill="{bg}"/>')
            if x2 - x1 >= 48:
                out.append(f'<text x="{(x1 + x2)/2:.1f}" y="{py + 15}" text-anchor="middle" class="val" fill="{PALETTE["muted"]}">{escape(lbl)}</text>')

        for tick in [150, 160, 170, 180]:
            yy = py + ph - ((tick - y_min) / (y_max - y_min)) * ph
            out.append(f'<line x1="{px}" y1="{yy:.1f}" x2="{px + pw}" y2="{yy:.1f}" stroke="{PALETTE["grid"]}" stroke-width="1"/>')
            out.append(f'<text x="{px - 8}" y="{yy + 3.5:.1f}" text-anchor="end" class="tick">{tick}</text>')
        for sec in range(0, 60, 10):
            xx = px + (sec / t_max) * pw
            out.append(f'<line x1="{xx:.1f}" y1="{py}" x2="{xx:.1f}" y2="{py + ph}" stroke="{PALETTE["grid"]}" stroke-width="0.8"/>')
            out.append(f'<text x="{xx:.1f}" y="{py + ph + 15}" text-anchor="middle" class="tick">{sec}s</text>')
        out.append(f'<line x1="{px}" y1="{py}" x2="{px}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')
        out.append(f'<line x1="{px}" y1="{py + ph}" x2="{px + pw}" y2="{py + ph}" stroke="{PALETTE["text"]}" stroke-width="1.2"/>')

        # Prior line 170
        y_prior = py + ph - ((170.0 - y_min) / (y_max - y_min)) * ph
        out.append(f'<line x1="{px}" y1="{y_prior:.1f}" x2="{px + pw}" y2="{y_prior:.1f}" stroke="{PALETTE["slate"]}" stroke-width="1.1" stroke-dasharray="3 3"/>')

        # User cadence
        d_user = " ".join(
            f"{'M' if i == 0 else 'L'} {px + (x / t_max) * pw:.1f} {py + ph - ((min(y_max, max(y_min, y)) - y_min) / (y_max - y_min)) * ph:.1f}"
            for i, (x, y) in enumerate(user_trace)
        )
        out.append(f'<path d="{d_user}" fill="none" stroke="{PALETTE["orange"]}" stroke-width="1.9" stroke-dasharray="4 2"/>')

        # Music BPM
        d_music = " ".join(
            f"{'M' if i == 0 else 'L'} {px + (x / t_max) * pw:.1f} {py + ph - ((min(y_max, max(y_min, y)) - y_min) / (y_max - y_min)) * ph:.1f}"
            for i, (x, y, _) in enumerate(music_trace)
        )
        out.append(f'<path d="{d_music}" fill="none" stroke="{PALETTE["navy"]}" stroke-width="2.5"/>')

    # Bottom shared legend
    out.append(f'<rect x="195" y="582" width="630" height="28" rx="6" fill="{PALETTE["light_bg"]}" stroke="{PALETTE["border"]}"/>')
    out.append(f'<line x1="215" y1="596" x2="245" y2="596" stroke="{PALETTE["navy"]}" stroke-width="2.5"/>')
    out.append('<text x="252" y="600" class="legend">音乐输出 BPM</text>')
    out.append(f'<line x1="365" y1="596" x2="395" y2="596" stroke="{PALETTE["orange"]}" stroke-width="1.9" stroke-dasharray="4 2"/>')
    out.append('<text x="402" y="600" class="legend">虚拟用户步频 (spm)</text>')
    out.append(f'<line x1="545" y1="596" x2="575" y2="596" stroke="{PALETTE["slate"]}" stroke-width="1.1" stroke-dasharray="3 3"/>')
    out.append('<text x="582" y="600" class="legend">赛前个人先验基线 (170 BPM)</text>')

    write_svg(FIG_PATH, out)
    ET.parse(FIG_PATH)
    print("Saved simulation summary and SVG:", FIG_PATH)


if __name__ == "__main__":
    main()
