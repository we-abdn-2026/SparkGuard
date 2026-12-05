import { Download, Play, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { download } from "./api";
import { useApi } from "./ApiScope";
import { Badge, Panel } from "./components";
import type {
  DatasetSummary,
  ForecastBacktestJob,
  ForecastReport,
} from "./types";
import { metrics } from "./types";

interface ResultPackageSummary {
  id: string;
  producer: {
    name: string;
    version: string;
    provenance: string;
    score_semantics: string;
  };
}

const candidateCatalog = [
  {
    spec_id: "kalman_holt_adapted",
    label: "Kalman+Holt 固定组合 + 残差适配 + 保形校准",
    algorithm: "kalman_holt_v1",
    enable_adaptation: true,
    enable_conformal: true,
    plugin_id: null,
  },
  {
    spec_id: "kalman_only",
    label: "Kalman 局部线性趋势（关闭残差适配）",
    algorithm: "kalman_v1",
    enable_adaptation: false,
    enable_conformal: true,
    plugin_id: null,
  },
  {
    spec_id: "holt_only",
    label: "Damped Holt 指数平滑（关闭残差适配）",
    algorithm: "damped_holt_v1",
    enable_adaptation: false,
    enable_conformal: true,
    plugin_id: null,
  },
  {
    spec_id: "uncalibrated_ablation",
    label: "Kalman+Holt 无保形校准对照",
    algorithm: "kalman_holt_v1",
    enable_adaptation: true,
    enable_conformal: false,
    plugin_id: null,
  },
  {
    spec_id: "subprocess_plugin",
    label: "子进程隔离插件（kalman_holt_subprocess_v1）",
    algorithm: "plugin",
    enable_adaptation: true,
    enable_conformal: true,
    plugin_id: "kalman_holt_subprocess_v1",
  },
] as const;

const jobStatusLabels: Record<ForecastBacktestJob["status"], string> = {
  pending: "排队等待",
  running: "滚动评估中",
  succeeded: "已完成",
  failed: "执行失败",
  interrupted_after_restart: "进程重启已中断（不自动重跑）",
};

const fmtNum = (val: number | null, digits = 3) =>
  val === null || !Number.isFinite(val) ? "—" : val.toFixed(digits);
const fmtPct = (val: number | null) =>
  val === null || !Number.isFinite(val) ? "—" : `${(val * 100).toFixed(1)}%`;

export function ForecastBacktestPanel() {
  const { api } = useApi();

  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [datasetId, setDatasetId] = useState("");
  const [results, setResults] = useState<ResultPackageSummary[]>([]);
  const [resultId, setResultId] = useState("");
  const [bucketSeconds, setBucketSeconds] = useState<"10" | "30" | "60">("10");
  const [initialBuckets, setInitialBuckets] = useState(10);
  const [originStride, setOriginStride] = useState(1);
  const [clockMode, setClockMode] = useState<
    "real_capture_time" | "synthetic_clock"
  >("real_capture_time");
  const [syntheticStep, setSyntheticStep] = useState(10);
  const [selectedSpecs, setSelectedSpecs] = useState<string[]>([
    "kalman_holt_adapted",
    "kalman_only",
    "holt_only",
  ]);
  const [enableDegradation, setEnableDegradation] = useState(false);
  const [degKind, setDegKind] = useState<
    "linear_drift" | "step_shift" | "noise_burst"
  >("linear_drift");
  const [degMagnitude, setDegMagnitude] = useState(-15);
  const [degSeed, setDegSeed] = useState(42);

  const [jobs, setJobs] = useState<ForecastBacktestJob[]>([]);
  const [selectedJobId, setSelectedJobId] = useState("");
  const [report, setReport] = useState<ForecastReport | null>(null);
  const [activeSeries, setActiveSeries] = useState("sharpness");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      api<DatasetSummary[]>("/datasets", "GET", undefined, controller.signal),
      api<{ items: ForecastBacktestJob[] }>(
        "/forecasting/backtests",
        "GET",
        undefined,
        controller.signal,
      ),
    ])
      .then(([dsList, jobRes]) => {
        if (controller.signal.aborted) return;
        setDatasets(dsList);
        if (!datasetId && dsList.length > 0) {
          setDatasetId(dsList[0].id);
        }
        setJobs(jobRes.items);
        if (!selectedJobId && jobRes.items.length > 0) {
          setSelectedJobId(jobRes.items[0].job_id);
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError((e as Error).message);
      });
    return () => controller.abort();
  }, [reloadTick]);

  useEffect(() => {
    setResults([]);
    setResultId("");
    if (!datasetId) return;
    const controller = new AbortController();
    api<ResultPackageSummary[]>(
      `/datasets/${datasetId}/inspection-results`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((items) => {
        if (!controller.signal.aborted) setResults(items);
      })
      .catch(() => {
        if (!controller.signal.aborted) setResults([]);
      });
    return () => controller.abort();
  }, [datasetId]);

  const currentJob = jobs.find((j) => j.job_id === selectedJobId) ?? null;

  const activeJobId = currentJob?.job_id ?? "";
  const activeJobRunning =
    currentJob?.status === "pending" || currentJob?.status === "running";

  useEffect(() => {
    if (!activeJobId || !activeJobRunning) {
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const updated = await api<ForecastBacktestJob>(
          `/forecasting/backtests/${activeJobId}`,
          "GET",
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setJobs((prev) =>
          prev.map((j) => (j.job_id === updated.job_id ? updated : j)),
        );
        if (updated.status === "pending" || updated.status === "running") {
          timer = setTimeout(() => void poll(), 700);
        }
      } catch (e) {
        if (!controller.signal.aborted) {
          setError((e as Error).message);
          timer = setTimeout(() => void poll(), 1500);
        }
      }
    };
    timer = setTimeout(() => void poll(), 500);
    return () => {
      if (timer) clearTimeout(timer);
      controller.abort();
    };
  }, [activeJobId, activeJobRunning]);

  useEffect(() => {
    setReport(null);
    if (!currentJob?.report_id || currentJob.status !== "succeeded") return;
    const controller = new AbortController();
    api<ForecastReport>(
      `/forecasting/reports/${currentJob.report_id}`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((loaded) => {
        if (controller.signal.aborted) return;
        setReport(loaded);
        const availSeries = Object.keys(loaded.candidates[0]?.series ?? {});
        if (availSeries.length && !availSeries.includes(activeSeries)) {
          setActiveSeries(availSeries[0]);
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError((e as Error).message);
      });
    return () => controller.abort();
  }, [currentJob?.report_id, currentJob?.status]);

  const submitBacktest = async () => {
    if (!datasetId || !selectedSpecs.length) return;
    setSubmitting(true);
    setError("");
    try {
      const specs = candidateCatalog
        .filter((c) => selectedSpecs.includes(c.spec_id))
        .map((c) => ({
          spec_id: c.spec_id,
          algorithm: c.algorithm,
          enable_adaptation: c.enable_adaptation,
          enable_conformal: c.enable_conformal,
          ...(c.plugin_id ? { plugin_id: c.plugin_id } : {}),
        }));
      const created = await api<{ job_id: string; status: string }>(
        "/forecasting/backtests",
        "POST",
        {
          dataset_id: datasetId,
          result_id: resultId || null,
          series: ["sharpness", "brightness", "contrast", "noise_level"],
          forecaster_specs: specs,
          bucket_policy: { bucket_seconds: Number(bucketSeconds) },
          initial_training_buckets: Number(initialBuckets),
          origin_stride: Number(originStride),
          horizons: [1, 3, 6, 12],
          clock_policy: {
            mode: clockMode,
            synthetic_start_utc: "2026-01-01T00:00:00+00:00",
            synthetic_step_seconds: Number(syntheticStep),
          },
          synthetic_degradation: enableDegradation
            ? {
                kind: degKind,
                target_series: "sharpness",
                start_bucket_offset: 2,
                magnitude: Number(degMagnitude),
                seed: Number(degSeed),
              }
            : null,
        },
      );
      const listRes = await api<{ items: ForecastBacktestJob[] }>(
        "/forecasting/backtests",
      );
      setJobs(listRes.items);
      setSelectedJobId(created.job_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const seriesKeys = Object.keys(report?.candidates[0]?.series ?? {});

  return (
    <>
      {error && (
        <div role="alert" className="notice danger">
          {error}
        </div>
      )}
      <div className="evaluation-grid">
        <Panel
          title="滚动时间起点回测配置"
          action={
            <button
              type="button"
              onClick={() => setReloadTick((v) => v + 1)}
              disabled={submitting}
            >
              <RefreshCw size={14} />
              刷新列表
            </button>
          }
        >
          <div className="evaluation-body">
            {!datasets.length ? (
              <div className="empty-state">
                <p>暂无已发布数据集。请先在“样本与回放”导入或发布数据集。</p>
                <a className="button" href="#lab/datasets">
                  前往样本与回放
                </a>
              </div>
            ) : (
              <>
                <div className="field-grid two-col">
                  <label>
                    数据集
                    <select
                      aria-label="回测数据集"
                      value={datasetId}
                      onChange={(e) => setDatasetId(e.target.value)}
                    >
                      {datasets.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.name}（基线 {d.baseline_count} / 评估{" "}
                          {d.evaluation_count}）
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    上游结果包（可选）
                    <select
                      aria-label="回测结果包"
                      value={resultId}
                      onChange={(e) => setResultId(e.target.value)}
                    >
                      <option value="">不附加外部结果包（仅图像指标）</option>
                      {results.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.producer.name} / {r.producer.version}（
                          {r.producer.score_semantics}）
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div className="field-grid two-col">
                  <label>
                    时间桶宽
                    <select
                      aria-label="回测时间桶宽"
                      value={bucketSeconds}
                      onChange={(e) =>
                        setBucketSeconds(e.target.value as "10" | "30" | "60")
                      }
                    >
                      <option value="10">10 秒 / 桶</option>
                      <option value="30">30 秒 / 桶</option>
                      <option value="60">60 秒 / 桶</option>
                    </select>
                  </label>
                  <label>
                    时间证据策略
                    <select
                      aria-label="回测时间策略"
                      value={clockMode}
                      onChange={(e) =>
                        setClockMode(
                          e.target.value as
                            | "real_capture_time"
                            | "synthetic_clock",
                        )
                      }
                    >
                      <option value="real_capture_time">
                        真实采集时间（要求样本带时区）
                      </option>
                      <option value="synthetic_clock">
                        软件模拟时钟（标注为时间模拟）
                      </option>
                    </select>
                  </label>
                </div>
                <div className="field-grid two-col">
                  <label>
                    初始训练桶数
                    <input
                      type="number"
                      min={5}
                      max={500}
                      value={initialBuckets}
                      onChange={(e) =>
                        setInitialBuckets(Number(e.target.value))
                      }
                    />
                  </label>
                  <label>
                    起点滚动步距（桶）
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={originStride}
                      onChange={(e) => setOriginStride(Number(e.target.value))}
                    />
                  </label>
                </div>
                {clockMode === "synthetic_clock" && (
                  <label>
                    模拟样本间隔（秒）
                    <input
                      type="number"
                      min={1}
                      max={600}
                      value={syntheticStep}
                      onChange={(e) => setSyntheticStep(Number(e.target.value))}
                    />
                  </label>
                )}
                <fieldset className="backtest-candidates">
                  <legend>对比候选预测器</legend>
                  {candidateCatalog.map((cand) => {
                    const checked = selectedSpecs.includes(cand.spec_id);
                    return (
                      <label key={cand.spec_id} className="checkbox-row">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            setSelectedSpecs((prev) =>
                              e.target.checked
                                ? [...prev, cand.spec_id]
                                : prev.filter((id) => id !== cand.spec_id),
                            );
                          }}
                        />
                        <span>{cand.label}</span>
                      </label>
                    );
                  })}
                </fieldset>
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={enableDegradation}
                    onChange={(e) => setEnableDegradation(e.target.checked)}
                  />
                  <span>仅在测试段注入可复现软件退化（不修改共享源数据）</span>
                </label>
                {enableDegradation && (
                  <div className="field-grid two-col">
                    <label>
                      退化形态（清晰度）
                      <select
                        value={degKind}
                        onChange={(e) =>
                          setDegKind(
                            e.target.value as
                              | "linear_drift"
                              | "step_shift"
                              | "noise_burst",
                          )
                        }
                      >
                        <option value="linear_drift">线性渐变退化</option>
                        <option value="step_shift">阶跃偏移</option>
                        <option value="noise_burst">固定种子噪声突发</option>
                      </select>
                    </label>
                    <label>
                      幅度 / 随机种子
                      <div className="inline-pair">
                        <input
                          aria-label="退化幅度"
                          type="number"
                          value={degMagnitude}
                          onChange={(e) =>
                            setDegMagnitude(Number(e.target.value))
                          }
                        />
                        <input
                          aria-label="随机种子"
                          type="number"
                          min={0}
                          value={degSeed}
                          onChange={(e) => setDegSeed(Number(e.target.value))}
                        />
                      </div>
                    </label>
                  </div>
                )}
                <div className="actions">
                  <button
                    type="button"
                    className="primary"
                    disabled={
                      submitting || !datasetId || selectedSpecs.length === 0
                    }
                    onClick={() => void submitBacktest()}
                  >
                    <Play size={15} />
                    {submitting ? "正在提交…" : "运行滚动回测"}
                  </button>
                </div>
              </>
            )}
          </div>
        </Panel>

        <Panel title="回测任务与历史封存报告">
          <div className="evaluation-body">
            <label>
              选择回测任务记录
              <select
                aria-label="历史回测任务"
                value={selectedJobId}
                onChange={(e) => setSelectedJobId(e.target.value)}
              >
                <option value="">选择回测任务…</option>
                {jobs.map((j) => (
                  <option key={j.job_id} value={j.job_id}>
                    {new Date(j.created * 1000).toLocaleString("zh-CN")} ·{" "}
                    {jobStatusLabels[j.status]} · {j.job_id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </label>
            {!jobs.length && (
              <p className="muted">
                尚无时序回测记录；左侧显式提交后生成封存报告，刷新页面不会自动重跑。
              </p>
            )}
            {currentJob && (
              <dl className="fact-list">
                <div>
                  <dt>任务状态</dt>
                  <dd>
                    <Badge
                      tone={
                        currentJob.status === "succeeded"
                          ? "green"
                          : currentJob.status === "failed" ||
                              currentJob.status === "interrupted_after_restart"
                            ? "orange"
                            : "blue"
                      }
                    >
                      {jobStatusLabels[currentJob.status]}
                    </Badge>
                  </dd>
                </div>
                <div>
                  <dt>时间策略</dt>
                  <dd>
                    {currentJob.spec.clock_policy.mode === "synthetic_clock"
                      ? "软件模拟时钟"
                      : "真实采集时间"}
                  </dd>
                </div>
                <div>
                  <dt>桶宽 / 训练起点</dt>
                  <dd>
                    {currentJob.spec.bucket_policy.bucket_seconds}s · 前{" "}
                    {currentJob.spec.initial_training_buckets} 桶
                  </dd>
                </div>
                {currentJob.report_id && (
                  <div>
                    <dt>封存报告摘要</dt>
                    <dd>{currentJob.report_id.slice(0, 16)}…</dd>
                  </div>
                )}
              </dl>
            )}
            {currentJob?.error && (
              <div role="alert" className="notice danger">
                {currentJob.error}
              </div>
            )}
            {report && (
              <div className="actions">
                <Badge
                  tone={
                    report.protocol.time_provenance ===
                    "synthetic_clock_simulation"
                      ? "orange"
                      : "blue"
                  }
                >
                  {report.protocol.time_provenance ===
                  "synthetic_clock_simulation"
                    ? "软件时间模拟"
                    : "真实声明采集时间"}
                </Badge>
                {report.dataset.contains_synthetic_or_perturbed && (
                  <Badge tone="orange">含合成／软件扰动样本</Badge>
                )}
                {report.protocol.synthetic_degradation && (
                  <Badge tone="orange">
                    测试段注入退化 ({report.protocol.synthetic_degradation.kind}{" "}
                    · seed {report.protocol.synthetic_degradation.seed})
                  </Badge>
                )}
                <button
                  type="button"
                  onClick={() =>
                    download(
                      `spark-forecast-backtest-${report.report_sha256.slice(0, 8)}.json`,
                      report,
                    )
                  }
                >
                  <Download size={14} />
                  导出封存报告
                </button>
              </div>
            )}
          </div>
        </Panel>
      </div>

      {report && (
        <Panel
          title="分步长无泄漏滚动指标对比"
          action={
            <label className="compact-control">
              序列指标
              <select
                aria-label="回测展示指标"
                value={activeSeries}
                onChange={(e) => setActiveSeries(e.target.value)}
              >
                {seriesKeys.map((k) => (
                  <option key={k} value={k}>
                    {metrics[k] ?? k}
                  </option>
                ))}
              </select>
            </label>
          }
        >
          <div className="evaluation-body">
            <div
              className="table-scroll"
              role="region"
              aria-label="预测候选分步长对比表"
              tabIndex={0}
            >
              <table className="comparison-table forecast-report-table">
                <thead>
                  <tr>
                    <th>候选预测器</th>
                    <th>步长</th>
                    <th>MAE</th>
                    <th>sMAPE</th>
                    <th>Pinball (0.1 / 0.5 / 0.9)</th>
                    <th>80% 覆盖 (p10–p90)</th>
                    <th>90% 覆盖 (p05–p95)</th>
                    <th>有效配对 / 计划</th>
                    <th>预热 / Gap / 失败</th>
                  </tr>
                </thead>
                <tbody>
                  {report.candidates.flatMap((cand) => {
                    const sReport = cand.series[activeSeries];
                    if (!sReport) return [];
                    return report.protocol.horizons.map((h) => {
                      const m = sReport.horizons[String(h)];
                      if (!m) return null;
                      return (
                        <tr key={`${cand.spec.spec_id}-${h}`}>
                          <td>{cand.spec.spec_id}</td>
                          <td>
                            {h} 桶 (+{h * report.protocol.bucket_seconds}s)
                          </td>
                          <td>{fmtNum(m.mae)}</td>
                          <td>{fmtPct(m.smape)}</td>
                          <td>
                            {fmtNum(m.pinball_q10)} / {fmtNum(m.pinball_q50)} /{" "}
                            {fmtNum(m.pinball_q90)}
                          </td>
                          <td>
                            {fmtPct(m.coverage_80)}（{m.calibrated_paired_count}
                            ）
                          </td>
                          <td>
                            {fmtPct(m.coverage_90)}（{m.calibrated_paired_count}
                            ）
                          </td>
                          <td>
                            {m.paired_count} / {m.planned_targets}
                          </td>
                          <td>
                            {m.warmup_count} / {m.gap_target_count} /{" "}
                            {m.failed_count}
                          </td>
                        </tr>
                      );
                    });
                  })}
                </tbody>
              </table>
            </div>

            <div
              className="table-scroll"
              role="region"
              aria-label="单步耗时与变点评估表"
              tabIndex={0}
            >
              <table className="comparison-table forecast-report-table">
                <thead>
                  <tr>
                    <th>候选预测器</th>
                    <th>update p50 / p95 / max (ms)</th>
                    <th>predict p50 / p95 / max (ms)</th>
                    <th>声明变点延迟 / 漏检</th>
                    <th>测试段软件注入变点延迟</th>
                  </tr>
                </thead>
                <tbody>
                  {report.candidates.map((cand) => {
                    const u = cand.cpu_step_latency.update;
                    const p = cand.cpu_step_latency.predict;
                    const cp =
                      cand.series[activeSeries]?.changepoint_evaluation;
                    const decl = cp?.declared_labels;
                    const sim = cp?.synthetic_injected;
                    return (
                      <tr key={cand.spec.spec_id}>
                        <td>{cand.spec.spec_id}</td>
                        <td>
                          {fmtNum(u.p50_ms)} / {fmtNum(u.p95_ms)} /{" "}
                          {fmtNum(u.max_ms)}
                        </td>
                        <td>
                          {fmtNum(p.p50_ms)} / {fmtNum(p.p95_ms)} /{" "}
                          {fmtNum(p.max_ms)}
                        </td>
                        <td>
                          {!decl || decl.status === "not_labeled"
                            ? `未标注变点（触发 ${decl?.detected_count ?? 0} 次）`
                            : `${fmtNum(decl.mean_delay_seconds, 1)}s · 漏检 ${decl.missed_count}/${decl.labeled_count}`}
                        </td>
                        <td>
                          {!sim
                            ? "未启用"
                            : sim.missed
                              ? "观察截止前未检出（漏检）"
                              : `${fmtNum(sim.delay_seconds, 1)}s（模拟）`}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="muted small">
              运行环境：{report.environment.platform} · Python{" "}
              {report.environment.python} · NumPy {report.environment.numpy} ·
              SciPy {report.environment.scipy} · 预测源码摘要{" "}
              {report.forecast_source_sha256.slice(0, 12)}
            </p>
          </div>
        </Panel>
      )}
    </>
  );
}
