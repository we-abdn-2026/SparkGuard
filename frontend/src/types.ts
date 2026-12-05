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
  spatial_evidence?: SpatialEvidence;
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
    mode?: "raw" | "aligned" | "roi_crop" | "aligned_roi_crop";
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
export interface SpatialCluster {
  rank: number;
  grid_cell: string;
  in_roi: boolean;
  area_ratio: number;
  peak_score: number;
  centroid_norm: [number, number];
  bbox_norm: [number, number, number, number];
  elongation: number;
  compactness: number;
}
export interface SpatialEvidence {
  schema_version: string;
  status: string;
  reason?: string;
  source_kind?: string;
  provenance?: string;
  background_p50?: number | null;
  max_score?: number | null;
  p995_score?: number | null;
  peak_to_median_ratio?: number | null;
  exceed_area_ratio?: number | null;
  threshold_used?: number | null;
  threshold_source?: string;
  edge_halo_ratio?: number | null;
  top_clusters?: SpatialCluster[];
  layer_decomposition?: {
    status?: string;
    shallow_score: number | null;
    deep_score: number | null;
    shallow_to_deep_ratio: number | null;
  };
  cross_frame?: {
    status: string;
    consecutive_valid_frames: number;
    active_mask_streak: number;
    spatial_iou: number | null;
    centroid_drift_norm: number | null;
    persistence_clue: string;
  };
}
export interface FaultCaseStatus {
  status: "not_published" | "published" | "superseded_assessment";
  qualified: boolean;
  qualification_reason: string;
  case_id: string | null;
  created: number | null;
  assessment_id: number | null;
  matches_latest_assessment: boolean | null;
  origin: "real" | "synthetic" | null;
  origin_status: "ok" | "insufficient_origin";
  origin_detail: string;
  disposition_action: DispositionActionKind | null;
  recovery_status: RecoveryStatus | null;
  recovery_seconds: number | null;
  published_by: string | null;
}
export interface SimilarFaultCase {
  case_id: string;
  similarity: number;
  shared_dimensions: number;
  origin: "real" | "synthetic";
  session: string;
  incident_id: number;
  created: number;
  drift_type: string;
  product_verdict: ProductVerdict;
  drift_verdict: DriftVerdict;
  disposition_action: DispositionActionKind;
  disposition_note: string;
  confirmed_note: string;
  recovery_status: RecoveryStatus;
  recovery_seconds: number | null;
  primary_grid_cell: string | null;
}
export const gridCellLabels: Record<string, string> = {
  top_left: "左上",
  top_center: "中上",
  top_right: "右上",
  middle_left: "左中",
  center: "中央",
  middle_right: "右中",
  bottom_left: "左下",
  bottom_center: "中下",
  bottom_right: "右下",
};
export const persistenceClueLabels: Record<string, string> = {
  fixed_position_candidate: "连续多帧同位重叠（候选固定污染／反光）",
  moving_or_transient: "跨帧位置迁移（候选随件变化／随机异物）",
  intermittent_or_partial: "跨帧间歇或局部部分重叠",
  none: "连续帧无超阈值掩码",
  insufficient_history: "跨帧历史尚不足",
  unavailable: "跨帧统计不可用",
};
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
    spatial_evidence?: SpatialEvidence;
  };
}
export interface Review {
  analysis: {
    drift_type: string;
    root_cause: string;
    disambiguation_summary?: string;
    referenced_case_ids?: string[];
    alternative_causes: string[];
    verification_steps: string[];
    evidence: string[];
    recommendations: string[];
  };
  evidence_warnings: string[];
  raw_response: string;
  similar_cases?: SimilarFaultCase[];
  rca_tools?: RcaToolPack | null;
  review_recipe?: {
    id: string;
    recipe_sha256: string;
  };
}
export interface RcaToolResult {
  tool: string;
  status: "ok" | "empty" | "unavailable";
  elapsed_ms: number;
  window_hours?: number;
  sampled_frames?: number;
  recent_incidents_in_window?: number;
  matched_count?: number;
  reason?: string;
  note?: string;
  crop_candidate?: {
    crop_rect_px: [number, number, number, number];
    grid_cell?: string | null;
    peak_score?: number | null;
  } | null;
  recent_changes?: { event_id: number; kind: string; created: number }[];
}
export interface RcaToolPack {
  schema_version: string;
  executed_at: number;
  session: string;
  incident_id: number | null;
  planned_tools: string[];
  tool_results: RcaToolResult[];
  summary_clues: string[];
  read_only: boolean;
  scope_boundary: string;
}
export interface ShiftBriefingEpisode {
  episode_id: string;
  drift_type: string;
  baseline_generation: number;
  primary_grid_cell: string | null;
  provenance_domain: "synthetic" | "real_or_replay";
  sources: string[];
  incident_count: number;
  incident_ids: number[];
  first_created: number;
  last_created: number;
  frame_span: [number, number];
  lifecycle_counts: Record<string, number>;
  assessment_counts: Record<string, number>;
  disposition_actions: string[];
  actors: string[];
  hard_case_ids: string[];
  fault_case_ids: string[];
}
export interface ShiftBriefing {
  schema_version: string;
  generated_at: number;
  station_id: string;
  session: string;
  window: { start_utc: number; end_utc: number; hours: number };
  provenance_summary: {
    synthetic_incidents: number;
    real_or_replay_incidents: number;
    contains_synthetic: boolean;
  };
  totals: {
    incidents: number;
    episodes: number;
    assessed: number;
    pending_assessment: number;
    confirmed_changes: number;
    false_alarms: number;
    insufficient_evidence: number;
    hard_cases_enrolled: number;
    fault_cases_published: number;
    memory_adaptations: number;
    regime_switches: number;
    line_commands_total: number;
    line_commands_attention: number;
    handoff_todo_count: number;
  };
  episodes: ShiftBriefingEpisode[];
  handoff_todos: {
    kind: string;
    priority: "high" | "medium" | "low";
    incident_id?: number;
    command_id?: string;
    created: number;
    summary: string;
  }[];
  briefing_sha256: string;
  scope_boundary: string;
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
  fault_case?: FaultCaseStatus;
  similar_cases?: SimilarFaultCase[];
}
export interface ClosedBucketPoint {
  bucket_index: number;
  end_bucket_index: number;
  start_utc: number;
  end_utc: number;
  total_count: number;
  valid_count: number;
  unavailable_count: number;
  value: number | null;
  is_gap: boolean;
  gap_span: number;
}
export interface ForecastQuantilePoint {
  horizon_buckets: number;
  lead_seconds: number;
  status: "ok" | "warmup";
  reason: string;
  p10: number | null;
  p50: number | null;
  p90: number | null;
  interval90: [number, number] | null;
  calibration_count: number;
  recent_coverage80: number | null;
  recent_coverage90: number | null;
  coverage_denominator: number;
}
export interface TimeToThreshold {
  metric: string;
  threshold: number | null;
  upper_threshold?: number | null;
  lower_threshold?: number | null;
  direction: string;
  threshold_source: string;
  baseline_generation: number;
  status:
    | "crossing"
    | "already_crossed"
    | "no_crossing"
    | "insufficient_data"
    | "unavailable";
  T_low_seconds: number | null;
  T_mid_seconds: number | null;
  T_high_seconds: number | null;
  forecast_horizon_seconds: number;
  censored: boolean;
  method: string;
}
export interface ForecastEnvelope {
  schema_version: string;
  forecaster_identity: string;
  context: {
    session: string;
    baseline_generation: number;
    context_epoch: number;
    regime_version_id: string | null;
  };
  as_of_bucket: number | null;
  issued_at_utc: number | null;
  valid_bucket_count?: number;
  gap_reset_count?: number;
  status: "ok" | "warmup" | "unavailable" | "error";
  reason: string;
  quantiles: ForecastQuantilePoint[];
  slope: {
    per_second: number | null;
    kalman: {
      per_second: number;
      std_per_second: number;
      ci90_low: number;
      ci90_high: number;
    } | null;
    holt_per_second: number | null;
    adaptation_bias: number;
  } | null;
  changepoint: {
    detected: boolean;
    adaptation_boost_active: boolean;
    cusum_score: number;
    page_hinkley_score: number;
    last_detected: {
      bucket_index: number;
      detected_at_utc: number;
      algorithm: string;
      direction: string;
      cusum_score: number;
      page_hinkley_score: number;
    } | null;
  } | null;
  time_to_threshold: TimeToThreshold;
  recent_coverage: {
    recent_coverage80: number | null;
    recent_coverage90: number | null;
    coverage_denominator: number;
  } | null;
}
export interface ForecastSeriesSnapshot {
  metric: string;
  unit: string;
  history_buckets: ClosedBucketPoint[];
  open_bucket: {
    bucket_index: number;
    start_utc: number;
    end_utc: number;
    total_count: number;
    valid_count: number;
    unavailable_count: number;
  } | null;
  late_rejected_count: number;
  envelope: ForecastEnvelope;
}
export interface ShiftMetricSnapshot {
  regime_version: string | null;
  baseline_generation: number;
  score_semantics: string;
  metric: string;
  reference_sample_digest: string | null;
  current_window_capacity: number;
  valid_reference_count: number;
  total_reference_count: number;
  valid_current_count: number;
  total_current_count: number;
  observed_total_frames: number;
  min_required_samples: number;
  status:
    | "ok"
    | "degraded_baseline"
    | "insufficient_reference_samples"
    | "insufficient_current_samples"
    | "unavailable";
  reason: string;
  psi: number | null;
  psi_bins: number;
  wasserstein: number | null;
  mmd2: number | null;
  mmd_bandwidth: number | null;
}
export interface OverrideCohortStats {
  scope_count: number;
  upstream_valid_count: number;
  human_decisive_count: number;
  paired_count: number;
  overridden_count: number;
  unreviewed_count: number;
  insufficient_count: number;
  upstream_unavailable_count: number;
  conflict_count: number;
  pair_coverage: number | null;
  override_rate: number | null;
}
export interface RegisteredForecastPlugin {
  plugin_id: string;
  name: string;
  version: string;
}
export interface ForecastingSnapshot {
  schema_version: string;
  forecaster_identity: {
    config_sha256: string;
    forecast_contract_version: string;
    forecast_source_sha256: string;
  };
  config: {
    bucket_seconds: 10 | 30 | 60;
    horizons: number[];
    series: string[];
    forecaster: "kalman_holt_v1" | "plugin";
    enable_adaptation?: boolean;
    enable_conformal?: boolean;
    plugin_id: string | null;
    plugin_timeout_seconds: number;
  };
  registered_plugins?: RegisteredForecastPlugin[];
  context: {
    session: string;
    baseline_generation: number;
    context_epoch: number;
    regime_version_id: string | null;
  };
  status: "ok" | "warmup" | "unavailable" | "error";
  error: string;
  series: Record<string, ForecastSeriesSnapshot>;
  distribution_shift: {
    status: string;
    metrics: Record<string, ShiftMetricSnapshot>;
  };
  override_stats: {
    as_of_event_id: number;
    production: OverrideCohortStats;
    cohorts: {
      real_upstream: OverrideCohortStats;
      demo_proxy: OverrideCohortStats;
      synthetic_or_perturbed: OverrideCohortStats;
    };
  };
}
export interface ForecastBacktestJob {
  job_id: string;
  created: number;
  updated: number;
  status:
    | "pending"
    | "running"
    | "succeeded"
    | "failed"
    | "interrupted_after_restart";
  spec: {
    dataset_id: string;
    result_id: string | null;
    series: string[];
    bucket_policy: { bucket_seconds: 10 | 30 | 60 };
    initial_training_buckets: number;
    origin_stride: number;
    horizons: number[];
    clock_policy: {
      mode: "real_capture_time" | "synthetic_clock";
      synthetic_start_utc: string;
      synthetic_step_seconds: number;
    };
    synthetic_degradation: {
      kind: string;
      target_series: string;
      start_bucket_offset: number;
      magnitude: number;
      seed: number;
    } | null;
  };
  report_id: string | null;
  error: string;
}
export interface ForecastHorizonMetrics {
  planned_targets: number;
  issued_predictions: number;
  calibrated_predictions: number;
  valid_actuals: number;
  paired_count: number;
  calibrated_paired_count: number;
  warmup_count: number;
  gap_target_count: number;
  failed_count: number;
  mae: number | null;
  smape: number | null;
  pinball_q10: number | null;
  pinball_q50: number | null;
  pinball_q90: number | null;
  coverage_80: number | null;
  coverage_90: number | null;
}
export interface ForecastReport {
  report_sha256: string;
  schema_version: string;
  forecast_contract_version: string;
  forecast_source_sha256: string;
  forecast_evaluation_source_sha256: string;
  created_utc: number;
  dataset: {
    dataset_id: string;
    name: string;
    manifest_sha256: string;
    sample_count: number;
    baseline_ids: string[];
    evaluation_ids: string[];
    contains_synthetic_or_perturbed: boolean;
  };
  inspection_results: {
    result_id: string | null;
    package_sha256: string | null;
    mode: string;
    provenance: string;
    score_semantics: string;
  };
  protocol: {
    bucket_seconds: number;
    initial_training_buckets: number;
    origin_stride: number;
    origin_count: number;
    horizons: number[];
    clock_policy: {
      mode: "real_capture_time" | "synthetic_clock";
      synthetic_start_utc: string;
      synthetic_step_seconds: number;
    };
    time_provenance: string;
    synthetic_degradation: {
      simulated: boolean;
      kind: string;
      target_series: string;
      start_bucket_offset: number;
      magnitude: number;
      seed: number;
      injected_at_utc: number | null;
    } | null;
  };
  environment: {
    platform: string;
    machine: string;
    python: string;
    numpy: string;
    scipy: string;
  };
  candidates: {
    spec: {
      spec_id: string;
      algorithm: string;
      enable_adaptation: boolean;
      enable_conformal: boolean;
      plugin_id: string | null;
    };
    forecaster_identity: { config_sha256: string };
    series: Record<
      string,
      {
        unit: string;
        total_bucket_entries: number;
        gap_bucket_entries: number;
        horizons: Record<string, ForecastHorizonMetrics>;
        cohorts: Record<string, Record<string, ForecastHorizonMetrics>>;
        changepoint_evaluation: {
          declared_labels: {
            status: "evaluated" | "not_labeled";
            labeled_count: number;
            detected_count: number;
            missed_count: number | null;
            mean_delay_seconds: number | null;
            observation_cutoff_utc: number;
          };
          synthetic_injected: {
            simulated: boolean;
            injected_at_utc: number;
            detected_at_utc: number | null;
            delay_seconds: number | null;
            missed: boolean;
          } | null;
        };
      }
    >;
    cpu_step_latency: {
      update: {
        count: number;
        p50_ms: number | null;
        p95_ms: number | null;
        max_ms: number | null;
      };
      predict: {
        count: number;
        p50_ms: number | null;
        p95_ms: number | null;
        max_ms: number | null;
      };
    };
  }[];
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
