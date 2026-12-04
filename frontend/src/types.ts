export type Quality = Record<string, number>;
export interface InspectionProducer {
  name: string;
  version: string;
  provenance: "upstream" | "synthetic_fixture";
  score_semantics: "decision_confidence" | "anomaly_score";
  decision_threshold?: number | null;
}
export interface InspectionSource {
  kind:
    | "reference_residual_demo"
    | "external_results"
    | "local_visual"
    | "external_live_stream";
  contract?: string;
  provenance: "upstream" | "synthetic_fixture";
  result_id?: string;
  model_id?: string;
  stream_id?: string;
  producer?: InspectionProducer;
}
export interface InspectionResult {
  sample_id: string;
  status: "ok" | "missing" | "error" | "timeout";
  detected: boolean | null;
  confidence: number | null;
  anomaly_score?: number | null;
  alignment?: Alignment | null;
  is_ng: boolean | null;
  defect_types: string[];
  error: string;
}
export interface Alignment {
  status: "passed" | "disabled" | "rejected";
  angle_deg?: number | null;
  shift_x?: number | null;
  shift_y?: number | null;
  scale?: number | null;
  inliers: number;
  inlier_ratio?: number | null;
  reprojection_error?: number | null;
  coverage?: number | null;
  error: string;
}
export interface Detection {
  status: InspectionResult["status"];
  confidence: number | null;
  is_ng: boolean | null;
  metadata: { result?: InspectionResult; elapsed_ms?: number };
}
export interface DetectionAvailability {
  total: number;
  valid: number;
  unavailable: number;
  ready: boolean;
}
export const inspectionStatuses = {
  ok: "成功",
  missing: "缺失",
  error: "失败",
  timeout: "超时",
};
export interface DatasetSample {
  id: string;
  batch: string;
  split: "baseline" | "evaluation";
  origin: "real" | "synthetic";
  perturbation: string;
  captured_at: string;
  conditions: Record<string, string>;
  label: {
    defect: "unknown" | "normal" | "defect";
    cause: string;
    note: string;
  };
  dataset_id?: string;
  lineage?: {
    kind: string;
    source_id: string;
    sample_id: string;
    batch_key: string;
  };
}
export interface DatasetSummary {
  id: string;
  name: string;
  description: string;
  baseline_count: number;
  evaluation_count: number;
  batches: string[];
  origins: string[];
  labeled_count: number;
  perturbed_count: number;
  error?: string;
}
export interface DatasetManifest {
  name: string;
  description: string;
  samples: DatasetSample[];
}
export const defectLabels = {
  unknown: "未标注",
  normal: "正常",
  defect: "缺陷",
};
export interface Report {
  drift_detected: boolean;
  drift_type: string;
  evidence: string[];
  metrics: {
    image_quality: Quality;
    image_drift: { changes: Quality; registration?: Quality };
    consistency: Record<string, number | null>;
  };
}
export interface Frame {
  alert: Alert;
  detection: Detection;
  inspection_source: InspectionSource;
  detection_availability: DetectionAvailability;
  sample?: DatasetSample;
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
  quality_gate?: {
    status: "passed";
    valid_samples: number;
    rejected_samples: number;
  };
  generation: number;
  sample_count: number;
  created: number;
  source: string;
  image_quality: Quality;
  quality_samples: Quality[];
  operator_note: string;
}
export interface ModelPolicy {
  profile: string;
  keep_alive_minutes: number;
  timeout_seconds: number;
  autostart: boolean;
  auto_restart: boolean;
}
export interface ActiveRegime {
  regime_id: string;
  version_id: string;
  recipe_code: string;
  name: string;
  activated_at: number;
  activated_by: string;
}
export interface ObservationContext {
  session: string;
  baseline_generation: number;
  context_epoch: number;
  regime_version_id: string | null;
  active_regime: ActiveRegime | null;
  can_save_current_baseline: boolean;
}
export interface RegimeVersion {
  version_id: string;
  regime_id: string;
  created: number;
  recipe_code: string;
  name: string;
  description: string;
  reference_count: number;
  manifest_sha256: string;
  bundle_sha256: string;
  inspection_source: InspectionSource;
  visual_binding: {
    model_id: string;
    name?: string;
    method: string;
    mode: string;
    decision_threshold?: number | null;
  } | null;
  visual_binding_status: {
    bound: boolean;
    status:
      | "not_required"
      | "ready"
      | "asset_missing"
      | "binding_mismatch"
      | "unavailable";
    model_id: string | null;
    detail: string;
  };
  baseline_image_quality: Quality;
  source_provenance: Record<string, unknown>;
  asset_status: "ready" | "assets_missing" | "corrupted";
  asset_detail: string;
  activatable: boolean;
}
export interface RegimeSummary {
  regime_id: string;
  created: number;
  created_by: string;
  version_count: number;
  latest_version: RegimeVersion | null;
}
export interface RegimeListResponse {
  items: RegimeSummary[];
  total: number;
  limit: number;
  offset: number;
  active_regime: ActiveRegime | null;
  recent_selection: {
    regime_id: string;
    version_id: string;
    recipe_code?: string;
    name?: string;
    selected_at?: number;
  } | null;
  current_context: ObservationContext;
}
export interface RegimeDetailResponse {
  regime_id: string;
  created: number;
  created_by: string;
  version_count: number;
  versions: RegimeVersion[];
  active_regime: ActiveRegime | null;
  recent_selection: RegimeListResponse["recent_selection"];
  current_context: ObservationContext;
}
export interface RegimeSuggestion {
  regime_id: string;
  version_id: string;
  recipe_code: string;
  name: string;
  distance: number;
  metrics_used: string[];
  reference_count: number;
  is_active: boolean;
}
export interface RegimeSuggestionsResponse {
  status: "ok" | "insufficient_data";
  reason: string;
  evaluated_count: number;
  suggestions: RegimeSuggestion[];
  scope?: string;
}
export interface LiveStreamState {
  contract: string;
  digest_protocol: string;
  status:
    | "disabled"
    | "configured_pending_connect"
    | "connected"
    | "processing";
  connected: boolean;
  stream_id: string | null;
  stream_epoch: number;
  producer: InspectionProducer | null;
  config: {
    queue_capacity: number;
    result_ttl_seconds: number;
    frame_wait_seconds: number;
  } | null;
  queue_size: number;
  queue_capacity: number;
  tombstone_count: number;
  counters: {
    received: number;
    matched: number;
    duplicate: number;
    conflict: number;
    expired: number;
    late_rejected: number;
    full_rejected: number;
    timeout: number;
  };
  in_flight: {
    frame_id: string;
    image_sha256: string;
    digest_protocol: string;
    stream_epoch: number;
    remaining_ms: number;
  } | null;
}
export interface State {
  context?: ObservationContext;
  inspection_stream?: LiveStreamState | null;
  capabilities?: import("./AccessContext").Access["capabilities"];
  line_control?: {
    adapter: "simulator";
    simulation: {
      scenario: string;
      delay_seconds: number;
      timeout_seconds: number;
    };
    physical_connected: false;
    state: "running" | "stopped" | "pending" | "unknown";
    streak: number;
    error: string;
    reason: string;
    policy: {
      enabled: boolean;
      consecutive_frames: number;
      rule_types: string[];
    };
    last_command: { id: string; action: string; reason: string } | null;
    last_feedback: { acknowledged: boolean; simulated: boolean } | null;
  };
  station?: { id: string; name: string };
  maintenance_busy?: boolean;
  vision_management_error: string;
  history_token: string;
  event_revision: number;
  vision_runtime: {
    status: "disabled" | "loading" | "ready" | "processing" | "failed";
    model_id?: string;
    mode?: "raw" | "aligned";
    timeout_seconds?: number;
    pending: boolean;
    last_ms?: number | null;
    error: string;
  };
  acquisition: {
    preview: CapturePreview | null;
    error: string;
    revision: number;
  };
  alert: Alert;
  baseline_attempt: BaselineAttempt | null;
  inspection_source: InspectionSource;
  replay: {
    dataset_id: string;
    name: string;
    position: number;
    total: number;
    completed: boolean;
    fingerprint: string;
  } | null;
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
    executable: string;
    runtime_plan: RuntimePlan;
    connected: boolean;
    checked_at: number | null;
    details: {
      family?: string;
      parameter_size?: string;
      quantization_level?: string;
      weight_sha256?: string;
      runtime_version?: string;
    };
    pending: boolean;
    error: string;
    review_error: string;
    stale: boolean;
    health_error: string;
    log_error: string;
    resident_checked_at: number | null;
    operation: string | null;
    tasks: {
      id: string;
      action: string;
      target: string;
      status: string;
      stage: string;
      created: number;
      finished: number | null;
      error: string;
    }[];
    task_error: string;
    catalog: {
      name: string;
      title: string;
      size_bytes: number;
      file_status: string;
      checked_at: number | null;
      selected: boolean;
      revision: string;
      source: string;
      license: string;
      quantization: string;
      purpose: string;
    }[];
    fault: {
      code: string;
      message: string;
      remedy: string;
      impact: string;
      detail: string;
    } | null;
    progress: {
      phase: string;
      completed_bytes?: number;
      total_bytes?: number;
    } | null;
    policy: ModelPolicy;
    policy_presets: Record<
      string,
      { keep_alive_minutes: number; timeout_seconds: number }
    >;
    recovery: { message: string; attempts_in_window: number };
    validation: {
      id: string;
      name: string;
      created: number;
      status: string;
      scope: string;
      details: Record<string, unknown>;
    } | null;
    previous_name: string | null;
    owned: boolean;
    pid: number | null;
    config_path: string;
    health_interval_seconds: number;
    loaded: {
      name: string;
      size: number | null;
      size_vram: number | null;
      context_length: number | null;
      expires_at: string;
    }[];
    resources: {
      memory_total_bytes?: number | null;
      memory_available_bytes?: number | null;
      swap_used_bytes?: number | null;
      disk_free_bytes?: number | null;
      platform?: string;
      architecture?: string;
    };
    resources_checked_at: number | null;
    deployment: {
      ready: boolean;
      weight_verified: boolean;
      expected_weight_sha256: string;
      runtime_cli: string | null;
      runtime_error: string;
      weight_path: string;
      checked_at: number;
      runtime_plan: RuntimePlan;
    } | null;
  };
}
export interface RuntimePlan {
  system: string;
  architecture: string;
  label: string;
  start_supported: boolean;
  prepare_supported: boolean;
  source: "project_pinned" | "system" | "explicit";
  candidate: string | null;
  pinned_version: string | null;
  minimum_version: string;
  install_url: string | null;
  install_commands: string[];
  integrity: string;
  guidance: string;
}
export interface CapturePreview {
  token: string;
  created: string;
  captured_timestamp: number;
  remaining_seconds: number;
  source: string;
  session: string;
  generation: number;
  image_quality: Quality;
  quality_reasons: string[];
  usable_for_baseline: boolean;
  source_properties: Record<string, number | null>;
}
export interface PreviewCapturedSample extends DatasetSample {
  sha256: string;
  capture_token: string;
  source: string;
  source_properties: Record<string, number | null>;
  image_quality: Quality;
  quality_reasons: string[];
}
export interface IncidentCapturedSample extends DatasetSample {
  record_type: "incident_hard_case";
  record_version: 1;
  sha256: string;
  image_sha256: string;
  source: string;
  source_session: string;
  incident_id: number;
  source_frame: number;
  source_generation: number;
  assessment_id: number;
  enrolled_by: string;
  enrolled_at: string;
  source_properties: Record<string, number | null>;
  image_quality: Quality;
  quality_reasons: string[];
}
export type CapturedSample = PreviewCapturedSample | IncidentCapturedSample;
export interface CaptureBatch {
  id: string;
  name: string;
  description: string;
  created: string;
  samples: CapturedSample[];
}
export interface CaptureBatchSummary {
  id: string;
  name: string;
  sample_count: number;
  baseline_count: number;
  evaluation_count: number;
  duplicate_images: number;
  error?: string;
}
export const qualityReasons: Record<string, string> = {
  underexposure: "过暗",
  overexposure: "过曝",
  no_texture: "缺少纹理",
  non_finite_metrics: "指标无效",
};
export type ProductVerdict =
  | "ok"
  | "ng"
  | "insufficient_evidence"
  | "not_assessed";
