export const guideLabels: Record<string, string> = {
  listening: "正在听你的节奏", steady: "保持当前节拍", entry: "首次入拍", reentry: "重新入拍",
  hold_variation: "守住下一拍", hold_missing: "继续观察 · 保持原速", accent: "突出主拍",
  phase: "微调拍点", change_start: "准备换速", change_step: "平滑换速", change_settled: "采用新速度",
  motion_stopped: "已收声 · 自然复跳即可", signal_gap: "信号中断 · 等待腕带", device_restart: "腕带重连 · 重新听拍",
  restart: "设备重启", gap: "采样中断", pause: "已暂停", resume: "正在找新拍点",
  resync: "正在重新找拍", muted: "静音", mute: "静音", unmute: "恢复声音", saved: "演奏结束",
  controller_disconnected: "控制连接中断", end_of_recording: "录制结束", recoverable: "演奏已恢复保存",
  moving: "音乐播放中", receiving: "准备好就跟下一拍", change_hold: "保持已达到的速度",
  accent_next_bar: "突出下一小节主拍",
};

export function guideLabel(reason: string) {
  return guideLabels[reason] ?? reason;
}
