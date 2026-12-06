import {
  Check,
  Crosshair,
  Layers,
  RefreshCw,
  Save,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useAccess } from "./AccessContext";
import { useApi } from "./ApiScope";
import { Badge, Distribution, Panel, Trend } from "./components";
import { SectionTabs } from "./SectionTabs";
import { useSessionValue } from "./useSessionValue";

import type { Act } from "./MonitorPage";
import type {
  Baseline,
  EvidenceEvent,
  ForecastingSnapshot,
  RegimeDetailResponse,
  RegimeListResponse,
  RegimeSuggestionsResponse,
  RegimeVersion,
  ShiftMetricSnapshot,
  State,
} from "./types";
import {
  alertStateLabels,
  metricDetails,
  metrics,
  qualityReasons,
  sourceLabels,
} from "./types";

export function BaselinePage({ state: s, act }: { state: State; act: Act }) {
  const { api } = useApi();

  const { can, profile } = useAccess();
  const [metric, setMetric] = useState("sharpness"),
    [note, setNote] = useState("");
  const [count, setCount] = useState(20),
    [confirm, setConfirm] = useState(false);
  const [versions, setVersions] = useState<EvidenceEvent<Baseline>[]>([]);
  const [error, setError] = useState("");
  const [regimeData, setRegimeData] = useState<RegimeListResponse | null>(null);
  const [regimeDetail, setRegimeDetail] = useState<RegimeDetailResponse | null>(
    null,
  );
  const [suggestions, setSuggestions] =
    useState<RegimeSuggestionsResponse | null>(null);
  const [selectedRegimeId, setSelectedRegimeId] = useState("");
  const [selectedVersionId, setSelectedVersionId] = useState("");
  const [activateNote, setActivateNote] = useState("");
  const [saveTargetId, setSaveTargetId] = useState("new");
  const [recipeCode, setRecipeCode] = useState("");
  const [regimeName, setRegimeName] = useState("");
  const [regimeDesc, setRegimeDesc] = useState("");
  const [regimeReload, setRegimeReload] = useState(0);
  const [baselineTab, setBaselineTab] = useSessionValue<
    "drift" | "regimes" | "calibrate"
  >("baseline:tab", "drift");
  const activeBaselineTab = profile === "lab" ? "drift" : baselineTab;
  const contextEpoch = s.context?.context_epoch ?? 0;
  const forecastScope = `${profile}:${s.session}:${s.baseline_generation}:${contextEpoch}`;
  const [forecastState, setForecastState] = useState<{
    scope: string;
    data: ForecastingSnapshot;
  } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<EvidenceEvent<Baseline>[]>(
      "/baselines",
      "GET",
      undefined,
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted) {
          setVersions(data);
          setError("");
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [s.session, s.baseline_generation]);
  useEffect(() => {
    if (profile === "lab") return;
    const controller = new AbortController();
    Promise.all([
      api<RegimeListResponse>("/regimes", "GET", undefined, controller.signal),
      api<RegimeSuggestionsResponse>(
        "/regime-suggestions",
        "GET",
        undefined,
        controller.signal,
      ),
      api<ForecastingSnapshot>(
        "/forecasting",
        "GET",
        undefined,
        controller.signal,
      ),
    ])
      .then(([listRes, sugRes, fcRes]) => {
        if (controller.signal.aborted) return;
        setRegimeData(listRes);
        setSuggestions(sugRes);
        if (
          fcRes.context.session === s.session &&
          fcRes.context.baseline_generation === s.baseline_generation &&
          fcRes.context.context_epoch === contextEpoch
        ) {
          setForecastState({ scope: forecastScope, data: fcRes });
        }
        if (!selectedRegimeId && listRes.items.length > 0) {
          const initialReg =
            listRes.active_regime?.regime_id ?? listRes.items[0].regime_id;
          setSelectedRegimeId(initialReg);
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError((e as Error).message);
      });
    return () => controller.abort();
  }, [
    profile,
    s.session,
    s.baseline_generation,
    contextEpoch,
    s.frame_count,
    regimeReload,
  ]);
  useEffect(() => {
    if (profile === "lab" || !selectedRegimeId) {
      setRegimeDetail(null);
      return;
    }
    const controller = new AbortController();
    api<RegimeDetailResponse>(
      `/regimes/${selectedRegimeId}`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((detail) => {
        if (controller.signal.aborted) return;
        setRegimeDetail(detail);
        if (
          !detail.versions.some((v) => v.version_id === selectedVersionId) &&
          detail.versions.length > 0
        ) {
          setSelectedVersionId(detail.versions[0].version_id);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setRegimeDetail(null);
      });
    return () => controller.abort();
  }, [profile, selectedRegimeId, regimeReload]);
  const selectedVersionObj: RegimeVersion | undefined =
    regimeDetail?.versions.find((v) => v.version_id === selectedVersionId) ??
    regimeData?.items.find((item) => item.regime_id === selectedRegimeId)
      ?.latest_version ??
    undefined;
  const activeRegime =
    s.context?.active_regime ?? regimeData?.active_regime ?? null;
  const forecastSnap =
    forecastState?.scope === forecastScope &&
    forecastState.data.context.session === s.session &&
    forecastState.data.context.baseline_generation === s.baseline_generation &&
    forecastState.data.context.context_epoch === contextEpoch
      ? forecastState.data
      : null;
  const b = s.baseline,
    q = s.latest?.rule_report.metrics.image_quality;
  const history = s.history.slice(-30),
    registration = s.latest?.rule_report.metrics.image_drift.registration;
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>{profile === "lab" ? "实验基线" : "基线与漂移"}</h1>
        </div>
        <Badge tone={b ? "blue" : "orange"}>
          <Layers size={13} />
          {b ? `当前基线 B${b.generation}` : "未建立基线"}
        </Badge>
      </div>
      {error && <div className="notice danger">{error}</div>}
      {s.baseline_attempt?.status === "rejected" && (
        <div
          className="notice danger baseline-rejection"
          role="alert"
          data-testid="baseline-rejected"
        >
          <strong>基线未替换</strong> · {s.baseline_attempt.error}
          <p>
            已通过质量门 {s.baseline_attempt.valid_samples}/
            {s.baseline_attempt.requested_samples} 帧。
            {s.baseline_attempt.retained_generation !== null
              ? `当前继续保留 B${s.baseline_attempt.retained_generation}，监测已暂停，可检查取景后重试。`
              : "当前仍无基线，请检查取景后重试。"}
          </p>
          {s.baseline_attempt.rejected_samples.length > 0 && (
            <details>
              <summary>查看拒绝样本</summary>
              {s.baseline_attempt.rejected_samples.map((sample) => (
                <p key={sample.index}>
                  第 {sample.index} 帧：
                  {sample.reasons
                    .map((reason) => qualityReasons[reason] ?? reason)
                    .join(" / ")}
                </p>
              ))}
            </details>
          )}
        </div>
      )}
      {!b && (
        <div className="notice baseline-empty-banner">
          <span>未建立基线。请先确认取景与工况，再采集正常参考样本。</span>
          {profile !== "lab" && activeBaselineTab !== "calibrate" && (
            <button type="button" onClick={() => setBaselineTab("calibrate")}>
              前往建立参考基线
            </button>
          )}
        </div>
      )}
      <div className="baseline-summary-bar">
        <div className="summary-row">
          <div>
            <small>参考样本</small>
            <strong>
              {b?.sample_count ?? "—"} <span>帧</span>
            </strong>
          </div>
          <div>
            <small>当前窗口</small>
            <strong>
              {s.latest?.window_count ?? 0} <span>帧</span>
            </strong>
          </div>
          <div>
            <small>采集来源</small>
            <strong className="source-value">
              {sourceLabels[s.source]}{" "}
              {s.source === "synthetic" && (
                <Badge tone="orange">合成演示</Badge>
              )}
            </strong>
          </div>
        </div>
        <div className="baseline-status-card">
          <div className="baseline-alert-status" data-testid="alert-state">
            <span>当前告警周期</span>
            <Badge
              tone={
                !b || s.alert.active || s.alert.state === "unavailable"
                  ? "orange"
                  : "blue"
              }
            >
              {b ? alertStateLabels[s.alert.state] : "等待基线"}
            </Badge>
            {profile !== "lab" && <a href="#monitor">前往监测工作台查看告警</a>}
          </div>
          {profile !== "lab" && (
            <div className="baseline-vision-link">
              <a className="button" href="#settings/vision">
                配置视觉检测
              </a>
            </div>
          )}
        </div>
      </div>
      {profile !== "lab" && (
        <SectionTabs
          id="baseline"
          label="基线与漂移分区"
          items={[
            { id: "drift", title: "漂移与分布监控" },
            { id: "regimes", title: "生产工况与料号" },
            { id: "calibrate", title: "基线标定与版本" },
          ]}
          value={activeBaselineTab}
          onChange={(val) =>
            setBaselineTab(val as "drift" | "regimes" | "calibrate")
          }
        />
      )}
      <section
        role={profile !== "lab" ? "tabpanel" : undefined}
        id="baseline-panel-drift"
        aria-labelledby={profile !== "lab" ? "baseline-tab-drift" : undefined}
        hidden={activeBaselineTab !== "drift"}
      >
        <div className="baseline-layout baseline-drift-view">
          <div className="baseline-drift-main">
            <div className="baseline-top-pair">
              <Panel
                title="基线与最新测量"
                action={
                  <small className="muted">
                    {b
                      ? new Date(b.created * 1000).toLocaleString("zh-CN")
                      : "等待基线"}
                  </small>
                }
              >
                <div
                  className="table-scroll"
                  role="region"
                  aria-label="基线与最新测量对照表"
                  tabIndex={0}
                >
                  <table className="comparison-table">
                    <thead>
                      <tr>
                        <th>观测指标</th>
                        <th>参考基线</th>
                        <th>最新测量</th>
                        <th>相对变化</th>
                        <th>状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(metrics).map(([key, label]) => {
                        const delta =
                          b && q
                            ? (q[key] - b.image_quality[key]) /
                              Math.max(b.image_quality[key], 1)
                            : undefined;
                        return (
                          <tr
                            key={key}
                            onClick={() => setMetric(key)}
                            className={metric === key ? "selected-row" : ""}
                          >
                            <td>
                              <button
                                className="table-metric"
                                onClick={() => setMetric(key)}
                                aria-pressed={metric === key}
                                title={metricDetails[key]?.description}
                              >
                                {label}
                              </button>
                            </td>
                            <td>{b?.image_quality[key].toFixed(2) ?? "—"}</td>
                            <td>{q?.[key].toFixed(2) ?? "—"}</td>
                            <td
                              className={
                                delta !== undefined && Math.abs(delta) > 0.2
                                  ? "text-warning"
                                  : ""
                              }
                            >
                              {delta === undefined
                                ? "—"
                                : `${delta >= 0 ? "+" : ""}${(delta * 100).toFixed(1)}%`}
                            </td>
                            <td>
                              <span className="muted">
                                {delta === undefined ? "尚无测量" : "数值对照"}
                              </span>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <p className="muted small">
                  相对变化分母采用 max(基线均值,
                  1)。数值对照不等于统计显著性检验。
                </p>
              </Panel>
              <div className="baseline-side-stack">
                <Panel title="位置与配准" action={<Crosshair size={18} />}>
                  {registration && registration.response > 0.25 ? (
                    <div className="registration">
                      <div>
                        <small>水平位移</small>
                        <strong>
                          {registration.shift_x.toFixed(2)} <span>px</span>
                        </strong>
                      </div>
                      <div>
                        <small>垂直位移</small>
                        <strong>
                          {registration.shift_y.toFixed(2)} <span>px</span>
                        </strong>
                      </div>
                      <div>
                        <small>配准响应</small>
                        <strong>{registration.response.toFixed(3)}</strong>
                      </div>
                    </div>
                  ) : (
                    <div className="notice">
                      {registration
                        ? "配准响应不高于 0.25，位移依据不可靠。"
                        : "尚无配准结果，采样后查看。"}
                    </div>
                  )}
                  <p className="muted small">
                    位置变化规则要求位移大于 8 px，且配准响应大于 0.25。
                  </p>
                </Panel>
                <Panel
                  title="基线质量门"
                  action={
                    <Badge tone={b?.quality_gate ? "blue" : "orange"}>
                      {b?.quality_gate
                        ? "全部样本通过"
                        : b
                          ? "历史基线无逐帧质量记录"
                          : "等待基线"}
                    </Badge>
                  }
                >
                  <dl className="fact-list">
                    <div>
                      <dt>有效参考样本</dt>
                      <dd>
                        {b?.quality_gate
                          ? `${b.quality_gate.valid_samples}/${b.sample_count}`
                          : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>亮度门限</dt>
                      <dd>10 &lt; 均值 &lt; 245</dd>
                    </div>
                    <div>
                      <dt>对比度门限</dt>
                      <dd>≥ 1</dd>
                    </div>
                  </dl>
                  <p className="muted small">
                    逐帧检查，任一帧拒绝则不发布新基线。
                  </p>
                </Panel>
              </div>
            </div>
            <div className="two-charts">
              <Panel title={`${metrics[metric]}趋势`}>
                <Trend history={history} baseline={b} metric={metric} />
              </Panel>
              <Panel title="样本分布">
                {b && q && b.quality_samples?.length ? (
                  <Distribution
                    reference={b.quality_samples}
                    current={history.map(
                      (f) => f.rule_report.metrics.image_quality,
                    )}
                    metric={metric}
                  />
                ) : (
                  <div className="empty-inline">采样后显示分布对照</div>
                )}
              </Panel>
            </div>
            {s.latest?.warmup && (
              <div className="notice">
                当前窗口 {s.latest.window_count} 帧。一致性统计至少需要 10
                帧且窗口内检测结果全部可用，当前证据不足。
              </div>
            )}
            {profile !== "lab" && forecastSnap && (
              <Panel
                title="分布偏移健康统计（PSI / Wasserstein / RBF-MMD²）"
                action={
                  <Badge
                    tone={
                      forecastSnap.distribution_shift.status === "ok"
                        ? "blue"
                        : ""
                    }
                  >
                    {forecastSnap.distribution_shift.status === "ok"
                      ? "偏移已计算"
                      : "等待样本满 30 帧"}
                  </Badge>
                }
              >
                <div
                  className="table-scroll"
                  role="region"
                  aria-label="分布偏移统计表"
                  tabIndex={0}
                >
                  <table className="comparison-table">
                    <thead>
                      <tr>
                        <th>指标</th>
                        <th>有效参考 / 当前样本</th>
                        <th>PSI</th>
                        <th>Wasserstein</th>
                        <th>RBF-MMD²</th>
                        <th>状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(
                        [
                          "sharpness",
                          "brightness",
                          "contrast",
                          "noise_level",
                          s.inspection_source.producer?.score_semantics ===
                          "anomaly_score"
                            ? "anomaly_score"
                            : "confidence",
                        ] as const
                      ).map((mKey) => {
                        const sm: ShiftMetricSnapshot | undefined =
                          forecastSnap.distribution_shift.metrics[mKey];
                        const mLabel =
                          metrics[mKey] ??
                          (mKey === "anomaly_score"
                            ? "异常分数"
                            : "上游置信度");
                        if (!sm) return null;
                        const stText =
                          sm.status === "ok"
                            ? "有效"
                            : sm.status === "degraded_baseline"
                              ? "基线常量退化"
                              : sm.status === "insufficient_reference_samples"
                                ? `参考不足 (<${sm.min_required_samples})`
                                : sm.status === "insufficient_current_samples"
                                  ? `当前不足 (<${sm.min_required_samples})`
                                  : "不可用";
                        return (
                          <tr key={mKey}>
                            <td>{mLabel}</td>
                            <td>
                              {sm.valid_reference_count}/
                              {sm.total_reference_count} ·{" "}
                              {sm.valid_current_count}/
                              {sm.current_window_capacity}
                            </td>
                            <td>{sm.psi !== null ? sm.psi.toFixed(4) : "—"}</td>
                            <td>
                              {sm.wasserstein !== null
                                ? sm.wasserstein.toFixed(3)
                                : "—"}
                            </td>
                            <td>
                              {sm.mmd2 !== null ? sm.mmd2.toFixed(5) : "—"}
                            </td>
                            <td>
                              <span className="muted">{stText}</span>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <p className="muted small">
                  固定基线分位边界与中位成对核带宽；每项统计要求参考与当前窗口各至少
                  30 个有效样本。
                </p>
              </Panel>
            )}
            {profile === "lab" && (
              <Panel title="基线版本">
                <div className="version-list">
                  {[...versions].reverse().map((e) => (
                    <div key={e.id}>
                      <span className="version-node" />
                      <strong>B{e.payload.generation}</strong>
                      <div>
                        <p>{e.payload.operator_note || "未填写现场说明"}</p>
                        <small>
                          {e.payload.sample_count} 帧 ·{" "}
                          {new Date(e.created * 1000).toLocaleString("zh-CN")}
                        </small>
                      </div>
                    </div>
                  ))}
                </div>
              </Panel>
            )}
          </div>
        </div>
      </section>
      {profile !== "lab" && (
        <section
          role="tabpanel"
          id="baseline-panel-regimes"
          aria-labelledby="baseline-tab-regimes"
          hidden={activeBaselineTab !== "regimes"}
        >
          <div className="baseline-two-col">
            <Panel
              title="生产工况与料号"
              action={
                <Badge tone={activeRegime ? "green" : "blue"}>
                  {activeRegime
                    ? `${activeRegime.recipe_code} · ${activeRegime.version_id.slice(0, 8)}`
                    : "临时标定"}
                </Badge>
              }
            >
              <dl className="fact-list">
                <div>
                  <dt>实际激活工况</dt>
                  <dd>
                    {activeRegime
                      ? `${activeRegime.name}（${activeRegime.recipe_code}）`
                      : "未激活固定工况"}
                  </dd>
                </div>
                {regimeData?.recent_selection &&
                  regimeData.recent_selection.version_id !==
                    activeRegime?.version_id && (
                    <div>
                      <dt>最近选择记录</dt>
                      <dd>
                        {regimeData.recent_selection.recipe_code ??
                          regimeData.recent_selection.regime_id.slice(0, 8)}
                        <small> · 未激活</small>
                      </dd>
                    </div>
                  )}
                <div>
                  <dt>已登记工况数</dt>
                  <dd>{regimeData?.total ?? 0}</dd>
                </div>
              </dl>
              {b && !s.context?.can_save_current_baseline && (
                <div className="notice">
                  当前基线缺少完整标定参考图像集（历史基线或回放基线仅含统计摘要），不可直接保存为可切换工况。
                </div>
              )}
              {suggestions && (
                <div className="regime-suggestions">
                  {suggestions.status === "ok" ? (
                    suggestions.suggestions.map((sug) => (
                      <div key={sug.version_id} className="suggestion-row">
                        <span>
                          <strong>{sug.recipe_code}</strong> · {sug.name} · 距离{" "}
                          {sug.distance.toFixed(3)}
                        </span>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setSelectedRegimeId(sug.regime_id);
                            setSelectedVersionId(sug.version_id);
                          }}
                        >
                          选入候选
                        </button>
                      </div>
                    ))
                  ) : (
                    <p className="muted small">{suggestions.reason}</p>
                  )}
                </div>
              )}
              {regimeData && regimeData.items.length > 0 && (
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (!selectedRegimeId || !selectedVersionId || !s.context)
                      return;
                    if (
                      await act(
                        `/regimes/${selectedRegimeId}/activate`,
                        {
                          version_id: selectedVersionId,
                          expected_context: {
                            session: s.context.session,
                            baseline_generation: s.context.baseline_generation,
                            context_epoch: s.context.context_epoch,
                          },
                          note: activateNote,
                        },
                        "工况已切换，监测保持暂停且自动停线已复位为关闭。",
                      )
                    ) {
                      setActivateNote("");
                      setRegimeReload((v) => v + 1);
                    }
                  }}
                >
                  <label>
                    选择工况
                    <select
                      aria-label="选择工况"
                      value={selectedRegimeId}
                      onChange={(e) => setSelectedRegimeId(e.target.value)}
                    >
                      {regimeData.items.map((item) => (
                        <option key={item.regime_id} value={item.regime_id}>
                          {item.latest_version
                            ? `${item.latest_version.recipe_code} · ${item.latest_version.name}（${item.version_count} 版）`
                            : item.regime_id}
                        </option>
                      ))}
                    </select>
                  </label>
                  {regimeDetail && regimeDetail.versions.length > 0 && (
                    <label>
                      工况版本
                      <select
                        aria-label="工况版本"
                        value={selectedVersionId}
                        onChange={(e) => setSelectedVersionId(e.target.value)}
                      >
                        {regimeDetail.versions.map((ver) => (
                          <option key={ver.version_id} value={ver.version_id}>
                            {ver.version_id.slice(0, 10)} ·{" "}
                            {ver.reference_count} 帧 ·{" "}
                            {ver.asset_status === "ready"
                              ? "参考包就绪"
                              : ver.asset_status === "assets_missing"
                                ? "缺参考包"
                                : "参考包损坏"}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {selectedVersionObj && (
                    <p className="muted small">
                      绑定源：
                      {selectedVersionObj.inspection_source.kind ===
                      "local_visual"
                        ? `本地视觉（${selectedVersionObj.visual_binding?.method ?? ""} · ${selectedVersionObj.visual_binding_status.status === "ready" ? "资产可用" : "资产不可用"}）`
                        : selectedVersionObj.inspection_source.kind ===
                            "external_live_stream"
                          ? "外部实时检测流"
                          : "参考残差代理"}
                      {selectedVersionObj.asset_detail
                        ? ` · ${selectedVersionObj.asset_detail}`
                        : ""}
                    </p>
                  )}
                  <label>
                    切换说明
                    <input
                      aria-label="切换说明"
                      disabled={!can("regimes", "activate_regime")}
                      required
                      maxLength={2000}
                      value={activateNote}
                      onChange={(e) => setActivateNote(e.target.value)}
                      placeholder="记录换线料号、光源或工装核对情况…"
                    />
                  </label>
                  <button
                    type="submit"
                    className="primary full-width"
                    disabled={
                      !can("regimes", "activate_regime") ||
                      s.running ||
                      !!s.replay ||
                      !selectedVersionObj?.activatable ||
                      !activateNote.trim()
                    }
                  >
                    <Check size={15} />
                    {s.running ? "暂停监测后可激活工况" : "激活所选工况"}
                  </button>
                </form>
              )}
            </Panel>
            <Panel
              title="保存当前标定参考为工况版本"
              action={<Save size={18} />}
            >
              {can("regimes", "create_regime") ? (
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (!s.context) return;
                    const expected_context = {
                      session: s.context.session,
                      baseline_generation: s.context.baseline_generation,
                      context_epoch: s.context.context_epoch,
                    };
                    const metadata = {
                      recipe_code: recipeCode.trim(),
                      name: regimeName.trim(),
                      description: regimeDesc.trim(),
                    };
                    const ok =
                      saveTargetId === "new"
                        ? await act(
                            "/regimes",
                            {
                              regime_id: crypto.randomUUID(),
                              metadata,
                              reference_source: { kind: "current_baseline" },
                              expected_context,
                            },
                            "已创建新工况并封存完整参考集。",
                          )
                        : await act(
                            `/regimes/${saveTargetId}/versions`,
                            {
                              metadata,
                              reference_source: { kind: "current_baseline" },
                              expected_context,
                            },
                            "已保存不可变工况新版本。",
                          );
                    if (ok) {
                      setRecipeCode("");
                      setRegimeName("");
                      setRegimeDesc("");
                      setRegimeReload((v) => v + 1);
                    }
                  }}
                >
                  <label>
                    保存目标
                    <select
                      aria-label="保存目标"
                      value={saveTargetId}
                      onChange={(e) => setSaveTargetId(e.target.value)}
                    >
                      <option value="new">新建独立工况</option>
                      {(regimeData?.items ?? []).map((item) => (
                        <option key={item.regime_id} value={item.regime_id}>
                          追加版本 ·{" "}
                          {item.latest_version?.name ?? item.regime_id}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    料号编码
                    <input
                      aria-label="料号编码"
                      required
                      pattern="[A-Za-z0-9._-]+"
                      maxLength={100}
                      value={recipeCode}
                      onChange={(e) => setRecipeCode(e.target.value)}
                      placeholder="如 PCB-A102-REV2"
                    />
                  </label>
                  <label>
                    工况名称
                    <input
                      aria-label="工况名称"
                      required
                      maxLength={100}
                      value={regimeName}
                      onChange={(e) => setRegimeName(e.target.value)}
                      placeholder="如 A102 正面环光标准取景"
                    />
                  </label>
                  <label>
                    工况说明
                    <input
                      aria-label="工况说明"
                      maxLength={2000}
                      value={regimeDesc}
                      onChange={(e) => setRegimeDesc(e.target.value)}
                      placeholder="可选：镜头焦段、光源档位与批次说明"
                    />
                  </label>
                  <button
                    type="submit"
                    className="full-width"
                    disabled={
                      !s.context?.can_save_current_baseline ||
                      s.running ||
                      !!s.replay ||
                      !recipeCode.trim() ||
                      !regimeName.trim()
                    }
                  >
                    <Save size={15} />
                    保存工况版本
                  </button>
                </form>
              ) : (
                <p className="muted small">
                  仅管理员可将当前标定参考集封存为独立工况版本。
                </p>
              )}
            </Panel>
          </div>
        </section>
      )}
      {profile !== "lab" && (
        <section
          role="tabpanel"
          id="baseline-panel-calibrate"
          aria-labelledby="baseline-tab-calibrate"
          hidden={activeBaselineTab !== "calibrate"}
        >
          <div className="baseline-two-col">
            <Panel title="建立参考基线" action={<Layers size={18} />}>
              <p className="muted small">
                {s.replay
                  ? "回放基线由数据集清单固定。"
                  : "采集期间暂停监测，不应用软件扰动。候选基线通过校验并保存后才替换；失败保留旧基线。"}
              </p>
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (
                    confirm &&
                    (await act(
                      "/baseline",
                      { count, note },
                      "新基线已建立，请采样当前窗口。",
                    ))
                  )
                    setConfirm(false);
                }}
              >
                <label>
                  样本数量
                  <input
                    disabled={!can("baseline", "baseline")}
                    type="number"
                    min={10}
                    max={100}
                    value={count}
                    onChange={(e) => setCount(Number(e.target.value))}
                    required
                  />
                </label>
                <label>
                  基线说明
                  <textarea
                    disabled={!can("baseline", "baseline")}
                    value={note}
                    maxLength={2000}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="工位、取景、光源与产品批次…"
                  />
                </label>
                <label className="check-label">
                  <input
                    disabled={!can("baseline", "baseline")}
                    type="checkbox"
                    checked={confirm}
                    onChange={(e) => setConfirm(e.target.checked)}
                    required
                  />
                  确认当前取景适合作为参考基线
                </label>
                <button
                  className="primary full-width"
                  disabled={
                    !can("baseline", "baseline") || !confirm || !!s.replay
                  }
                  type="submit"
                >
                  <RefreshCw size={15} />
                  建立新基线
                </button>
              </form>
              <details>
                <summary>清空当前基线</summary>
                <p className="muted small">
                  清空后需重建基线才能监测，不删除历史事件。
                </p>
                <button
                  className="danger-button"
                  disabled={!can("baseline", "reset") || !b || !!s.replay}
                  onClick={() =>
                    act(
                      "/baseline",
                      undefined,
                      "基线已清空，监测已暂停。",
                      "DELETE",
                    )
                  }
                >
                  <Trash2 size={14} />
                  重置基线
                </button>
              </details>
            </Panel>
            <Panel title="基线版本">
              <div className="version-list">
                {[...versions].reverse().map((e) => (
                  <div key={e.id}>
                    <span className="version-node" />
                    <strong>B{e.payload.generation}</strong>
                    <div>
                      <p>{e.payload.operator_note || "未填写现场说明"}</p>
                      <small>
                        {e.payload.sample_count} 帧 ·{" "}
                        {new Date(e.created * 1000).toLocaleString("zh-CN")}
                      </small>
                    </div>
                  </div>
                ))}
              </div>
            </Panel>
          </div>
        </section>
      )}
    </>
  );
}
