import { useEffect, useState } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Badge } from "./components";
import type {
  ForecastingSnapshot,
  ForecastSeriesSnapshot,
  TimeToThreshold,
} from "./types";
import { metrics, stamp } from "./types";

const tooltipStyle = {
  background: "#181e27",
  border: "1px solid rgba(226, 236, 248, 0.14)",
  borderRadius: 6,
  color: "#ecf1f7",
  fontSize: 12,
  boxShadow: "0 8px 24px rgba(0, 0, 0, 0.42)",
};

export function renderTtdBadge(ttd: TimeToThreshold | undefined) {
  if (!ttd || ttd.status === "unavailable") {
    return <Badge>TTD 不可用</Badge>;
  }
  if (ttd.status === "already_crossed") {
    return <Badge tone="orange">已达规则阈值</Badge>;
  }
  if (ttd.status === "crossing") {
    const mid = ttd.T_mid_seconds !== null ? `${ttd.T_mid_seconds}s` : "期限外";
    const low = ttd.T_low_seconds !== null ? `${ttd.T_low_seconds}s` : "—";
    const high =
      ttd.T_high_seconds !== null
        ? `${ttd.T_high_seconds}s`
        : `>${ttd.forecast_horizon_seconds}s`;
    return (
      <Badge tone="orange">
        风险越限 {mid}（带 {low}–{high}）
      </Badge>
    );
  }
  if (ttd.status === "no_crossing") {
    return <Badge tone="blue">期限内无显著越限</Badge>;
  }
  return <Badge>TTD 预热／校准不足</Badge>;
}

interface ChartPoint {
  ts_ms: number;
  observed: number | null;
  forecast_p50: number | null;
  forecast_p10: number | null;
  forecast_p90: number | null;
  band80: [number, number] | null;
}

