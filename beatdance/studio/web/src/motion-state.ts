import {guideLabel} from "./guidance.js";
import {type Sport} from "./sport.js";

export function motionState(data: {state: string; sport?: Sport | null; reason?: string; muted?: boolean;
  music_active?: boolean; player_interrupted?: boolean},
                            {remote = false, waiting = false, enabled = true, actionable = true} = {}) {
  const {state, sport, reason, muted} = data;
  if (!enabled) return "启用声音后继续本次运动";
  if (!remote) return "正在重连本机";
  if (state === "paused" || reason === "pause") return actionable ? "已暂停 · 点继续恢复" : "已暂停";
  if (data.player_interrupted) return "播放器中断 · 请启用声音";
  if (data.music_active) {
    if (reason === "signal_gap" || reason === "device_restart") return "腕带信号中断，音乐继续";
    if (muted) return "静音 · 拍线继续";
    if (reason === "motion_stopped" || reason === "receiving") return "音乐继续，准备好就跟下一拍";
    return "音乐播放中";
  }
  if (reason === "signal_gap" || reason === "device_restart") return "腕带信号中断 · 等待重连";
  if (data.music_active === false && !waiting) return "正在听你的起始节奏";
  if (reason === "motion_stopped" || state === "lost") return sport === "running"
    ? "已停跑 · 自然起跑即可" : "已停跳 · 自然复跳即可";
  if (reason === "controller_disconnected") return "本页控制中断";
  if (waiting) return "还在找拍 · 检查佩戴或重新找拍";
  if (muted) return "静音 · 继续记录";
  if (reason && ["reentry", "change_start", "change_step", "hold_variation", "hold_missing", "resync", "phase"].includes(reason)) {
    return guideLabel(reason);
  }
  return state === "locked" ? "音乐跟随中" : "正在听你的节奏";
}
