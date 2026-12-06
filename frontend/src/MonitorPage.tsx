import { useEffect, useState } from "react";
import { useApi } from "./ApiScope";

import {
  Activity,
  ArrowRight,
  BookmarkPlus,
  Layers,
  Pause,
  Play,
  ScanLine,
  ShieldCheck,
} from "lucide-react";
import { Badge, ImageView, Metric, Panel, Trend } from "./components";
import {
  ForecastChart,
  ForecastConfigForm,
  renderTtdBadge,
} from "./ForecastChart";
import { InspectionEvidence } from "./InspectionResults";
import type {
  Bundle,
  ForecastingSnapshot,
  Frame,
  Incident,
  RegimeListResponse,
  State,
} from "./types";
import { driftLabels, metricDetails, metrics, scenarios, stamp } from "./types";

import { AlertEvidence } from "./AlertEvidence";
import { ImageCompare } from "./ImageCompare";
import { SectionTabs } from "./SectionTabs";
import { useSessionValue } from "./useSessionValue";

import { useAccess } from "./AccessContext";
import { LineControlPanel } from "./LineControlPanel";

export type Act = (
  path: string,
  body?: unknown,
  message?: string,
  method?: string,
) => Promise<boolean>;
export function MonitorPage({
  state: s,
  incidents,
  act,
  openReview,
}: {
  state: State;
  incidents: Incident[];
  act: Act;
  openReview: (id?: number) => void;
}) {
  const { api } = useApi();

  const { can } = useAccess();
  const [metric, setMetric] = useSessionValue("monitor:metric", "sharpness");
  const [view, setView] = useSessionValue("monitor:view", "compare");
  const [trendMode, setTrendMode] = useSessionValue("monitor:trend", "frames");
  const [windowSize, setWindowSize] = useSessionValue("monitor:window", "100");
  const [monitorTab, setMonitorTab] = useSessionValue<"live" | "control">(
    "monitor:tab",
    "live",
  );
  const contextEpoch = s.context?.context_epoch ?? 0;
  const scope = `${s.session}:${s.baseline_generation}:${contextEpoch}`;
  const [forecastState, setForecastState] = useState<{
    scope: string;
    data: ForecastingSnapshot;
  } | null>(null);
  const [forecastError, setForecastError] = useState("");
  const [forecastReload, setForecastReload] = useState(0);
  const [forecastConfigOpen, setForecastConfigOpen] = useState(false);
  const [regimeList, setRegimeList] = useState<RegimeListResponse | null>(null);
  const [candidateKey, setCandidateKey] = useState("");
  const [switchNote, setSwitchNote] = useState("");
  const [selection, setSelection] = useState<{
    scope: string;
    frame: Frame;
  } | null>(null);
  const selected = selection?.scope === scope ? selection.frame : null;
  const selectedFrame = selected?.frame ?? null;
  const [links, setLinks] = useState<{ key: string; items: Incident[] }>({
    key: "",
    items: [],
  });
  const [eventId, setEventId] = useState<number | null>(null);
  const [evidence, setEvidence] = useState<{
    key: string;
    bundle?: Bundle;
    error?: string;
  }>({ key: "" });
  const [evidenceRetry, setEvidenceRetry] = useState(0);
  const frameKey = `${s.session}:${s.baseline_generation}:${selectedFrame}`;
  const linked = links.key === frameKey ? links.items : [];
  const linkedId =
    eventId && linked.some((event) => event.id === eventId)
      ? eventId
      : (linked.find((event) => event.frame === selectedFrame) ?? linked[0])
          ?.id;
  const evidenceKey = `${frameKey}:${linkedId}`;
  const bundle = evidence.key === evidenceKey ? evidence.bundle : undefined;
  const frozen =
    bundle?.event.payload.frame === selectedFrame &&
    bundle.event.payload.baseline_generation === s.baseline_generation
      ? bundle.event.payload
      : undefined;
  const selectFrame = (frame: number | null) => {
    const found = s.history.find((item) => item.frame === frame);
    setSelection(found ? { scope, frame: found } : null);
    setEventId(null);
    setLinkError("");
  };
  const [linkError, setLinkError] = useState("");
  const [linkRetry, setLinkRetry] = useState(0);
  const [linkLoading, setLinkLoading] = useState(false);
  useEffect(() => {
    setSelection(null);
    setEventId(null);
  }, [s.session, s.baseline_generation, contextEpoch]);
  useEffect(() => {
    const controller = new AbortController();
    api<RegimeListResponse>("/regimes", "GET", undefined, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        setRegimeList(res);
        const activatable = res.items.filter(
          (i) => i.latest_version?.activatable,
        );
        if (!candidateKey && activatable.length > 0) {
          const first = activatable[0];
          setCandidateKey(
            `${first.regime_id}:${first.latest_version!.version_id}`,
          );
        }
      })
      .catch(() => {
        /* optional on edge read failures */
      });
    return () => controller.abort();
  }, [s.session, s.baseline_generation, contextEpoch]);
  useEffect(() => {
    const controller = new AbortController();
    api<ForecastingSnapshot>(
      "/forecasting",
      "GET",
      undefined,
      controller.signal,
    )
      .then((res) => {
        if (controller.signal.aborted) return;
        setForecastError("");
        if (
          res.context.session === s.session &&
          res.context.baseline_generation === s.baseline_generation &&
          res.context.context_epoch === contextEpoch
        ) {
          setForecastState({ scope, data: res });
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setForecastError((e as Error).message);
      });
    return () => controller.abort();
  }, [scope, s.frame_count, s.event_revision, forecastReload]);
  useEffect(() => {
    setLinks((previous) =>
      previous.key === frameKey ? previous : { key: frameKey, items: [] },
    );
    setLinkError("");
    if (selectedFrame === null) {
      setLinkLoading(false);
      return;
    }
    const controller = new AbortController();
    setLinkLoading(true);
    api<Incident[]>(
      `/sessions/${s.session}/incidents?frame=${selectedFrame}&baseline_generation=${s.baseline_generation}`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted)
          setLinks({ key: frameKey, items: data });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setLinkError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLinkLoading(false);
      });
    return () => controller.abort();
  }, [
    selectedFrame,
    s.session,
    s.baseline_generation,
    s.event_revision,
    linkRetry,
  ]);
  useEffect(() => {
    if (!linkedId) return;
    const controller = new AbortController();
    setEvidence({ key: evidenceKey });
    api<Bundle>(
      `/sessions/${s.session}/incidents/${linkedId}`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted)
          setEvidence({ key: evidenceKey, bundle: data });
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setEvidence({ key: evidenceKey, error: error.message });
      });
    return () => controller.abort();
  }, [evidenceKey, evidenceRetry]);
  const latest = s.latest;
  const observing = selectedFrame !== null;
  const activeMonitorTab = observing || !s.line_control ? "live" : monitorTab;
  const displayed = observing ? selected : latest;
  const report = displayed?.rule_report;
  const quality = report?.metrics.image_quality;
  const imageVersion = `${s.session}-${s.baseline_generation}-${s.frame_count}`;
  const ready = s.baseline !== null;
  const complete = !!s.replay?.completed;
  const pending = incidents.filter((x) => !x.assessment).length;
  const trendHistory = s.history.slice(-Number(windowSize));
  const stream = s.inspection_stream;
  const streamPending = stream?.status === "processing";
  const forecast =
    forecastState?.scope === scope ? forecastState.data : undefined;
  const activeForecastSeries = forecast?.series[metric];
  const activeShift = forecast?.distribution_shift.metrics[metric];
  const overrideProd = forecast?.override_stats.production;
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>监测工作台</h1>
        </div>
        <div className="actions">
          <button
            disabled={
              !can("monitoring", "sample") ||
              !ready ||
              s.running ||
              complete ||
              s.vision_runtime.pending ||
              streamPending ||
              s.vision_runtime.status === "loading"
            }
            onClick={() => act("/capture", { action: "sample" })}
          >
            <ScanLine size={16} />
            采样一帧
          </button>
          <button
            className="primary"
            disabled={
              !can("monitoring", s.running ? "pause" : "start") ||
              !ready ||
              complete ||
              (!s.running &&
                (s.vision_runtime.pending ||
                  streamPending ||
                  s.vision_runtime.status === "loading"))
            }
            onClick={() =>
              act("/capture", { action: s.running ? "pause" : "start" })
            }
          >
            {s.running ? <Pause size={16} /> : <Play size={16} />}
            {s.running ? "暂停监测" : "开始监测"}
          </button>
        </div>
      </div>
      {s.vision_runtime.status === "failed" && (
        <div className="notice danger" role="alert">
          {s.vision_runtime.error}。历史观测保留，当前视觉服务不可用。
        </div>
      )}
      {stream?.status === "configured_pending_connect" && (
        <div className="notice">
          已保存实时检测流配置（{stream.stream_id}
          ），当前处于待显式连接状态；未自动启用演示代理基线。
        </div>
      )}
      <div className="source-strip">
        <span>
          <span className={`status-dot ${s.running ? "live" : ""}`} />
          {s.vision_runtime.pending
            ? "当前帧视觉推理中"
            : streamPending
              ? "等待实时质检流结果对齐"
              : complete
                ? "回放完成"
                : s.running
                  ? "持续观测中"
                  : "采集已暂停"}
        </span>
        <span>
          {s.replay ? (
            <Badge tone="blue">数据集回放</Badge>
          ) : s.source === "synthetic" ? (
            <Badge tone="orange">合成演示</Badge>
          ) : s.source === "video" ? (
            <Badge>视频输入</Badge>
          ) : (
            <Badge>真实采集</Badge>
          )}{" "}
          {s.replay
            ? `${s.replay.name} · ${s.replay.position}/${s.replay.total}`
            : s.source === "synthetic"
              ? "合成 PCB · 本地指标计算"
              : "本地采集源"}
        </span>
        <span>
          <Layers size={14} />
          {ready
            ? `基线 B${s.baseline_generation} · ${s.baseline?.sample_count} 个样本${s.context?.active_regime ? ` · 工况 ${s.context.active_regime.recipe_code} (${s.context.active_regime.version_id.slice(0, 8)})` : ""}`
            : "尚未建立基线"}
        </span>
        {stream && stream.status !== "disabled" && (
          <span>
            <Badge
              tone={
                stream.status === "processing" ||
                stream.counters.conflict > 0 ||
                stream.counters.timeout > 0
                  ? "orange"
                  : stream.connected
                    ? "blue"
                    : ""
              }
            >
              {stream.status === "processing"
                ? `实时流等待对齐 (${stream.in_flight?.remaining_ms ?? 0}ms)`
                : stream.connected
                  ? `实时流 ${stream.stream_id} · 队列 ${stream.queue_size}/${stream.queue_capacity}`
                  : `实时流待连接 (${stream.stream_id})`}
            </Badge>
            {(stream.counters.conflict > 0 || stream.counters.timeout > 0) &&
              ` 冲突 ${stream.counters.conflict} / 超时 ${stream.counters.timeout}`}
          </span>
        )}
        <span className="source-tail">
          {latest?.sample
            ? `${latest.synthetic ? "合成样本" : "真实采集（声明）"} · ${latest.injected ? `软件扰动：${latest.sample.perturbation}` : "无软件扰动"}`
            : s.scenario !== "none"
              ? `软件扰动：${scenarios[s.scenario]}`
              : "无软件扰动"}
        </span>
      </div>
      {s.line_control &&
        s.line_control.state !== "running" &&
        activeMonitorTab !== "control" && (
          <div className="notice warn monitor-line-alert" role="status">
            <span>
              模拟产线当前状态：
              <strong>
                {s.line_control.state === "stopped"
                  ? "模拟已停线（锁定待人工复位）"
                  : s.line_control.state === "pending"
                    ? "控制命令待反馈"
                    : "执行结果待人工确认"}
              </strong>
            </span>
            <button type="button" onClick={() => setMonitorTab("control")}>
              前往模拟产线控制
            </button>
          </div>
        )}
      {!observing && s.line_control && (
        <SectionTabs
          id="monitor"
          label="监测工作台分区"
          items={[
            { id: "live", title: "实时观测与趋势" },
            { id: "control", title: "模拟产线控制" },
          ]}
          value={activeMonitorTab}
          onChange={(val) => setMonitorTab(val as "live" | "control")}
        />
      )}
      <section
        role={!observing && s.line_control ? "tabpanel" : undefined}
        id="monitor-panel-live"
        aria-labelledby={
          !observing && s.line_control ? "monitor-tab-live" : undefined
        }
        hidden={activeMonitorTab !== "live"}
      >
        <div
          className={`monitor-focus ${observing ? "is-history" : ""}`}
          aria-label="当前查看范围"
        >
          <div>
            <span
              className={`status-dot ${observing ? "" : s.running ? "live" : ""}`}
            />
            <strong>
              {observing ? `历史测量 · 帧 ${selectedFrame}` : "当前采样"}
            </strong>
            <span>{displayed ? stamp(displayed.created) : "等待采样"}</span>
          </div>
          {observing ? (
            <button onClick={() => selectFrame(null)}>返回当前采样</button>
          ) : null}
        </div>
        {regimeList &&
          regimeList.items.some((i) => i.latest_version) &&
          !s.replay && (
            <div className="regime-strip">
              <span>
                当前工况：
                <strong>
                  {s.context?.active_regime
                    ? `${s.context.active_regime.recipe_code} · ${s.context.active_regime.name}（${s.context.active_regime.version_id.slice(0, 8)}）`
                    : "未激活固定工况"}
                </strong>
              </span>
              <div className="regime-strip-controls">
                <select
                  aria-label="候选工况版本"
                  disabled={!can("regimes", "activate_regime") || s.running}
                  value={candidateKey}
                  onChange={(e) => setCandidateKey(e.target.value)}
                >
                  {regimeList.items
                    .filter((item) => item.latest_version)
                    .map((item) => {
                      const ver = item.latest_version!;
                      return (
                        <option
                          key={ver.version_id}
                          value={`${item.regime_id}:${ver.version_id}`}
                          disabled={!ver.activatable}
                        >
                          {ver.recipe_code} · {ver.name}（
                          {ver.version_id.slice(0, 8)}
                          {ver.activatable ? "" : " · 不可用"}）
                        </option>
                      );
                    })}
                </select>
                <input
                  aria-label="工况切换说明"
                  disabled={!can("regimes", "activate_regime") || s.running}
                  maxLength={200}
                  value={switchNote}
                  onChange={(e) => setSwitchNote(e.target.value)}
                  placeholder="换线说明（必填）"
                />
                <button
                  type="button"
                  disabled={
                    !can("regimes", "activate_regime") ||
                    s.running ||
                    !candidateKey ||
                    !switchNote.trim() ||
                    !s.context
                  }
                  onClick={async () => {
                    if (!candidateKey || !s.context) return;
                    const [regId, verId] = candidateKey.split(":");
                    if (
                      await act(
                        `/regimes/${regId}/activate`,
                        {
                          version_id: verId,
                          expected_context: {
                            session: s.context.session,
                            baseline_generation: s.context.baseline_generation,
                            context_epoch: s.context.context_epoch,
                          },
                          note: switchNote.trim(),
                        },
                        "已切换生产工况，监测保持暂停。",
                      )
                    ) {
                      setSwitchNote("");
                    }
                  }}
                >
                  切换工况
                </button>
              </div>
            </div>
          )}
        <div className="metrics-grid">
          {Object.entries(metrics).map(([key, label]) => (
            <Metric
              key={key}
              title={label}
              unit={metricDetails[key]?.unit}
              description={metricDetails[key]?.description}
              value={quality ? quality[key].toFixed(1) : "—"}
              change={
                quality && s.baseline
                  ? (quality[key] - s.baseline.image_quality[key]) /
                    Math.max(s.baseline.image_quality[key], 1)
                  : undefined
              }
              active={metric === key}
              onClick={() => setMetric(key)}
            />
          ))}
        </div>
        <div className="monitor-grid">
          <div className="monitor-main">
            <Panel
              title={observing ? `留存图像 · 帧 ${selectedFrame}` : "视觉观测"}
              action={
                !observing && (
                  <div className="segmented">
                    <button
                      className={view === "compare" ? "active" : ""}
                      aria-pressed={view === "compare"}
                      onClick={() => setView("compare")}
                    >
                      基线对照
                    </button>
                    <button
                      className={view === "current" ? "active" : ""}
                      aria-pressed={view === "current"}
                      onClick={() => setView("current")}
                    >
                      当前画面
                    </button>
                  </div>
                )
              }
            >
              {observing ? (
                <>
                  <div className="frame-inspector">
                    <div className="actions">
                      {linked.map((event) => (
                        <button
                          key={event.id}
                          aria-pressed={linkedId === event.id}
                          onClick={() => setEventId(event.id)}
                        >
                          事件 #{event.id}
                          {event.frame === selectedFrame
                            ? " · 本帧留存"
                            : ` · 初始帧 ${event.frame}`}
                        </button>
                      ))}
                      {linkLoading && (
                        <span role="status">正在查询关联事件…</span>
                      )}
                      {linkError && (
                        <span role="alert" className="text-error">
                          关联查询失败：{linkError}
                          <button
                            onClick={() => setLinkRetry((value) => value + 1)}
                          >
                            重试关联查询
                          </button>
                        </span>
                      )}
                      {!linked.length && !linkLoading && !linkError && (
                        <span className="muted">
                          此帧未留存图像。历史测量仍可查看。
                        </span>
                      )}
                      {linkedId && (
                        <button
                          className="primary"
                          onClick={() => openReview(linkedId)}
                        >
                          进入事件复核 <ArrowRight size={14} />
                        </button>
                      )}
                    </div>
                    {linkedId &&
                      !bundle &&
                      !(evidence.key === evidenceKey && evidence.error) && (
                        <p role="status">正在读取留存图像…</p>
                      )}
                    {evidence.key === evidenceKey && evidence.error && (
                      <div role="alert" className="notice danger">
                        读取事件证据失败：{evidence.error}
                        <button
                          onClick={() => setEvidenceRetry((value) => value + 1)}
                        >
                          重试事件证据
                        </button>
                      </div>
                    )}
                    {bundle && !frozen && (
                      <p className="notice">
                        此帧关联到事件 #{linkedId} 的后续测量；事件图像冻结于帧{" "}
                        {bundle.event.payload.frame}
                        ，不能代表当前选中帧。可进入复核查看初始证据。
                      </p>
                    )}
                  </div>
                  {frozen && (
                    <ImageCompare
                      identity={evidenceKey}
                      images={[
                        {
                          label: "选中帧留存",
                          meta: `事件 #${linkedId} · 帧 ${selectedFrame}`,
                          src: frozen.images.current
                            ? `data:image/png;base64,${frozen.images.current}`
                            : null,
                        },
                        {
                          label: "留存基线",
                          meta: `B${frozen.baseline_generation}`,
                          src: frozen.images.baseline
                            ? `data:image/png;base64,${frozen.images.baseline}`
                            : null,
                        },
                      ]}
                    />
                  )}
                </>
              ) : view === "compare" ? (
                <ImageCompare
                  identity={`${s.session}:${s.baseline_generation}`}
                  images={[
                    {
                      label: "当前画面",
                      src: ready
                        ? `/api/images/current?v=${imageVersion}`
                        : null,
                    },
                    {
                      label: "基线参考",
                      meta: `B${s.baseline_generation}`,
                      src: ready
                        ? `/api/images/baseline?v=${s.session}-${s.baseline_generation}`
                        : null,
                    },
                  ]}
                />
              ) : (
                <div className="image-grid single">
                  <ImageView
                    label="当前画面"
                    meta={
                      latest
                        ? latest.sample
                          ? `${latest.sample.id} · ${latest.sample.batch}`
                          : `FRAME ${String(latest.frame).padStart(4, "0")}`
                        : "等待采样"
                    }
                    src={ready ? `/api/images/current?v=${imageVersion}` : null}
                  />
                </div>
              )}
              <div className="image-footer">
                <span>
                  <ScanLine size={13} />
                  原始色彩 <i />
                  {observing
                    ? `留存事件 #${linkedId ?? "—"}`
                    : latest
                      ? stamp(latest.created)
                      : "—"}
                </span>
                <button
                  className="text-button"
                  disabled={
                    !can("monitoring", "bookmark") || !latest || observing
                  }
                  onClick={() =>
                    act(
                      "/capture",
                      { action: "bookmark" },
                      "已保存当前帧，可进入事件复核。",
                    )
                  }
                >
                  <BookmarkPlus size={14} />
                  标记待复核
                </button>
              </div>
            </Panel>
            <Panel
              title={
                trendMode === "forecast"
                  ? `${metrics[metric]}时序预测`
                  : `${metrics[metric]}趋势`
              }
              action={
                <div className="trend-panel-actions">
                  <div className="segmented">
                    <button
                      className={trendMode === "frames" ? "active" : ""}
                      aria-pressed={trendMode === "frames"}
                      onClick={() => setTrendMode("frames")}
                    >
                      帧序列
                    </button>
                    <button
                      className={trendMode === "forecast" ? "active" : ""}
                      aria-pressed={trendMode === "forecast"}
                      onClick={() => setTrendMode("forecast")}
                    >
                      时序预测
                    </button>
                  </div>
                  {trendMode === "frames" && (
                    <label className="compact-control">
                      显示窗口
                      <select
                        aria-label="趋势显示窗口"
                        value={windowSize}
                        onChange={(e) => {
                          setWindowSize(e.target.value);
                          selectFrame(null);
                        }}
                      >
                        <option value="30">最近 30 帧</option>
                        <option value="100">最近 100 帧</option>
                        <option value="300">最近 300 帧</option>
                      </select>
                    </label>
                  )}
                </div>
              }
            >
              {trendMode === "forecast" ? (
                <>
                  {forecastError && (
                    <div className="notice danger" role="alert">
                      读取预测状态失败：{forecastError}
                    </div>
                  )}
                  <ForecastChart
                    seriesData={activeForecastSeries}
                    bucketSeconds={forecast?.config.bucket_seconds ?? 10}
                    observingHistoryFrame={selectedFrame}
                  />
                  {!observing && (
                    <ForecastConfigForm
                      snapshot={forecast}
                      canConfigure={can("forecasting", "configure_forecasting")}
                      running={s.running}
                      busy={
                        s.vision_runtime.pending ||
                        streamPending ||
                        s.vision_runtime.status === "loading"
                      }
                      open={forecastConfigOpen}
                      onOpenChange={setForecastConfigOpen}
                      onSave={async (body, message) => {
                        const ok = await act(
                          "/forecasting/configure",
                          body,
                          message,
                        );
                        if (ok) setForecastReload((v) => v + 1);
                        return ok;
                      }}
                    />
                  )}
                </>
              ) : (
                <Trend
                  history={trendHistory}
                  baseline={s.baseline}
                  metric={metric}
                  selectFrame={selectFrame}
                  selectedFrame={selectedFrame}
                />
              )}
              {!observing && forecast && (
                <div
                  className="forecast-health-strip"
                  aria-label="预测与偏移健康摘要"
                >
                  <span>
                    {renderTtdBadge(
                      activeForecastSeries?.envelope.time_to_threshold,
                    )}
                  </span>
                  <span>
                    {activeShift?.status === "ok" ||
                    activeShift?.status === "degraded_baseline"
                      ? `PSI ${activeShift.psi !== null ? activeShift.psi.toFixed(3) : "—"} · MMD² ${activeShift.mmd2 !== null ? activeShift.mmd2.toFixed(4) : "—"}（样本 ${activeShift.valid_current_count}/${activeShift.valid_reference_count}）`
                      : `偏移待满窗（参考 ${activeShift?.valid_reference_count ?? 0}/30 · 当前 ${activeShift?.valid_current_count ?? 0}/30）`}
                  </span>
                  <span>
                    {overrideProd
                      ? `人工推翻率 ${overrideProd.override_rate !== null ? `${(overrideProd.override_rate * 100).toFixed(1)}%` : "—"} · 覆盖 ${overrideProd.pair_coverage !== null ? `${(overrideProd.pair_coverage * 100).toFixed(1)}%` : "—"}（${overrideProd.paired_count}/${overrideProd.scope_count}）`
                      : "人工推翻率 —"}
                  </span>
                  {can("forecasting", "configure_forecasting") && (
                    <button
                      type="button"
                      className="text-button forecast-config-trigger"
                      onClick={() => {
                        if (trendMode !== "forecast") {
                          setTrendMode("forecast");
                          setForecastConfigOpen(true);
                        } else {
                          setForecastConfigOpen((prev) => !prev);
                        }
                      }}
                    >
                      {trendMode === "forecast" && forecastConfigOpen
                        ? "收起配置"
                        : "配置预测"}
                    </button>
                  )}
                </div>
              )}
            </Panel>
          </div>
          <aside className="evidence-rail">
            <Panel
              title={observing ? "选中帧观测" : "观测结论"}
              action={<Activity size={17} />}
            >
              <div
                className={`observation-status ${report?.drift_detected || displayed?.detection_availability?.unavailable ? "warning" : ""}`}
              >
                <span className="status-dot" />
                {report ? driftLabels[report.drift_type] : "等待测量"}
              </div>

              <div className="rule-evidence">
                {report?.evidence.map((text, i) => (
                  <div key={i}>
                    <span>{String(i + 1).padStart(2, "0")}</span>
                    {text}
                  </div>
                ))}
              </div>
              {displayed?.warmup && (
                <div className="notice">
                  {displayed.detection_availability?.unavailable
                    ? "检测结果不完整 · 一致性证据不足"
                    : `窗口预热 ${displayed.window_count}/10 帧 · 一致性证据不足`}
                </div>
              )}
              <dl className="fact-list">
                <div>
                  <dt>视觉处理</dt>
                  <dd>
                    {displayed?.vision_ms.toFixed(1) ?? "—"} <small>ms</small>
                  </dd>
                </div>
                <div>
                  <dt>{observing ? "选中帧" : "已采样帧"}</dt>
                  <dd data-testid="frame-count">
                    {observing ? selectedFrame : s.frame_count}
                  </dd>
                </div>
                <div>
                  <dt>配准响应</dt>
                  <dd>
                    {report?.metrics.image_drift.registration?.response?.toFixed(
                      3,
                    ) ?? "—"}
                  </dd>
                </div>
              </dl>
            </Panel>
            <Panel title={observing ? "选中帧质检" : "质检结果"}>
              <InspectionEvidence
                source={displayed?.inspection_source ?? s.inspection_source}
                detection={displayed?.detection}
                availability={displayed?.detection_availability}
              />
            </Panel>
            {!observing && <AlertEvidence alert={s.alert} ready={ready} />}
            <Panel
              title="最近事件"
              action={<Badge tone={pending ? "orange" : ""}>{pending}</Badge>}
            >
              <div className="mini-events">
                {incidents.slice(0, 3).map((event) => (
                  <button key={event.id} onClick={() => openReview(event.id)}>
                    <span
                      className={`event-dot ${event.assessment ? "done" : ""}`}
                    />
                    <span>
                      <strong>{driftLabels[event.drift_type]}</strong>
                      <small>
                        {stamp(event.created)} · 帧 {event.frame} ·{" "}
                        {event.assessment ? "已有人工记录" : "待复核"}
                      </small>
                    </span>
                    <ArrowRight size={15} />
                  </button>
                ))}
                {!incidents.length && (
                  <div className="empty-inline">
                    <ShieldCheck size={28} />
                    <span>暂无事件</span>
                  </div>
                )}
              </div>
              <button
                className="text-button full-width"
                onClick={() => openReview()}
              >
                打开事件复核 <ArrowRight size={14} />
              </button>
            </Panel>
          </aside>
        </div>
      </section>
      {!observing && s.line_control && (
        <section
          role="tabpanel"
          id="monitor-panel-control"
          aria-labelledby="monitor-tab-control"
          hidden={activeMonitorTab !== "control"}
          className="monitor-control-view"
        >
          <LineControlPanel state={s} act={act} />
        </section>
      )}
    </>
  );
}