export function ForecastChart({
  seriesData,
  bucketSeconds,
  observingHistoryFrame,
}: {
  seriesData: ForecastSeriesSnapshot | undefined;
  bucketSeconds: number;
  observingHistoryFrame?: number | null;
}) {
  if (observingHistoryFrame !== null && observingHistoryFrame !== undefined) {
    return (
      <div className="chart-empty" role="status">
        当前正在查看历史采样帧 #{observingHistoryFrame}
        ，不将当前实时预测叠加为历史帧当时的预测；返回当前采样后查看实时预测带。
      </div>
    );
  }

  if (!seriesData) {
    return (
      <div className="chart-empty" role="status">
        当前指标未启用流式时序预测。
      </div>
    );
  }

  const { envelope, history_buckets: buckets, unit, metric } = seriesData;
  const label = metrics[metric] ?? metric;
  const ttd = envelope.time_to_threshold;

  if (envelope.status === "unavailable" || envelope.status === "error") {
    return (
      <div className="chart-empty" role="status">
        {envelope.status === "error"
          ? `预测状态异常：${envelope.reason || "数值校验失败"}`
          : `预测暂不可用（${envelope.reason || "等待基线或上游输入"}）`}
      </div>
    );
  }

  const points: ChartPoint[] = [];
  for (const b of buckets) {
    if (b.is_gap) {
      // Explicit null point breaks the observed line across gap intervals.
      points.push({
        ts_ms: Math.round(((b.start_utc + b.end_utc) / 2) * 1000),
        observed: null,
        forecast_p50: null,
        forecast_p10: null,
        forecast_p90: null,
        band80: null,
      });
    } else if (b.value !== null && Number.isFinite(b.value)) {
      points.push({
        ts_ms: Math.round(b.end_utc * 1000),
        observed: b.value,
        forecast_p50: null,
        forecast_p10: null,
        forecast_p90: null,
        band80: null,
      });
    }
  }

  const issuedUtc = envelope.issued_at_utc;
  const calibrated = envelope.quantiles.filter(
    (q) => q.status === "ok" && q.p50 !== null,
  );

  if (issuedUtc !== null && calibrated.length > 0) {
    const lastObs = [...buckets]
      .reverse()
      .find((b) => !b.is_gap && b.value !== null);
    if (lastObs && lastObs.value !== null) {
      points.push({
        ts_ms: Math.round(issuedUtc * 1000),
        observed: lastObs.value,
        forecast_p50: lastObs.value,
        forecast_p10: lastObs.value,
        forecast_p90: lastObs.value,
        band80: [lastObs.value, lastObs.value],
      });
    }
    for (const q of calibrated) {
      const targetMs = Math.round((issuedUtc + q.lead_seconds) * 1000);
      points.push({
        ts_ms: targetMs,
        observed: null,
        forecast_p50: q.p50,
        forecast_p10: q.p10,
        forecast_p90: q.p90,
        band80: q.p10 !== null && q.p90 !== null ? [q.p10, q.p90] : null,
      });
    }
  }

  const numericVals: number[] = [];
  for (const p of points) {
    if (p.observed !== null) numericVals.push(p.observed);
    if (p.forecast_p50 !== null) numericVals.push(p.forecast_p50);
    if (p.forecast_p10 !== null) numericVals.push(p.forecast_p10);
    if (p.forecast_p90 !== null) numericVals.push(p.forecast_p90);
  }
  if (ttd.upper_threshold != null && Number.isFinite(ttd.upper_threshold)) {
    numericVals.push(ttd.upper_threshold);
  }
  if (ttd.lower_threshold != null && Number.isFinite(ttd.lower_threshold)) {
    numericVals.push(ttd.lower_threshold);
  }

  if (!numericVals.length) {
    return (
      <div className="chart" aria-label="时序预测图">
        <div className="chart-toolbar">
          <span className="muted small">
            {label} · 桶宽 {bucketSeconds}s · 已封闭有效桶{" "}
            {envelope.valid_bucket_count ?? 0}/30
          </span>
          {renderTtdBadge(ttd)}
        </div>
        <div className="chart-empty" role="status">
          等待首个 {bucketSeconds}s 时间桶封闭后展示观测序列；满 30 个有效桶及
          40 个成熟残差后启用保形预测带。
        </div>
      </div>
    );
  }

  const low = Math.min(...numericVals);
  const high = Math.max(...numericVals);
  const pad = Math.max((high - low) * 0.12, Math.abs(high) * 0.02, 0.1);
  const maxLeadSec = calibrated.length
    ? calibrated[calibrated.length - 1].lead_seconds
    : envelope.quantiles.length
      ? envelope.quantiles[envelope.quantiles.length - 1].lead_seconds
      : 0;

  return (
    <div className="chart" aria-label="时序预测图">
      <div className="chart-toolbar">
        <span className="muted small">
          {label} · {unit} · 桶宽 {bucketSeconds}s
          {issuedUtc !== null ? ` · 发出 ${stamp(issuedUtc)}` : ""}
          {maxLeadSec > 0 ? ` · 步长至 +${maxLeadSec}s` : ""}
        </span>
        {renderTtdBadge(ttd)}
      </div>
      {envelope.status === "warmup" && (
        <p className="muted small forecast-warmup-note">
          保形校准预热中（有效桶 {envelope.valid_bucket_count ?? 0}/30，首步残差{" "}
          {envelope.quantiles[0]?.calibration_count ?? 0}
          /40），未达门槛前不输出伪造预测区间。
        </p>
      )}
      <ResponsiveContainer width="100%" height={220}>
        <ComposedChart
          data={points}
          accessibilityLayer
          margin={{ top: 12, right: 12, left: -20, bottom: 0 }}
        >
          <CartesianGrid stroke="rgba(226, 236, 248, 0.06)" vertical={false} />
          <XAxis
            dataKey="ts_ms"
            type="number"
            domain={["dataMin", "dataMax"]}
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
            minTickGap={28}
            tickFormatter={(ms: number) => stamp(ms / 1000)}
          />
          <YAxis
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
            width={64}
            domain={[Math.max(0, low - pad), high + pad]}
            tickFormatter={(value: number) =>
              Math.abs(value) >= 1000
                ? `${(value / 1000).toFixed(1)}k`
                : Number(value.toFixed(1)).toString()
            }
          />
          <Tooltip
            contentStyle={tooltipStyle}
            labelFormatter={(ms) =>
              typeof ms === "number" ? `时间 ${stamp(ms / 1000)}` : ""
            }
            formatter={(val, name) => {
              if (Array.isArray(val) && val.length === 2) {
                return [
                  `${Number(val[0]).toFixed(2)} – ${Number(val[1]).toFixed(2)} ${unit}`,
                  "p10–p90 (80% 带)",
                ];
              }
              return typeof val === "number"
                ? [`${val.toFixed(2)} ${unit}`, String(name)]
                : ["—", String(name)];
            }}
          />
          {ttd.upper_threshold != null && (
            <ReferenceLine
              y={ttd.upper_threshold}
              stroke="#f2747d"
              strokeDasharray="4 4"
              ifOverflow="extendDomain"
            />
          )}
          {ttd.lower_threshold != null && (
            <ReferenceLine
              y={ttd.lower_threshold}
              stroke="#f2747d"
              strokeDasharray="4 4"
              ifOverflow="extendDomain"
            />
          )}
          {issuedUtc !== null && (
            <ReferenceLine
              x={Math.round(issuedUtc * 1000)}
              stroke="#78a9ff"
              strokeDasharray="3 3"
            />
          )}
          <Area
            name="p10–p90 预测带"
            type="linear"
            dataKey="band80"
            stroke="none"
            fill="#78a9ff"
            fillOpacity={0.18}
            connectNulls={false}
            isAnimationActive={false}
          />
          <Line
            name="已封闭桶观测"
            type="linear"
            dataKey="observed"
            stroke="#4cc9a4"
            strokeWidth={2}
            dot={false}
            connectNulls={false}
            isAnimationActive={false}
          />
          <Line
            name="预测中位 p50"
            type="linear"
            dataKey="forecast_p50"
            stroke="#ff8a3d"
            strokeWidth={2}
            strokeDasharray="5 3"
            dot={{ fill: "#ff8a3d", r: 2.5, strokeWidth: 0 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
      <div className="chart-legend" aria-label="预测图例">
        <span>
          <i className="current-line" />
          已封闭桶观测（Gap 断线）
        </span>
        <span>
          <i className="forecast-line" />
          p50 预测与 p10–p90 带
        </span>
        <span>
          <i className="threshold-line" />
          生效规则阈值
        </span>
      </div>
    </div>
  );
}

const FORECAST_SERIES_OPTIONS: readonly [string, string][] = [
  ["sharpness", "清晰度"],
  ["brightness", "亮度"],
  ["contrast", "对比度"],
  ["noise_level", "噪声代理"],
  ["confidence", "判定置信度"],
  ["anomaly_score", "异常分数"],
  ["ng_rate", "NG 比例"],
];

const DEFAULT_FORECAST_SERIES = [
  "sharpness",
  "brightness",
  "contrast",
  "noise_level",
  "confidence",
  "ng_rate",
];

export function ForecastConfigForm({
  snapshot,
  canConfigure,
  running,
  busy,
  open,
  onOpenChange,
  onSave,
}: {
  snapshot: ForecastingSnapshot | undefined;
  canConfigure: boolean;
  running: boolean;
  busy: boolean;
  open: boolean;
  onOpenChange: (next: boolean) => void;
  onSave: (body: unknown, message: string) => Promise<boolean>;
}) {
  const cfg = snapshot?.config;
  const plugins = snapshot?.registered_plugins?.length
    ? snapshot.registered_plugins
    : [
        {
          plugin_id: "kalman_holt_subprocess_v1",
          name: "Kalman+Holt Isolated Worker",
          version: "1.0.0",
        },
      ];
  const configSig = cfg ? JSON.stringify(cfg) : "";
  const [bucketSeconds, setBucketSeconds] = useState<10 | 30 | 60>(
    cfg?.bucket_seconds ?? 10,
  );
  const [forecaster, setForecaster] = useState<"kalman_holt_v1" | "plugin">(
    cfg?.forecaster ?? "kalman_holt_v1",
  );
  const [enableAdaptation, setEnableAdaptation] = useState(
    cfg?.enable_adaptation ?? true,
  );
  const [enableConformal, setEnableConformal] = useState(
    cfg?.enable_conformal ?? true,
  );
  const [pluginId, setPluginId] = useState(
    cfg?.plugin_id ?? plugins[0].plugin_id,
  );
  const [pluginTimeout, setPluginTimeout] = useState(
    String(cfg?.plugin_timeout_seconds ?? 1),
  );
  const [horizonsText, setHorizonsText] = useState(
    (cfg?.horizons ?? [1, 3, 6, 12, 30, 60]).join(", "),
  );
  const [selectedSeries, setSelectedSeries] = useState<string[]>(
    cfg?.series ?? DEFAULT_FORECAST_SERIES,
  );
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    if (!cfg) return;
    setBucketSeconds(cfg.bucket_seconds);
    setForecaster(cfg.forecaster);
    setEnableAdaptation(cfg.enable_adaptation ?? true);
    setEnableConformal(cfg.enable_conformal ?? true);
    setPluginId(cfg.plugin_id ?? plugins[0].plugin_id);
    setPluginTimeout(String(cfg.plugin_timeout_seconds));
    setHorizonsText(cfg.horizons.join(", "));
    setSelectedSeries(cfg.series);
    setLocalError("");
  }, [configSig]);

  const controlsDisabled = !canConfigure || running || busy;
  const activeBucket = cfg?.bucket_seconds ?? 10;
  const activeEngine =
    cfg?.forecaster === "plugin" ? `插件 ${cfg.plugin_id}` : "内置 Kalman+Holt";
  const activeFlags = `${(cfg?.enable_adaptation ?? true) ? "适配开" : "适配关"} / ${(cfg?.enable_conformal ?? true) ? "保形开" : "保形关"}`;

  return (
    <details
      className="forecast-config-disclosure"
      open={open}
      onToggle={(e) => onOpenChange(e.currentTarget.open)}
    >
      <summary>
        时序预测运行配置（桶宽 {activeBucket}s · {activeEngine} · {activeFlags}
        ）
      </summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setLocalError("");
          const tokens = horizonsText
            .split(/[,，\s]+/)
            .map((item) => item.trim())
            .filter(Boolean);
          const parsedHorizons = tokens.map((item) =>
            /^[0-9]+$/.test(item) ? Number(item) : NaN,
          );
          const strictlyIncreasing = parsedHorizons.every(
            (val, idx) =>
              Number.isInteger(val) &&
              val >= 1 &&
              val <= 360 &&
              (idx === 0 || val > parsedHorizons[idx - 1]),
          );
          if (
            !parsedHorizons.length ||
            parsedHorizons.length > 12 ||
            !strictlyIncreasing
          ) {
            setLocalError(
              "预测步长须为 1–12 个严格递增整数（1–360 桶），例如 1, 3, 6, 12, 30, 60。",
            );
            return;
          }
          if (!selectedSeries.length) {
            setLocalError("请至少选择一条预测指标序列。");
            return;
          }
          const timeoutVal = Number(pluginTimeout);
          if (
            forecaster === "plugin" &&
            (!pluginId.trim() ||
              !Number.isFinite(timeoutVal) ||
              timeoutVal < 0.1 ||
              timeoutVal > 5)
          ) {
            setLocalError(
              "隔离插件须选择已登记插件标识，且超时位于 0.1–5 秒。",
            );
            return;
          }
          const orderedSeries = FORECAST_SERIES_OPTIONS.map(
            ([key]) => key,
          ).filter((key) => selectedSeries.includes(key));
          void onSave(
            {
              bucket_seconds: bucketSeconds,
              horizons: parsedHorizons,
              series: orderedSeries,
              forecaster,
              enable_adaptation: enableAdaptation,
              enable_conformal: enableConformal,
              plugin_id: forecaster === "plugin" ? pluginId.trim() : null,
              plugin_timeout_seconds:
                forecaster === "plugin"
                  ? timeoutVal
                  : (cfg?.plugin_timeout_seconds ?? 1),
            },
            "时序预测配置已更新，时间桶与校准窗口已重置。",
          );
        }}
      >
        {localError && (
          <div className="notice danger" role="alert">
            {localError}
          </div>
        )}
        <div className="field-grid two-col">
          <label>
            时间桶宽
            <select
              aria-label="预测时间桶宽"
              disabled={controlsDisabled}
              value={String(bucketSeconds)}
              onChange={(e) =>
                setBucketSeconds(Number(e.target.value) as 10 | 30 | 60)
              }
            >
              <option value="10">10 秒 / 桶</option>
              <option value="30">30 秒 / 桶</option>
              <option value="60">60 秒 / 桶</option>
            </select>
          </label>
          <label>
            预测引擎
            <select
              aria-label="预测引擎"
              disabled={controlsDisabled}
              value={forecaster}
              onChange={(e) =>
                setForecaster(e.target.value as "kalman_holt_v1" | "plugin")
              }
            >
              <option value="kalman_holt_v1">
                内置 Joseph-Kalman + Damped Holt
              </option>
              <option value="plugin">服务端白名单隔离插件</option>
            </select>
          </label>
        </div>
        {forecaster === "plugin" && (
          <div className="field-grid two-col">
            <label>
              隔离预测插件
              <select
                aria-label="预测插件标识"
                disabled={controlsDisabled}
                value={pluginId}
                onChange={(e) => setPluginId(e.target.value)}
              >
                {plugins.map((p) => (
                  <option key={p.plugin_id} value={p.plugin_id}>
                    {p.name} ({p.plugin_id} · v{p.version})
                  </option>
                ))}
                {!plugins.some((p) => p.plugin_id === pluginId) && pluginId && (
                  <option value={pluginId}>{pluginId}</option>
                )}
              </select>
            </label>
            <label>
              插件单步超时（秒，0.1–5）
              <input
                aria-label="预测插件超时"
                type="number"
                min={0.1}
                max={5}
                step={0.1}
                disabled={controlsDisabled}
                value={pluginTimeout}
                onChange={(e) => setPluginTimeout(e.target.value)}
              />
            </label>
          </div>
        )}
        <label>
          预测步长（桶数，严格递增）
          <input
            aria-label="预测步长列表"
            disabled={controlsDisabled}
            value={horizonsText}
            onChange={(e) => setHorizonsText(e.target.value)}
            placeholder="1, 3, 6, 12, 30, 60"
          />
        </label>
        <label className="checkbox-row">
          <input
            aria-label="启用残差偏差适配"
            type="checkbox"
            disabled={controlsDisabled}
            checked={enableAdaptation}
            onChange={(e) => setEnableAdaptation(e.target.checked)}
          />
          启用有界残差偏差适配（CUSUM / Page-Hinkley 变点加速跟踪）
        </label>
        <label className="checkbox-row">
          <input
            aria-label="启用滚动保形校准"
            type="checkbox"
            disabled={controlsDisabled}
            checked={enableConformal}
            onChange={(e) => setEnableConformal(e.target.checked)}
          />
          启用分步长滚动保形校准（输出 p10–p90 与 90% 预测区间）
        </label>
        <fieldset className="backtest-candidates">
          <legend>启用预测指标序列</legend>
          <div className="series-check-grid">
            {FORECAST_SERIES_OPTIONS.map(([key, label]) => (
              <label key={key} className="checkbox-row">
                <input
                  type="checkbox"
                  disabled={controlsDisabled}
                  checked={selectedSeries.includes(key)}
                  onChange={(e) =>
                    setSelectedSeries((prev) =>
                      e.target.checked
                        ? [...prev, key]
                        : prev.filter((item) => item !== key),
                    )
                  }
                />
                {label}
              </label>
            ))}
          </div>
        </fieldset>
        {running && (
          <p className="muted small">
            请先暂停实时监测，再保存时序预测配置；保存后将推进观测上下文并重新累计时间桶。
          </p>
        )}
        <button type="submit" disabled={controlsDisabled}>
          保存预测配置
        </button>
      </form>
    </details>
  );
}
