export type Quality = Record<string, number>;
export interface Report {
  drift_detected: boolean;
  drift_type: string;
  evidence: string[];
  metrics: {
    image_quality: Quality;
    image_drift: { changes: Quality; registration?: Quality };
    consistency: Quality;
  };
}
export interface Frame {
  frame: number;
  created: number;
  synthetic: boolean;
  injected: boolean;
  scenario: string;
  warmup: boolean;
  window_count: number;
  vision_ms: number;
  rule_report: Report;
}
export interface Baseline {
  generation: number;
  sample_count: number;
  created: number;
  source: string;
  image_quality: Quality;
  quality_samples: Quality[];
  operator_note: string;
}
export interface State {
  session: string;
  source: string;
  running: boolean;
  scenario: string;
  intensity: number;
  frame_count: number;
  baseline_generation: number;
  baseline: Baseline | null;
  latest: Frame | null;
  history: Frame[];
  capture_error: string;
  model: {
    name: string;
    endpoint: string;
    connected: boolean;
    pending: boolean;
    error: string;
    review_error: string;
  };
}
export interface Assessment {
  outcome: string;
  note: string;
  incident_id: number;
  created?: number;
}
export interface Incident {
  id: number;
  created: number;
  frame: number;
  source: string;
  injected: boolean;
  drift_type: string;
  baseline_generation: number;
  assessment?: Assessment;
}
export interface EvidenceEvent<T> {
  id: number;
  kind: string;
  created: number;
  payload: T;
}
export interface IncidentPayload {
  frame: number;
  source: string;
  synthetic: boolean;
  injected: boolean;
  baseline_generation: number;
  rule_report: Report;
  images: Record<string, string | null>;
  snapshot: {
    warmup: boolean;
    baseline: { image_quality: Quality };
    current_metrics: { image_quality: Quality };
  };
}
export interface Review {
  analysis: {
    drift_type: string;
    root_cause: string;
    alternative_causes: string[];
    verification_steps: string[];
    evidence: string[];
    recommendations: string[];
  };
  evidence_warnings: string[];
  raw_response: string;
}
export interface Bundle {
  event: EvidenceEvent<IncidentPayload>;
  assessments: EvidenceEvent<Assessment>[];
  reviews: EvidenceEvent<Review>[];
  errors: EvidenceEvent<{ error: string }>[];
}
export interface Session {
  session: string;
  started: number;
  last_event: number;
  count: number;
}
export const scenarios: Record<string, string> = {
  none: "无扰动",
  focus_change: "失焦",
  light_fade: "光照衰减",
  position_shift: "位置偏移",
  camera_dirty: "镜头污染",
  angle_change: "角度变化",
  ambient_change: "环境光变化",
  product_defect: "合成表面划痕",
};
export const driftLabels: Record<string, string> = {
  none: "未触发规则",
  optical: "光学变化",
  illumination: "光照变化",
  mechanical: "位置／稳定性变化",
  product: "检测结果变化",
  unknown: "原因待核验",
};
export const sourceLabels: Record<string, string> = {
  synthetic: "合成 PCB",
  camera: "本地摄像头",
  video: "本地视频",
};
export const outcomes: Record<string, string> = {
  insufficient_evidence: "证据不足",
  confirmed_change: "确认变化",
  false_alarm: "误报",
};
export const metrics: Record<string, string> = {
  sharpness: "清晰度",
  brightness: "亮度",
  contrast: "对比度",
  noise_level: "噪声代理",
};
export const stamp = (value: number) =>
  new Date(value * 1000).toLocaleTimeString("zh-CN", { hour12: false });