export type DriftVerdict =
  | "drift"
  | "no_drift"
  | "insufficient_evidence"
  | "not_assessed";
export type DispositionActionKind =
  | "none"
  | "inspect"
  | "clean_optics"
  | "adjust_lighting"
  | "adjust_fixture"
  | "change_recipe"
  | "recalibrate"
  | "other";
export type RecoveryStatus =
  | "not_observed"
  | "observing"
  | "recovered"
  | "not_recovered"
  | "insufficient_evidence";
export interface DispositionAction {
  action: DispositionActionKind;
  note: string;
  performed_at: string | null;
}
export interface RecoveryEvidenceRef {
  session: string;
  baseline_generation: number;
  frame: number | null;
  event_id: number | null;
}
export interface RecoveryObservation {
  status: RecoveryStatus;
  note: string;
  observed_at: string | null;
  evidence: RecoveryEvidenceRef[];
}
export interface AssessmentV1 {
  assessment_version?: 1;
  outcome: string;
  note: string;
  incident_id: number;
  created?: number;
  actor?: string | null;
  product_verdict?: "not_assessed";
  drift_verdict?: "not_assessed";
  disposition_action?: null;
  recovery_observation?: null;
}
export interface AssessmentV2 {
  assessment_version: 2;
  outcome: string;
  note: string;
  incident_id: number;
  created?: number;
  actor: string | null;
  product_verdict: ProductVerdict;
  drift_verdict: DriftVerdict;
  disposition_action: DispositionAction | null;
  recovery_observation: RecoveryObservation | null;
}
export type Assessment = AssessmentV1 | AssessmentV2;
export interface HardCaseStatus {
  status: "not_enrolled" | "enrolled" | "verification_required";
  batch_id: string | null;
  sample_id: string | null;
  assessment_id: number | null;
  image_sha256: string | null;
  enrolled_by: string | null;
  enrolled_at: string | null;
  matches_latest_assessment: boolean | null;
  origin_status: "ok" | "insufficient_origin";
  origin_detail: string;
  error: string;
}
export const productVerdictLabels: Record<ProductVerdict, string> = {
  not_assessed: "未评",
  ok: "产品 OK",
  ng: "产品 NG",
  insufficient_evidence: "证据不足",
};
export const driftVerdictLabels: Record<DriftVerdict, string> = {
  not_assessed: "未评",
  drift: "确认漂移",
  no_drift: "无工况漂移",
  insufficient_evidence: "证据不足",
};
export const dispositionLabels: Record<DispositionActionKind, string> = {
  none: "无需处置",
  inspect: "人工点检",
  clean_optics: "清洁镜头",
  adjust_lighting: "调整光源",
  adjust_fixture: "调整治具",
  change_recipe: "切换配方",
  recalibrate: "重新标定",
  other: "其他处置",
};
export const recoveryStatusLabels: Record<RecoveryStatus, string> = {
  not_observed: "尚未观察",
  observing: "观察中",
  recovered: "人工观察已恢复",
  not_recovered: "人工观察未恢复",
  insufficient_evidence: "恢复证据不足",
};
export interface Incident {
  trigger: string;
  lifecycle: IncidentLifecycle;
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
  detection?: Detection;
  inspection_source?: InspectionSource;
  detection_availability?: DetectionAvailability;
  sample?: DatasetSample;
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
  updates: EvidenceEvent<{
    frame: number;
    baseline_generation: number;
    rule_report: Report;
    detection: Detection;
  }>[];
  lifecycle: IncidentLifecycle;
  lifecycle_events: EvidenceEvent<{
    reason: string;
    frame: number;
    baseline_generation: number;
  }>[];
  event: EvidenceEvent<IncidentPayload>;
  assessments: EvidenceEvent<Assessment>[];
  reviews: EvidenceEvent<Review>[];
  errors: EvidenceEvent<{ error: string }>[];
  current_image_sha256?: string | null;
  hard_case?: HardCaseStatus;
}
export interface Alert {
  state:
    | "warming"
    | "active"
    | "blocked"
    | "recovering"
    | "recovered"
    | "clear"
    | "unavailable";
  observation: "unavailable" | "drift" | "clear" | "insufficient";
  active: boolean;
  recovery_samples: number;
  recovery_streak: number;
  abnormal_streak: number;
  episode: {
    number: number;
    incident_id: number | null;
    baseline_generation: number;
    started_frame: number;
    last_abnormal_frame: number;
    ended_frame: number | null;
    drift_types: string[];
    unavailable_statuses: string[];
  } | null;
}
export const alertStateLabels: Record<Alert["state"], string> = {
  warming: "预热证据不足",
  active: "告警持续",
  blocked: "恢复证据不足",
  recovering: "恢复确认中",
  recovered: "规则已恢复",
  clear: "未触发规则",
  unavailable: "采集不可用",
};

