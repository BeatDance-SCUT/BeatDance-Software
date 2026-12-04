import {type Sport} from "./sport.js";

export interface MotionRow {
  id: string;
  sport: Sport | null;
  started: string;
  day: string;
  take_status?: string;
  effective?: number;
  count?: number;
}

export interface MotionMetrics {
  duration: number;
  effective: number;
  count: number;
  frequency: number | null;
  intervals: {start: number; end: number; rate: number; run: number}[];
  timeline: [number, number, string][];
  runs: number[];
  arm_count: number;
  arm_frequency: number | null;
}

export function localDate(value: Date) {
  return [value.getFullYear(), String(value.getMonth() + 1).padStart(2, "0"),
    String(value.getDate()).padStart(2, "0")].join("-");
}

export function navigationBack(parameters: URLSearchParams) {
  const back = parameters.get("back");
  return back && /^\/(?:records|rhythms)(?:\?[^#\\]*)?$/.test(back) ? back : "/records";
}
