import {
  ArrowUpRight,
  Check,
  Download,
  FileCheck2,
  Search,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useAccess } from "./AccessContext";
import { download, stationScope } from "./api";
import { useApi } from "./ApiScope";
import { Badge, ImageView, Panel } from "./components";
import { ImageCompare } from "./ImageCompare";
import { InspectionEvidence } from "./InspectionResults";
import type { Act } from "./MonitorPage";
import type { Bundle, Incident, Session, State } from "./types";
import {
  closureLabels,
  defectLabels,
  driftLabels,
  inspectionStatuses,
  lifecycleLabels,
  metrics,
  outcomes,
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
  const { api } = useApi();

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
  const [context, setContext] = useSessionValue(draftKey + ":context", "");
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
  const visible = events;
  const payload =
      bundle?.event.id === selected ? bundle?.event.payload : undefined,
    review = bundle?.reviews.at(-1)?.payload,
    assessment = bundle?.assessments.at(-1)?.payload;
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
        <button
          disabled={!bundle}
          onClick={() => download(`spark-event-${selected}.json`, bundle)}
        >
          <Download size={16} />
          导出事件证据
        </button>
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
              <div className="detail-heading">
                <div>
                  <h2>{driftLabels[payload.rule_report.drift_type]}</h2>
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
              {payload.sample && (
                <div className="notice">
                  样本 {payload.sample.id} · 批次 {payload.sample.batch} ·
                  导入标签：{defectLabels[payload.sample.label.defect]} /{" "}
                  {payload.sample.label.cause}
                  <br />
                  {payload.sample.perturbation !== "none" &&
                    `软件扰动：${payload.sample.perturbation}`}
                </div>
              )}
              <div className="review-evidence">
                <div>
                  <ImageCompare
                    identity={`${session}:${selected}`}
                    images={[
                      {
                        label: "事件图像",
                        src: `data:image/png;base64,${payload.images.current}`,
                      },
                      {
                        label: `基线 B${payload.baseline_generation}`,
                        src: payload.images.baseline
                          ? `data:image/png;base64,${payload.images.baseline}`
                          : null,
                      },
                    ]}
                  />
                  <div className="image-grid thumbnails">
                    {["previous"].map((key) => (
                      <ImageView
                        key={key}
                        compact
                        label={
                          key === "previous"
                            ? "前一采样"
                            : `基线 B${payload.baseline_generation}`
                        }
                        src={
                          payload.images[key]
                            ? `data:image/png;base64,${payload.images[key]}`
                            : null
                        }
                      />
                    ))}
                  </div>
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
                </Panel>
              </div>
              <div className="review-bottom">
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
                <Panel title="人工结论" action={<FileCheck2 size={17} />}>
                  {assessment && (
                    <div className="saved-assessment">
                      <Check size={16} />
                      <div>
                        <strong>已记录：{outcomes[assessment.outcome]}</strong>
                        <p>{assessment.note}</p>
                      </div>
                    </div>
                  )}
                  {profile !== "lab" && (
                    <>
                      <form
                        onSubmit={async (e) => {
                          e.preventDefault();
                          const target = `${session}:${selected}`;
                          if (
                            await act(
                              base + "/assessment",
                              { outcome, note },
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
                        <label>
                          核验结论
                          <select
                            disabled={!can("review", "assessment")}
                            aria-label="核验结论"
                            value={outcome}
                            onChange={(e) => setOutcome(e.target.value)}
                          >
                            {Object.entries(outcomes).map(([value, label]) => (
                              <option key={value} value={value}>
                                {label}
                              </option>
                            ))}
                          </select>
                        </label>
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

                        <button
                          type="button"
                          disabled={!can("review", "assessment")}
                          onClick={() => {
                            setNote("");
                            setContext("");
                            setOutcome("insufficient_evidence");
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
                      </form>
                    </>
                  )}
                  <details>
                    <summary>
                      核验历史 · {bundle?.assessments.length ?? 0} 条
                    </summary>
                    {bundle?.assessments.map((e) => (
                      <p key={e.id}>
                        {stamp(e.created)} · {outcomes[e.payload.outcome]}
                        <br />
                        {e.payload.note}
                      </p>
                    ))}
                  </details>
                </Panel>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  );
}
