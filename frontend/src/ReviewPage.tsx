import {
  ArrowUpRight,
  BookOpenCheck,
  Check,
  Database,
  Download,
  FileCheck2,
  Layers,
  Search,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useAccess } from "./AccessContext";
import { download, stationScope } from "./api";
import { useApi } from "./ApiScope";
import { Badge, Panel } from "./components";
import { ImageCompare } from "./ImageCompare";
import { InspectionEvidence } from "./InspectionResults";
import type { Act } from "./MonitorPage";
import { SectionTabs } from "./SectionTabs";
import type {
  Bundle,
  DispositionActionKind,
  DriftVerdict,
  Incident,
  ProductVerdict,
  RcaToolPack,
  RecoveryStatus,
  Session,
  State,
} from "./types";
import {
  closureLabels,
  defectLabels,
  dispositionLabels,
  driftLabels,
  driftVerdictLabels,
  gridCellLabels,
  inspectionStatuses,
  lifecycleLabels,
  metrics,
  outcomes,
  persistenceClueLabels,
  productVerdictLabels,
  recoveryStatusLabels,
  sourceLabels,
  stamp,
} from "./types";
import { useSessionValue } from "./useSessionValue";

export function ReviewPage({
  state,
  act,
  initialId,
  initialSession,
  onOpened,
}: {
  state: State;
  act: Act;
  initialId?: number;
  initialSession?: string;
  onOpened: () => void;
}) {
  const { api, apiUrl } = useApi();

  const { can, profile } = useAccess();
  const [session, setSession] = useSessionValue(
    "review:session",
    state.session,
  );
  const [sessions, setSessions] = useState<Session[]>([]);
  const [events, setEvents] = useState<Incident[]>([]);
  const [savedSelected, setSelected] = useSessionValue<number | undefined>(
    `review:selected:${session}`,
    undefined,
  );
  const selected = savedSelected;
  const [bundle, setBundle] = useState<Bundle | null>(null);
  const [filter, setFilter] = useSessionValue("review:filter", "all");
  const [search, setSearch] = useSessionValue("review:search", "");
  const [pages, setPages] = useSessionValue<number[]>(
    `review:pages:${session}:${filter}:${search}`,
    [],
  );
  const before = pages.at(-1);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [queueLoading, setQueueLoading] = useState(true);
  const [sessionsMore, setSessionsMore] = useState(true);
  const draftKey = `review:draft:${session}:${selected}`;
  const [note, setNote] = useSessionValue(draftKey + ":note", "");
  const [outcome, setOutcome] = useSessionValue(
    draftKey + ":outcome",
    "insufficient_evidence",
  );
  const [productVerdict, setProductVerdict] = useSessionValue<ProductVerdict>(
    draftKey + ":product",
    "not_assessed",
  );
  const [driftVerdict, setDriftVerdict] = useSessionValue<DriftVerdict>(
    draftKey + ":drift",
    "not_assessed",
  );
  const [dispositionKind, setDispositionKind] = useSessionValue<
    DispositionActionKind | ""
  >(draftKey + ":disposition", "");
  const [dispositionNote, setDispositionNote] = useSessionValue(
    draftKey + ":dispositionNote",
    "",
  );
  const [recoveryStatus, setRecoveryStatus] = useSessionValue<
    RecoveryStatus | ""
  >(draftKey + ":recovery", "");
  const [recoveryNote, setRecoveryNote] = useSessionValue(
    draftKey + ":recoveryNote",
    "",
  );
  const [recoveryBindEvent, setRecoveryBindEvent] = useSessionValue(
    draftKey + ":recoveryBind",
    false,
  );
  const [context, setContext] = useSessionValue(draftKey + ":context", "");
  const [enrolling, setEnrolling] = useState(false);
  const [publishingCase, setPublishingCase] = useState(false);
  const [rcaPack, setRcaPack] = useState<RcaToolPack | null>(null);
  const [rcaBusy, setRcaBusy] = useState(false);
  const [showHeatmap, setShowHeatmap] = useSessionValue(
    "review:showHeatmap",
    true,
  );
  const [showClusters, setShowClusters] = useSessionValue(
    "review:showClusters",
    true,
  );
  const [refSlot, setRefSlot] = useSessionValue<"baseline" | "previous">(
    "review:refSlot",
    "baseline",
  );
  const [workTab, setWorkTab] = useSessionValue<"decision" | "analysis">(
    "review:workTab",
    "decision",
  );
  const activeWorkTab = profile === "lab" ? "analysis" : workTab;
  const [error, setError] = useState("");
  const [sessionError, setSessionError] = useState("");
  const [queueError, setQueueError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [loading, setLoading] = useState(false);
  const activeEvent = useRef("");
  activeEvent.current = `${session}:${selected}`;
  useEffect(() => {
    if (initialId !== undefined) {
      const targetSession = initialSession ?? state.session;
      try {
        sessionStorage.setItem(
          `spark:${stationScope ? stationScope + ":" : ""}${profile === "lab" ? "lab:" : ""}review:selected:${targetSession}`,
          JSON.stringify(initialId),
        );
      } catch {
        /* optional tab storage */
      }
      setSession(targetSession);
      if (session === targetSession) {
        setSelected(initialId);
        setFilter("all");
        setSearch("");
        setPages([]);
        onOpened();
      }
    }
  }, [initialId, initialSession, session]);
  useEffect(() => {
    api<Session[]>("/sessions")
      .then((data) => {
        setSessions(data);
        setSessionsMore(data.length === 30);
      })
      .catch((e) => setSessionError(e.message));
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setQueueLoading(true);
    setEvents([]);
    setNextBefore(null);
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const term =
          Object.entries(driftLabels).find(
            ([, label]) => label === search.trim(),
          )?.[0] ?? search.trim();
        const data = await api<{
          items: Incident[];
          next_before: number | null;
        }>(
          `/sessions/${session}/incidents?page=true&limit=50&status=${filter}&search=${encodeURIComponent(term)}${before ? `&before=${before}` : ""}`,
          "GET",
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setEvents(data.items);
        setNextBefore(data.next_before);
        setQueueLoading(false);
        setQueueError("");
        if (selected === undefined && data.items.length)
          setSelected(data.items[0].id);
      } catch (e) {
        if (!controller.signal.aborted) {
          setQueueError((e as Error).message);
          setQueueLoading(false);
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(load, 1500);
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [session, selected, filter, search, before]);
  useEffect(() => {
    setBundle(null);
    setDetailError("");
    setLoading(selected !== undefined);
    if (selected === undefined) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const data = await api<Bundle>(
          `/sessions/${session}/incidents/${selected}`,
          "GET",
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setBundle(data);
        setLoading(false);
        setDetailError("");
      } catch (e) {
        if (!controller.signal.aborted) {
          setDetailError((e as Error).message);
          setLoading(false);
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(load, 1500);
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [session, selected]);
  useEffect(() => {
    setRcaPack(null);
  }, [session, selected]);
  const visible = events;
  const payload =
      bundle?.event.id === selected ? bundle?.event.payload : undefined,
    review = bundle?.reviews.at(-1)?.payload,
    latestAssessmentEvent = bundle?.assessments.at(-1),
    assessment = latestAssessmentEvent?.payload,
    hardCase = bundle?.hard_case,
    faultCase = bundle?.fault_case,
    similarCases = bundle?.similar_cases ?? review?.similar_cases ?? [],
    spatialEvidence = payload?.snapshot.spatial_evidence,
    hasHeatmap = Boolean(payload?.images.heatmap),
    topClusters =
      spatialEvidence?.status === "ok"
        ? (spatialEvidence.top_clusters ?? [])
        : [],
    currentImageSha256 = bundle?.current_image_sha256 ?? null;
  const savedProduct: ProductVerdict =
    assessment?.product_verdict ?? "not_assessed";
  const unsavedProductDiff =
    productVerdict !== "not_assessed" && productVerdict !== savedProduct;
  const hardCaseEligible =
    Boolean(latestAssessmentEvent) &&
    (savedProduct === "ok" || savedProduct === "ng") &&
    Boolean(currentImageSha256) &&
    hardCase?.origin_status !== "insufficient_origin" &&
    !unsavedProductDiff;
  const base = `/sessions/${session}/incidents/${selected}`;
  const timeline = [
    ...(bundle?.lifecycle_events ?? []).map((event) => ({
      ...event,
      text: closureLabels[event.payload.reason] ?? event.payload.reason,
    })),
    ...(bundle?.updates ?? []).map((event) => ({
      ...event,
      text: `新增证据 · ${driftLabels[event.payload.rule_report.drift_type]} · 检测${inspectionStatuses[event.payload.detection.status]}${event.payload.detection.metadata?.result?.error ? ` · ${event.payload.detection.metadata.result.error}` : ""}`,
    })),
  ].sort((left, right) => left.id - right.id);
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>{profile === "lab" ? "实验事件" : "事件复核"}</h1>
        </div>
        <div className="heading-actions">
          {profile !== "lab" && bundle && selected !== undefined && (
            <a
              className="button"
              href={apiUrl(
                `/api/sessions/${session}/audit-package?incident_id=${selected}`,
              )}
              download
            >
              <Download size={16} />
              下载单事件合规审计包
            </a>
          )}
          <button
            disabled={!bundle}
            onClick={() => download(`spark-event-${selected}.json`, bundle)}
          >
            <Download size={16} />
            导出事件证据
          </button>
        </div>
      </div>
      {[sessionError, queueError, detailError, error]
        .filter(Boolean)
        .map((message, index) => (
          <div key={index} role="alert" className="notice danger">
            {message}
          </div>
        ))}
      <div className="review-layout">
        <aside className="event-list-panel">
          <div className="event-list-header">
            <h2>
              事件队列 <small>{events.length}</small>
            </h2>
            <label className="sr-only" htmlFor="session">
              采集会话
            </label>
            <select
              id="session"
              value={session}
              onChange={(e) => {
                setSession(e.target.value);
              }}
            >
              <option value={state.session}>当前会话</option>
              {sessions
                .filter((s) => s.session !== state.session)
                .map((s) => (
                  <option key={s.session} value={s.session}>
                    历史 · {new Date(s.started * 1000).toLocaleString("zh-CN")}
                  </option>
                ))}
            </select>
            {sessionsMore && (
              <button
                className="text-button"
                onClick={async () => {
                  try {
                    const data = await api<Session[]>(
                      `/sessions?offset=${sessions.length}`,
                    );
                    setSessions([...sessions, ...data]);
                    setSessionsMore(data.length === 30);
                  } catch (e) {
                    setError((e as Error).message);
                  }
                }}
              >
                加载更早会话
              </button>
            )}
            <div className="search-field">
              <Search size={15} />
              <input
                aria-label="搜索事件"
                placeholder="搜索事件或编号…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
            <div className="segmented">
              <button
                className={filter === "all" ? "active" : ""}
                aria-pressed={filter === "all"}
                onClick={() => setFilter("all")}
              >
                全部
              </button>
              <button
                className={filter === "pending" ? "active" : ""}
                aria-pressed={filter === "pending"}
                onClick={() => setFilter("pending")}
              >
                待复核
              </button>
              <button
                className={filter === "done" ? "active" : ""}
                aria-pressed={filter === "done"}
                onClick={() => setFilter("done")}
              >
                已记录
              </button>
            </div>
          </div>
          <div className="event-list">
            {visible.map((e) => (
              <button
                key={e.id}
                className={`event-card ${selected === e.id ? "active" : ""}`}
                aria-pressed={selected === e.id}
                onClick={() => setSelected(e.id)}
              >
                <div>
                  <Badge tone={e.assessment ? "green" : "orange"}>
                    {e.assessment ? outcomes[e.assessment.outcome] : "待复核"}
                  </Badge>
                  <small>#{e.id}</small>
                </div>
                <strong>{driftLabels[e.drift_type]}</strong>
                <p>
                  {stamp(e.created)}{" "}
                  <span>
                    帧 {e.frame} · B{e.baseline_generation}
                  </span>
                </p>
                <small>
                  {lifecycleLabels[e.lifecycle.state]} ·{" "}
                  {sourceLabels[e.source]}
                  {e.injected ? " / 软件扰动" : ""}
                </small>
              </button>
            ))}
            {!visible.length && (
              <div className="empty-inline">
                <FileCheck2 />
                <span>
                  {queueLoading
                    ? "正在读取事件…"
                    : queueError
                      ? "事件读取失败，请检查服务"
                      : "暂无匹配事件"}
                </span>
              </div>
            )}
          </div>
          <div className="list-footer actions">
            <button
              disabled={!pages.length || queueLoading}
              onClick={() => setPages(pages.slice(0, -1))}
            >
              上一页
            </button>
            <span>
              第 {pages.length + 1} 页 · {events.length} 条
            </span>
            <button
              disabled={nextBefore === null || queueLoading}
              onClick={() => {
                if (nextBefore !== null) setPages([...pages, nextBefore]);
              }}
            >
              下一页
            </button>
          </div>
        </aside>
        <div className="event-detail">
          {!payload ? (
            <div className="empty-state">
              <FileCheck2 size={42} />
              <h2>{loading ? "正在读取事件证据…" : "选择一条事件"}</h2>
            </div>
          ) : (
            <>
              <div className="review-header-strip">
                <div className="detail-heading">
                  <div className="detail-title-group">
                    <h2>{driftLabels[payload.rule_report.drift_type]}</h2>
                    <span className="muted small">
                      #{selected} · 帧 {payload.frame} · B
                      {payload.baseline_generation}
                    </span>
                  </div>
                  <Badge
                    tone={payload.synthetic || payload.injected ? "orange" : ""}
                  >
                    {payload.synthetic || payload.injected
                      ? "合成证据"
                      : "真实采集"}
                  </Badge>
                </div>
                <Panel
                  title="告警生命周期"
                  className="lifecycle-compact-panel"
                  action={
                    <Badge
                      tone={
                        bundle?.lifecycle.state === "active" ? "orange" : "blue"
                      }
                    >
                      {bundle && lifecycleLabels[bundle.lifecycle.state]}
                    </Badge>
                  }
                >
                  <div
                    className="episode-timeline"
                    data-testid="episode-timeline"
                  >
                    {timeline.map((event) => (
                      <p key={event.id} className="muted small">
                        {stamp(event.created)} · 帧 {event.payload.frame} · B
                        {event.payload.baseline_generation}：{event.text}
                      </p>
                    ))}
                  </div>
                </Panel>
              </div>
              {payload.sample && (
                <div className="notice">
                  样本 {payload.sample.id} · 批次 {payload.sample.batch} ·
                  导入标签：{defectLabels[payload.sample.label.defect]} /{" "}
                  {payload.sample.label.cause}
                  {payload.sample.perturbation !== "none" &&
                    ` · 软件扰动：${payload.sample.perturbation}`}
                </div>
              )}
              <div className="review-workbench">
                <div className="review-canvas-col">
                  <div className="panel review-image-panel">
                    <ImageCompare
                      identity={`${session}:${selected}`}
                      extraTools={
                        <>
                          <div
                            className="segmented"
                            role="group"
                            aria-label="对照图像源"
                          >
                            <button
                              type="button"
                              className={refSlot === "baseline" ? "active" : ""}
                              aria-pressed={refSlot === "baseline"}
                              onClick={() => setRefSlot("baseline")}
                            >
                              基线 B{payload.baseline_generation}
                            </button>
                            <button
                              type="button"
                              className={refSlot === "previous" ? "active" : ""}
                              aria-pressed={refSlot === "previous"}
                              onClick={() => setRefSlot("previous")}
                            >
                              前一采样
                            </button>
                          </div>
                          {hasHeatmap && (
                            <button
                              type="button"
                              aria-pressed={showHeatmap}
                              className={showHeatmap ? "active" : ""}
                              onClick={() => setShowHeatmap(!showHeatmap)}
                            >
                              <Layers size={13} />
                              热力图叠加
                            </button>
                          )}
                          {topClusters.length > 0 && (
                            <button
                              type="button"
                              aria-pressed={showClusters}
                              className={showClusters ? "active" : ""}
                              onClick={() => setShowClusters(!showClusters)}
                            >
                              簇框标注 ({topClusters.length})
                            </button>
                          )}
                        </>
                      }
                      images={[
                        {
                          label: "事件图像",
                          src: `data:image/png;base64,${payload.images.current}`,
                          overlaySrc:
                            hasHeatmap && showHeatmap
                              ? `data:image/png;base64,${payload.images.heatmap}`
                              : null,
                          clusters: showClusters ? topClusters : undefined,
                        },
                        refSlot === "previous"
                          ? {
                              label: "前一采样",
                              src: payload.images.previous
                                ? `data:image/png;base64,${payload.images.previous}`
                                : null,
                            }
                          : {
                              label: `基线 B${payload.baseline_generation}`,
                              src: payload.images.baseline
                                ? `data:image/png;base64,${payload.images.baseline}`
                                : null,
                            },
                      ]}
                    />
                  </div>
                  <Panel title="测量事实">
                    <table>
                      <thead>
                        <tr>
                          <th>指标</th>
                          <th>当前</th>
                          <th>基线</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(metrics).map(([key, label]) => (
                          <tr key={key}>
                            <td>{label}</td>
                            <td>
                              {payload.snapshot.current_metrics.image_quality[
                                key
                              ].toFixed(1)}
                            </td>
                            <td>
                              {payload.snapshot.baseline.image_quality[
                                key
                              ].toFixed(1)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    <div className="rule-evidence">
                      {payload.rule_report.evidence.map((e, i) => (
                        <div key={i}>
                          <ArrowUpRight size={15} />
                          {e}
                        </div>
                      ))}
                    </div>
                    {payload.snapshot.warmup && (
                      <div className="notice">
                        窗口预热或检测结果不完整，尚无一致性结论。
                      </div>
                    )}
                    {payload.inspection_source && (
                      <InspectionEvidence
                        source={payload.inspection_source}
                        detection={payload.detection}
                        availability={payload.detection_availability}
                      />
                    )}
                    {spatialEvidence?.status === "ok" && (
                      <div className="spatial-evidence-box">
                        <div className="spatial-evidence-head">
                          <strong>空间语义证据</strong>
                          <span className="muted small">
                            保分旁路提取 · 不改动检测分数与判定阈值
                          </span>
                        </div>
                        <div className="spatial-metrics-grid">
                          {spatialEvidence.peak_to_median_ratio != null && (
                            <div>
                              <span>峰均能量比</span>
                              <strong>
                                {spatialEvidence.peak_to_median_ratio.toFixed(
                                  2,
                                )}
                                ×
                              </strong>
                            </div>
                          )}
                          {spatialEvidence.exceed_area_ratio != null && (
                            <div>
                              <span>超阈值面积</span>
                              <strong>
                                {(
                                  spatialEvidence.exceed_area_ratio * 100
                                ).toFixed(2)}
                                %
                              </strong>
                            </div>
                          )}
                          {spatialEvidence.edge_halo_ratio != null && (
                            <div>
                              <span>边缘重影占比</span>
                              <strong>
                                {(
                                  spatialEvidence.edge_halo_ratio * 100
                                ).toFixed(1)}
                                %
                              </strong>
                            </div>
                          )}
                          {spatialEvidence.cross_frame && (
                            <div>
                              <span>跨帧空间 IoU</span>
                              <strong>
                                {spatialEvidence.cross_frame.spatial_iou != null
                                  ? spatialEvidence.cross_frame.spatial_iou.toFixed(
                                      2,
                                    )
                                  : "—"}
                              </strong>
                            </div>
                          )}
                          {spatialEvidence.layer_decomposition
                            ?.shallow_to_deep_ratio != null && (
                            <div>
                              <span>浅深层能量比</span>
                              <strong>
                                {spatialEvidence.layer_decomposition.shallow_to_deep_ratio.toFixed(
                                  2,
                                )}
                              </strong>
                            </div>
                          )}
                        </div>
                        {spatialEvidence.cross_frame && (
                          <p className="muted small">
                            跨帧线索：
                            {persistenceClueLabels[
                              spatialEvidence.cross_frame.persistence_clue
                            ] ?? spatialEvidence.cross_frame.persistence_clue}
                            {spatialEvidence.cross_frame.active_mask_streak >
                              0 &&
                              `（连续超阈值 ${spatialEvidence.cross_frame.active_mask_streak} 帧）`}
                          </p>
                        )}
                        {topClusters.length > 0 && (
                          <div className="spatial-cluster-tags">
                            {topClusters.map((cluster) => (
                              <span
                                key={cluster.rank}
                                className="spatial-cluster-tag"
                              >
                                #{cluster.rank}{" "}
                                {gridCellLabels[cluster.grid_cell] ??
                                  cluster.grid_cell}{" "}
                                · {(cluster.area_ratio * 100).toFixed(2)}% ·
                                细长 {cluster.elongation.toFixed(1)}
                                {cluster.in_roi ? "" : " · ROI外"}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </Panel>
                </div>
                <div className="review-workflow-col">
                  {profile !== "lab" && (
                    <SectionTabs
                      id="review-work"
                      label="复核工作流分区"
                      items={[
                        { id: "decision", title: "人工裁决与入库" },
                        {
                          id: "analysis",
                          title: review
                            ? "智能归因与取证 · 已生成"
                            : "智能归因与取证",
                        },
                      ]}
                      value={activeWorkTab}
                      onChange={(val) =>
                        setWorkTab(val as "decision" | "analysis")
                      }
                    />
                  )}
                  <section
                    role={profile !== "lab" ? "tabpanel" : undefined}
                    id="review-work-panel-analysis"
                    aria-labelledby={
                      profile !== "lab" ? "review-work-tab-analysis" : undefined
                    }
                    hidden={activeWorkTab !== "analysis"}
                  >
                    <Panel title="原因假设" action={<Sparkles size={17} />}>
                      {bundle?.errors.map((e) => (
                        <div className="notice danger" key={e.id}>
                          {e.payload.error}
                        </div>
                      ))}
                      {review ? (
                        <>
                          <Badge tone="blue">
                            模型假设：{driftLabels[review.analysis.drift_type]}
                          </Badge>
                          <p>{review.analysis.root_cause}</p>
                          {review.analysis.disambiguation_summary && (
                            <div className="disambiguation-callout">
                              <strong>多源消歧结论：</strong>
                              {review.analysis.disambiguation_summary}
                              {!!review.analysis.referenced_case_ids
                                ?.length && (
                                <span className="muted small">
                                  {" "}
                                  （引用案例：
                                  {review.analysis.referenced_case_ids.join(
                                    ", ",
                                  )}
                                  ）
                                </span>
                              )}
                            </div>
                          )}
                          {review.evidence_warnings.map((w, i) => (
                            <div className="notice" key={i}>
                              {w}
                            </div>
                          ))}
                          <h3>模型引用的证据</h3>
                          <ul>
                            {review.analysis.evidence.map((v, i) => (
                              <li key={i}>{v}</li>
                            ))}
                          </ul>
                          <h3>竞争解释与验证</h3>
                          <ul>
                            {[
                              ...review.analysis.alternative_causes,
                              ...review.analysis.verification_steps,
                            ].map((v, i) => (
                              <li key={i}>{v}</li>
                            ))}
                          </ul>
                          <details>
                            <summary>人工核验建议</summary>
                            <ul>
                              {review.analysis.recommendations.map((v, i) => (
                                <li key={i}>{v}</li>
                              ))}
                            </ul>
                          </details>
                          <details>
                            <summary>原始模型响应</summary>
                            <pre>{review.raw_response}</pre>
                          </details>
                        </>
                      ) : (
                        <div className="model-empty">
                          <Sparkles size={24} />
                          <span>
                            {state.model.pending
                              ? "模型正在复核快照…"
                              : "该事件尚无模型结论"}
                          </span>
                        </div>
                      )}
                      <div className="cbr-section">
                        <div className="cbr-section-head">
                          <h3>本机相似历史故障案例（CBR）</h3>
                          <span className="muted small">
                            {similarCases.length > 0
                              ? `匹配 ${similarCases.length} 条同源已验证案例`
                              : "真实与合成案例严格隔离检索"}
                          </span>
                        </div>
                        {similarCases.length > 0 ? (
                          <div className="cbr-case-list">
                            {similarCases.map((item) => (
                              <div key={item.case_id} className="cbr-case-card">
                                <div className="cbr-case-top">
                                  <strong>{item.case_id}</strong>
                                  <div className="cbr-case-badges">
                                    <Badge
                                      tone={
                                        item.origin === "real"
                                          ? "green"
                                          : "orange"
                                      }
                                    >
                                      {item.origin === "real"
                                        ? "真实采集"
                                        : "合成对照"}
                                    </Badge>
                                    <span className="cbr-sim-pill">
                                      相似度{" "}
                                      {(item.similarity * 100).toFixed(0)}%
                                    </span>
                                  </div>
                                </div>
                                <p className="small">
                                  {driftLabels[item.drift_type] ??
                                    item.drift_type}{" "}
                                  · 有效处置：
                                  <strong>
                                    {dispositionLabels[
                                      item.disposition_action
                                    ] ?? item.disposition_action}
                                  </strong>
                                  {item.recovery_seconds != null &&
                                    ` · 恢复耗时 ${item.recovery_seconds.toFixed(0)}s`}
                                  {item.primary_grid_cell &&
                                    ` · 方位 ${gridCellLabels[item.primary_grid_cell] ?? item.primary_grid_cell}`}
                                </p>
                                {(item.disposition_note ||
                                  item.confirmed_note) && (
                                  <p className="muted small">
                                    {item.disposition_note ||
                                      item.confirmed_note}
                                  </p>
                                )}
                              </div>
                            ))}
                          </div>
                        ) : (
                          <p className="muted small">
                            当前来源域暂无满足相似度阈值的已验证历史故障案例。
                          </p>
                        )}
                      </div>
                      {profile !== "lab" && (
                        <div className="rca-tools-section">
                          <div className="cbr-section-head">
                            <h3>按需只读取证（Agentic RCA）</h3>
                            <button
                              type="button"
                              disabled={rcaBusy || selected === undefined}
                              onClick={async () => {
                                if (selected === undefined) return;
                                const target = `${session}:${selected}`;
                                setRcaBusy(true);
                                setError("");
                                try {
                                  const res = await api<RcaToolPack>(
                                    `${base}/rca-tools?window_hours=24`,
                                  );
                                  if (activeEvent.current === target)
                                    setRcaPack(res);
                                } catch (e) {
                                  setError((e as Error).message);
                                } finally {
                                  setRcaBusy(false);
                                }
                              }}
                            >
                              {rcaBusy ? "正在执行取证…" : "运行有界只读取证"}
                            </button>
                          </div>
                          {(rcaPack ?? review?.rca_tools) ? (
                            <div className="rca-tool-trace">
                              {(rcaPack ?? review?.rca_tools)!.summary_clues
                                .length > 0 && (
                                <ul className="rca-clue-list">
                                  {(rcaPack ??
                                    review?.rca_tools)!.summary_clues.map(
                                    (clue, idx) => (
                                      <li key={idx}>{clue}</li>
                                    ),
                                  )}
                                </ul>
                              )}
                              <div className="spatial-cluster-tags">
                                {(rcaPack ??
                                  review?.rca_tools)!.tool_results.map((tr) => (
                                  <span
                                    key={tr.tool}
                                    className="spatial-cluster-tag"
                                  >
                                    {tr.tool} · {tr.status} ·{" "}
                                    {tr.elapsed_ms.toFixed(1)}ms
                                  </span>
                                ))}
                              </div>
                              <p className="muted small">
                                {(rcaPack ?? review?.rca_tools)!.scope_boundary}
                              </p>
                            </div>
                          ) : (
                            <p className="muted small">
                              无外部命令权限，仅聚合近 24h
                              趋势、历史案例、工况／记忆库变更记录与候选局部裁剪框。
                            </p>
                          )}
                        </div>
                      )}
                      {profile !== "lab" && (
                        <>
                          <label>
                            现场补充记录
                            <textarea
                              aria-label="现场补充记录"
                              disabled={!can("review", "review")}
                              value={context}
                              onChange={(e) => setContext(e.target.value)}
                              maxLength={2000}
                              placeholder="例如：近期调整过光源，曝光参数尚未检查。"
                            />
                          </label>
                          <button
                            disabled={
                              !can("review", "review") ||
                              !state.model.connected ||
                              state.model.pending ||
                              session !== state.session
                            }
                            onClick={() =>
                              act(
                                base + "/review",
                                { context },
                                "已提交本地模型复核。",
                              )
                            }
                          >
                            <Sparkles size={15} />
                            请求模型复核
                          </button>
                        </>
                      )}
                    </Panel>
                  </section>
                  {profile !== "lab" && (
                    <section
                      role="tabpanel"
                      id="review-work-panel-decision"
                      aria-labelledby="review-work-tab-decision"
                      hidden={activeWorkTab !== "decision"}
                    >
                      <Panel title="人工结论" action={<FileCheck2 size={17} />}>
                        {assessment && (
                          <div className="saved-assessment">
                            <Check size={16} />
                            <div>
                              <strong>
                                已记录：{outcomes[assessment.outcome]}
                              </strong>
                              <p className="muted small">
                                {assessment.actor
                                  ? `${assessment.actor} · `
                                  : ""}
                                产品：
                                {
                                  productVerdictLabels[
                                    assessment.product_verdict ?? "not_assessed"
                                  ]
                                }{" "}
                                · 漂移：
                                {
                                  driftVerdictLabels[
                                    assessment.drift_verdict ?? "not_assessed"
                                  ]
                                }
                                {assessment.disposition_action
                                  ? ` · 处置：${dispositionLabels[assessment.disposition_action.action]}`
                                  : ""}
                                {assessment.recovery_observation
                                  ? ` · 观察：${recoveryStatusLabels[assessment.recovery_observation.status]}`
                                  : ""}
                              </p>
                              <p>{assessment.note}</p>
                            </div>
                          </div>
                        )}
                        {hardCase && hardCase.status !== "not_enrolled" && (
                          <div
                            className={`notice ${hardCase.status === "verification_required" || hardCase.matches_latest_assessment === false ? "warn" : ""}`}
                          >
                            <strong>
                              {hardCase.status === "enrolled"
                                ? "已入共享难例池"
                                : "难例入池待核对"}
                            </strong>
                            {hardCase.batch_id && hardCase.sample_id && (
                              <>
                                {" · "}批次 {hardCase.batch_id.slice(0, 8)} /
                                样本 {hardCase.sample_id.slice(0, 8)}
                              </>
                            )}
                            {hardCase.matches_latest_assessment === false &&
                              hardCase.assessment_id !== null && (
                                <>
                                  {" · "}与最新评估不同（入池绑定评估 #
                                  {hardCase.assessment_id}）
                                </>
                              )}
                            {hardCase.error ? ` · ${hardCase.error}` : ""}
                          </div>
                        )}
                        <form
                          onSubmit={async (e) => {
                            e.preventDefault();
                            const target = `${session}:${selected}`;
                            const nowIso = new Date().toISOString();
                            const body = {
                              outcome,
                              note,
                              product_verdict: productVerdict,
                              drift_verdict: driftVerdict,
                              disposition_action: dispositionKind
                                ? {
                                    action: dispositionKind,
                                    note: dispositionNote,
                                    performed_at: nowIso,
                                  }
                                : null,
                              recovery_observation: recoveryStatus
                                ? {
                                    status: recoveryStatus,
                                    note: recoveryNote,
                                    observed_at: nowIso,
                                    evidence:
                                      recoveryBindEvent &&
                                      selected !== undefined &&
                                      payload
                                        ? [
                                            {
                                              session,
                                              baseline_generation:
                                                payload.baseline_generation,
                                              frame: payload.frame,
                                              event_id: selected,
                                            },
                                          ]
                                        : [],
                                  }
                                : null,
                            };
                            if (
                              await act(
                                base + "/assessment",
                                body,
                                "人工复核已保存。",
                              )
                            ) {
                              try {
                                const updated = await api<Bundle>(base);
                                if (activeEvent.current === target)
                                  setBundle(updated);
                              } catch (e) {
                                setError((e as Error).message);
                              }
                            }
                          }}
                        >
                          <div className="field-grid two-col">
                            <label>
                              核验结论
                              <select
                                disabled={!can("review", "assessment")}
                                aria-label="核验结论"
                                value={outcome}
                                onChange={(e) => setOutcome(e.target.value)}
                              >
                                {Object.entries(outcomes).map(
                                  ([value, label]) => (
                                    <option key={value} value={value}>
                                      {label}
                                    </option>
                                  ),
                                )}
                              </select>
                            </label>
                            <label>
                              产品判定
                              <select
                                disabled={!can("review", "assessment")}
                                aria-label="产品判定"
                                value={productVerdict}
                                onChange={(e) =>
                                  setProductVerdict(
                                    e.target.value as ProductVerdict,
                                  )
                                }
                              >
                                {Object.entries(productVerdictLabels).map(
                                  ([value, label]) => (
                                    <option key={value} value={value}>
                                      {label}
                                    </option>
                                  ),
                                )}
                              </select>
                            </label>
                            <label>
                              工况漂移判断
                              <select
                                disabled={!can("review", "assessment")}
                                aria-label="工况漂移判断"
                                value={driftVerdict}
                                onChange={(e) =>
                                  setDriftVerdict(
                                    e.target.value as DriftVerdict,
                                  )
                                }
                              >
                                {Object.entries(driftVerdictLabels).map(
                                  ([value, label]) => (
                                    <option key={value} value={value}>
                                      {label}
                                    </option>
                                  ),
                                )}
                              </select>
                            </label>
                            <label>
                              处置动作
                              <select
                                disabled={!can("review", "assessment")}
                                aria-label="处置动作"
                                value={dispositionKind}
                                onChange={(e) =>
                                  setDispositionKind(
                                    e.target.value as
                                      | DispositionActionKind
                                      | "",
                                  )
                                }
                              >
                                <option value="">未记录处置</option>
                                {Object.entries(dispositionLabels).map(
                                  ([value, label]) => (
                                    <option key={value} value={value}>
                                      {label}
                                    </option>
                                  ),
                                )}
                              </select>
                            </label>
                          </div>
                          {dispositionKind && (
                            <label>
                              处置说明
                              <input
                                aria-label="处置说明"
                                disabled={!can("review", "assessment")}
                                maxLength={2000}
                                value={dispositionNote}
                                onChange={(e) =>
                                  setDispositionNote(e.target.value)
                                }
                                placeholder="可选：记录清洁、调光或治具调整细节"
                              />
                            </label>
                          )}
                          <label>
                            处置后观察
                            <select
                              disabled={!can("review", "assessment")}
                              aria-label="处置后观察"
                              value={recoveryStatus}
                              onChange={(e) =>
                                setRecoveryStatus(
                                  e.target.value as RecoveryStatus | "",
                                )
                              }
                            >
                              <option value="">未记录观察</option>
                              {Object.entries(recoveryStatusLabels).map(
                                ([value, label]) => (
                                  <option key={value} value={value}>
                                    {label}
                                  </option>
                                ),
                              )}
                            </select>
                          </label>
                          {recoveryStatus && (
                            <>
                              <label>
                                观察说明
                                <input
                                  aria-label="观察说明"
                                  disabled={!can("review", "assessment")}
                                  maxLength={2000}
                                  value={recoveryNote}
                                  onChange={(e) =>
                                    setRecoveryNote(e.target.value)
                                  }
                                  placeholder="可选：记录观察依据（人工观察不自动复位告警）"
                                />
                              </label>
                              <label className="check-label">
                                <input
                                  type="checkbox"
                                  disabled={!can("review", "assessment")}
                                  checked={recoveryBindEvent}
                                  onChange={(e) =>
                                    setRecoveryBindEvent(e.target.checked)
                                  }
                                />
                                绑定当前事件帧 #{payload.frame}（B
                                {payload.baseline_generation}）作为证据引用
                              </label>
                            </>
                          )}
                          <label>
                            复核记录
                            <textarea
                              aria-label="复核记录"
                              disabled={!can("review", "assessment")}
                              required
                              maxLength={2000}
                              value={note}
                              onChange={(e) => setNote(e.target.value)}
                              placeholder="记录检查方法、观察结果与仍缺少的证据。"
                            />
                          </label>

                          <div className="actions">
                            <button
                              type="button"
                              disabled={!can("review", "assessment")}
                              onClick={() => {
                                setNote("");
                                setContext("");
                                setOutcome("insufficient_evidence");
                                setProductVerdict("not_assessed");
                                setDriftVerdict("not_assessed");
                                setDispositionKind("");
                                setDispositionNote("");
                                setRecoveryStatus("");
                                setRecoveryNote("");
                                setRecoveryBindEvent(false);
                              }}
                            >
                              清空此事件草稿
                            </button>
                            <button
                              disabled={!can("review", "assessment")}
                              className="primary"
                              type="submit"
                            >
                              <Check size={15} />
                              记录人工复核
                            </button>
                          </div>
                        </form>
                        <div className="hard-case-bar">
                          <div className="muted small">
                            {!currentImageSha256
                              ? "当前事件缺少有效冻结图像，无法入池"
                              : hardCase?.origin_status ===
                                  "insufficient_origin"
                                ? hardCase.origin_detail ||
                                  "来源声明不足，无法自动入池"
                                : unsavedProductDiff
                                  ? "草稿中的产品判定尚未保存，请先记录人工复核"
                                  : !latestAssessmentEvent ||
                                      (savedProduct !== "ok" &&
                                        savedProduct !== "ng")
                                    ? "保存产品 OK 或 NG 结论后可加入共享难例池"
                                    : `可按评估 #${latestAssessmentEvent.id}（${productVerdictLabels[savedProduct]}）无损入池`}
                          </div>
                          <button
                            type="button"
                            disabled={
                              !can("hard_cases", "enroll_hard_case") ||
                              enrolling ||
                              (hardCase?.status === "verification_required"
                                ? !currentImageSha256
                                : !hardCaseEligible ||
                                  (hardCase?.status === "enrolled" &&
                                    hardCase.matches_latest_assessment ===
                                      true))
                            }
                            onClick={async () => {
                              const repairId =
                                hardCase?.status === "verification_required" &&
                                hardCase.assessment_id !== null
                                  ? hardCase.assessment_id
                                  : latestAssessmentEvent?.id;
                              if (!repairId || !currentImageSha256) return;
                              const target = `${session}:${selected}`;
                              setEnrolling(true);
                              setError("");
                              try {
                                await api(base + "/hard-case", "POST", {
                                  assessment_id: repairId,
                                  image_sha256: currentImageSha256,
                                });
                                const updated = await api<Bundle>(base);
                                if (activeEvent.current === target)
                                  setBundle(updated);
                              } catch (e) {
                                setError((e as Error).message);
                                try {
                                  const updated = await api<Bundle>(base);
                                  if (activeEvent.current === target)
                                    setBundle(updated);
                                } catch {
                                  /* preserve primary error */
                                }
                              } finally {
                                setEnrolling(false);
                              }
                            }}
                          >
                            <Database size={15} />
                            {hardCase?.status === "verification_required"
                              ? "补齐入池记录"
                              : hardCase?.status === "enrolled" &&
                                  hardCase.matches_latest_assessment
                                ? "已入难例池"
                                : "加入难例池"}
                          </button>
                        </div>
                        {faultCase && faultCase.status !== "not_published" && (
                          <div
                            className={`notice ${faultCase.matches_latest_assessment === false ? "warn" : ""}`}
                          >
                            <strong>
                              已入本机故障记忆库：{faultCase.case_id}
                            </strong>
                            {faultCase.disposition_action && (
                              <>
                                {" · "}处置：
                                {dispositionLabels[
                                  faultCase.disposition_action
                                ] ?? faultCase.disposition_action}
                              </>
                            )}
                            {faultCase.recovery_seconds != null && (
                              <>
                                {" · "}恢复耗时{" "}
                                {faultCase.recovery_seconds.toFixed(0)}s
                              </>
                            )}
                            {faultCase.matches_latest_assessment === false &&
                              faultCase.assessment_id !== null && (
                                <>
                                  {" · "}绑定早期评估 #{faultCase.assessment_id}
                                </>
                              )}
                          </div>
                        )}
                        <div className="hard-case-bar">
                          <div className="muted small">
                            {faultCase?.status === "published" &&
                            faultCase.matches_latest_assessment
                              ? `当前评估 #${faultCase.assessment_id} 已沉淀为故障案例 ${faultCase.case_id}`
                              : faultCase?.qualification_reason ||
                                (latestAssessmentEvent
                                  ? `满足确认变化、有效处置与已恢复验证，可按评估 #${latestAssessmentEvent.id} 沉淀至本机 CBR 故障库`
                                  : "确认变化、记录有效处置并验证恢复后可沉淀为本机 CBR 故障案例")}
                          </div>
                          <button
                            type="button"
                            disabled={
                              !can("fault_cases", "create_fault_case") ||
                              publishingCase ||
                              !latestAssessmentEvent ||
                              !faultCase?.qualified ||
                              (faultCase.status === "published" &&
                                faultCase.matches_latest_assessment === true)
                            }
                            onClick={async () => {
                              if (!latestAssessmentEvent) return;
                              const target = `${session}:${selected}`;
                              setPublishingCase(true);
                              setError("");
                              try {
                                await api(base + "/fault-case", "POST", {
                                  assessment_id: latestAssessmentEvent.id,
                                });
                                const updated = await api<Bundle>(base);
                                if (activeEvent.current === target)
                                  setBundle(updated);
                              } catch (e) {
                                setError((e as Error).message);
                              } finally {
                                setPublishingCase(false);
                              }
                            }}
                          >
                            <BookOpenCheck size={15} />
                            {faultCase?.status === "published" &&
                            faultCase.matches_latest_assessment
                              ? "已沉淀故障案例"
                              : "沉淀为故障案例"}
                          </button>
                        </div>
                        {assessment?.outcome === "false_alarm" &&
                          savedProduct === "ok" &&
                          currentImageSha256 && (
                            <p className="muted small">
                              良性误报事件 #{selected}（评估 #
                              {latestAssessmentEvent?.id}
                              ）已具备无损原图摘要，管理员可在「采集与维护 →
                              实时视觉检测」中执行 DensePatchMemory
                              免重训误报消除并生成新候选版本。
                            </p>
                          )}
                        <details>
                          <summary>
                            核验历史 · {bundle?.assessments.length ?? 0} 条
                          </summary>
                          {bundle?.assessments.map((e) => (
                            <p key={e.id}>
                              {stamp(e.created)} · #{e.id} ·{" "}
                              {outcomes[e.payload.outcome]}
                              {e.payload.actor ? ` · ${e.payload.actor}` : ""} ·
                              产品{" "}
                              {
                                productVerdictLabels[
                                  e.payload.product_verdict ?? "not_assessed"
                                ]
                              }{" "}
                              / 漂移{" "}
                              {
                                driftVerdictLabels[
                                  e.payload.drift_verdict ?? "not_assessed"
                                ]
                              }
                              {e.payload.disposition_action
                                ? ` / 处置 ${dispositionLabels[e.payload.disposition_action.action]}`
                                : ""}
                              {e.payload.recovery_observation
                                ? ` / 观察 ${recoveryStatusLabels[e.payload.recovery_observation.status]}`
                                : ""}
                              <br />
                              {e.payload.note}
                            </p>
                          ))}
                        </details>
                      </Panel>
                    </section>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  );
}