export interface BaselineAttempt {
  created: number;
  status: "passed" | "rejected";
  requested_samples: number;
  valid_samples: number;
  error: string;
  retained_generation: number | null;
  rejected_samples: {
    index: number;
    reasons: string[];
    image_quality: Quality;
  }[];
}
export interface IncidentLifecycle {
  state: "active" | "recovered" | "closed" | "unresolved" | "bookmark";
  reason?: string;
  frame?: number;
  created?: number;
}
export const lifecycleLabels: Record<IncidentLifecycle["state"], string> = {
  active: "告警持续",
  recovered: "规则已恢复",
  closed: "周期已终止",
  unresolved: "无恢复记录",
  bookmark: "人工标记",
};
export const closureLabels: Record<string, string> = {
  consecutive_clear_frames: "连续帧满足恢复规则",
  baseline_replaced: "基线已替换，原周期终止",
  baseline_reset: "基线已清空，原周期终止",
  source_changed: "采集源已切换，原周期终止",
  replay_replaced: "回放会话已切换，原周期终止",
  regime_changed: "工况已切换，原周期终止",
  inspection_source_changed: "检测源已切换，原周期终止",
};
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
  dataset: "数据集回放",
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
export const metricDetails: Record<
  string,
  { unit: string; description: string }
> = {
  sharpness: {
    unit: "相对量",
    description: "灰度拉普拉斯方差；不是清晰度百分比",
  },
  brightness: { unit: "灰度", description: "平均灰度，取值 0–255" },
  contrast: { unit: "灰度", description: "灰度标准差" },
  noise_level: {
    unit: "灰度",
    description: "高频残差标准差，包含图像纹理影响",
  },
};
export const stamp = (value: number) =>
  new Date(value * 1000).toLocaleTimeString("zh-CN", { hour12: false });
