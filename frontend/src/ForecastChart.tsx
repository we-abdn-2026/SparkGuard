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
import type { ForecastSeriesSnapshot, TimeToThreshold } from "./types";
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
