export type Sport = "jump-rope" | "running";
export const sports = {
  "jump-rope": {name: "跳绳", unit: "跳/分", count: "跳数", countUnit: "次", icon: "↻"},
  running: {name: "跑步", unit: "步/分", count: "步数", countUnit: "步", icon: "››"},
};
export const sportName = (sport: Sport | null | undefined) => sport ? sports[sport].name : "运动待分类";
export const runningStyles: Record<string, string> = {
  "running-dnb": "旋律型 Drum & Bass",
  "running-steps": "单步提示",
  "running-dnb-switch": "DnB 巡航／提劲／巡航",
  "running-techno": "Driving Techno",
  "running-rock": "电子摇滚",
};
