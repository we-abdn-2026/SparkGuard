import { useApi } from "./ApiScope";

import { ArrowUpRight, Download, Expand, ImageOff, X } from "lucide-react";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Baseline, Frame, Quality, SpatialCluster } from "./types";
import { gridCellLabels, metricDetails, metrics, stamp } from "./types";

export function Badge({
  children,
  tone = "",
}: {
  children: ReactNode;
  tone?: string;
}) {
  return <span className={`badge ${tone}`}>{children}</span>;
}
export function StatusFact({
  title,
  value,
  source,
  observedAt,
  stale = false,
  tone = "",
}: {
  title: string;
  value: string;
  source: string;
  observedAt?: number | null;
  stale?: boolean;
  tone?: string;
}) {
  return (
    <div className="status-fact">
      <span className="muted small">{title}</span>
      <Badge tone={stale ? "orange" : tone}>{value}</Badge>
      <small>
        {source}
        {observedAt
          ? ` · ${new Date(observedAt * 1000).toLocaleTimeString("zh-CN", { hour12: false })}`
          : ""}
        {stale ? " · 已过期" : ""}
      </small>
    </div>
  );
}
export function Panel({
  title,
  action,
  children,
  className = "",
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-heading">
        <div>
          <h2>{title}</h2>
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
export function ImageView({
  src: inputSource,
  overlaySrc: inputOverlay,
  clusters,
  label,
  meta,
  compact = false,
  transform,
}: {
  src?: string | null;
  overlaySrc?: string | null;
  clusters?: SpatialCluster[];
  label: string;
  meta?: string;
  compact?: boolean;
  transform?: { zoom: number; x: number; y: number };
}) {
  const { apiUrl } = useApi();

  const src = inputSource ? apiUrl(inputSource) : inputSource;
  const overlaySrc = inputOverlay ? apiUrl(inputOverlay) : inputOverlay;
  const [open, setOpen] = useState(false);
  const [failedSource, setFailedSource] = useState<string | null>(null);
  const [dimensions, setDimensions] = useState<{
    width: number;
    height: number;
  } | null>(null);
  useEffect(() => setDimensions(null), [label]);
  useEffect(() => setFailedSource(null), [src]);
  const failed = !!src && failedSource === src;
  const trigger = useRef<HTMLButtonElement>(null);
  const originalImage = useRef<HTMLImageElement>(null);
  const [modalSource, setModalSource] = useState("");
  const modal = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open]);
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  const transformStyle = transform
    ? {
        transform: `scale(${transform.zoom})`,
        transformOrigin: `${transform.x}% ${transform.y}%`,
      }
    : undefined;
  return (
    <>
      <div className={`image-view ${compact ? "compact" : ""}`}>
        <div className="image-label">
          <span>
            <i />
            {label}
          </span>
          <small>{meta}</small>
        </div>
        {src && !failed ? (
          <div className="image-viewport">
            <img
              ref={originalImage}
              src={src}
              alt={label}
              onError={() => setFailedSource(src)}
              onLoad={(e) =>
                setDimensions({
                  width: e.currentTarget.naturalWidth,
                  height: e.currentTarget.naturalHeight,
                })
              }
              style={transformStyle}
            />
            {overlaySrc && (
              <div
                className="image-overlay-heatmap"
                aria-hidden="true"
                style={{
                  ...transformStyle,
                  backgroundImage: `url("${overlaySrc}")`,
                }}
              />
            )}
            {clusters && clusters.length > 0 && (
              <div
                className="image-cluster-layer"
                aria-hidden="true"
                style={transformStyle}
              >
                {clusters.map((cluster) => {
                  const [bx, by, bw, bh] = cluster.bbox_norm;
                  const leftPct = Math.max(0, Math.min(98, bx * 100));
                  const topPct = Math.max(0, Math.min(98, by * 100));
                  const widthPct = Math.max(
                    2.5,
                    Math.min(100 - leftPct, bw * 100),
                  );
                  const heightPct = Math.max(
                    2.5,
                    Math.min(100 - topPct, bh * 100),
                  );
                  const pinRight = leftPct > 68;
                  const pinInsideTop = topPct < 8;
                  return (
                    <div
                      key={cluster.rank}
                      className="image-cluster-box"
                      style={{
                        left: `${leftPct}%`,
                        top: `${topPct}%`,
                        width: `${widthPct}%`,
                        height: `${heightPct}%`,
                      }}
                    >
                      <span
                        className={`${pinRight ? "pin-right" : ""} ${pinInsideTop ? "pin-inside" : ""}`.trim()}
                      >
                        #{cluster.rank}{" "}
                        {gridCellLabels[cluster.grid_cell] ?? cluster.grid_cell}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
            {dimensions && (
              <span className="image-dimensions">
                {dimensions.width} × {dimensions.height}
              </span>
            )}
          </div>
        ) : (
          <div className="image-empty">
            <ImageOff size={30} />
            <span>{failed ? "图像不可用，请检查文件或服务" : "等待图像"}</span>
          </div>
        )}
        {src && !failed && (
          <button
            ref={trigger}
            className="icon-button expand-image"
            aria-label={`放大${label}`}
            onClick={() => {
              const loaded = originalImage.current;
              if (!loaded || !loaded.naturalWidth) return;
              const canvas = document.createElement("canvas");
              canvas.width = loaded.naturalWidth;
              canvas.height = loaded.naturalHeight;
              const ctx = canvas.getContext("2d");
              ctx?.drawImage(loaded, 0, 0);
              if (overlaySrc) {
                const ov = new Image();
                ov.onload = () => {
                  ctx?.drawImage(ov, 0, 0, canvas.width, canvas.height);
                  setModalSource(canvas.toDataURL("image/png"));
                  setOpen(true);
                };
                ov.onerror = () => {
                  setModalSource(canvas.toDataURL("image/png"));
                  setOpen(true);
                };
                ov.src = overlaySrc;
                return;
              }
              setModalSource(canvas.toDataURL("image/png"));
              setOpen(true);
            }}
          >
            <Expand size={15} />
          </button>
        )}
      </div>
      {open && (
        <div className="modal-backdrop" onClick={close}>
          <section
            ref={modal}
            className="image-modal"
            role="dialog"
            aria-modal="true"
            aria-label={label}
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => {
              if (e.key === "Escape") close();
              if (e.key === "Tab") {
                const targets =
                  modal.current?.querySelectorAll<HTMLElement>(
                    "button, a[href]",
                  );
                if (!targets?.length) return;
                const first = targets[0],
                  last = targets[targets.length - 1];
                if (e.shiftKey && document.activeElement === first) {
                  e.preventDefault();
                  last.focus();
                } else if (!e.shiftKey && document.activeElement === last) {
                  e.preventDefault();
                  first.focus();
                }
              }
            }}
          >
            <div className="panel-heading">
              <h2>{label}</h2>
              <button
                autoFocus
                className="icon-button"
                aria-label="关闭图像"
                onClick={close}
              >
                <X />
              </button>
            </div>
            <img src={modalSource} alt={`${label}放大`} />
            <div className="image-modal-footer">
              <p>
                原始色彩 ·{" "}
                {dimensions
                  ? `${dimensions.width} × ${dimensions.height}`
                  : "按实际图像比例展示"}
              </p>
              <a
                className="button"
                href={modalSource}
                download={`${label}.png`}
              >
                <Download size={15} />
                保存当前显示图像
              </a>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
export function Metric({
  title,
  value,
  change,
  active,
  onClick,
  unit,
  description,
}: {
  title: string;
  value: string;
  change?: number;
  active?: boolean;
  onClick?: () => void;
  unit?: string;
  description?: string;
}) {
  return (
    <button
      className={`metric ${active ? "selected" : ""}`}
      onClick={onClick}
      aria-pressed={active}
      title={description}
    >
      <span className="metric-name">
        {title}
        <ArrowUpRight size={14} />
      </span>
      <strong>
        {value}
        <span className="metric-unit">{unit}</span>
      </strong>
      <small>
        {change === undefined ? (
          "等待当前测量"
        ) : (
          <>
            <span
              className={Math.abs(change) > 0.2 ? "text-warning" : "text-muted"}
            >
              {change >= 0 ? "+" : ""}
              {(change * 100).toFixed(1)}%
            </span>{" "}
            较参考基线
          </>
        )}
      </small>
    </button>
  );
}
const tooltip = {
  background: "#181e27",
  border: "1px solid rgba(226, 236, 248, 0.14)",
  borderRadius: 6,
  color: "#ecf1f7",
  fontSize: 12,
  boxShadow: "0 8px 24px rgba(0, 0, 0, 0.42)",
};
export function Trend({
  history,
  baseline,
  metric,
  selectFrame,
  selectedFrame,
}: {
  history: Frame[];
  baseline: Baseline | null;
  metric: string;
  selectFrame?: (frame: number) => void;
  selectedFrame?: number | null;
}) {
  const [scale, setScale] = useState("zero");
  const data = history.map((f) => ({
    frame: f.frame,
    created: stamp(f.created),
    value: f.rule_report.metrics.image_quality[metric],
    abnormal: f.rule_report.drift_detected
      ? f.rule_report.metrics.image_quality[metric]
      : null,
  }));
  const valid = data.filter((f) => Number.isFinite(f.value));
  const reference = baseline?.image_quality[metric];
  const unit = metricDetails[metric]?.unit ?? "相对量";
  const values = [
    ...valid.map((f) => f.value),
    ...(reference !== undefined && Number.isFinite(reference)
      ? [reference]
      : []),
  ];
  const low = Math.min(...values),
    high = Math.max(...values);
  const padding = Math.max((high - low) * 0.12, Math.abs(high) * 0.02, 0.1);
  if (!valid.length)
    return (
      <div className="chart-empty" role="status">
        暂无有效测量，采样后显示趋势。
      </div>
    );
  return (
    <div className="chart" aria-label="指标趋势图">
      <div className="chart-toolbar">
        <span
          className="muted small"
          title={metricDetails[metric]?.description}
        >
          {metrics[metric]} · {unit}
        </span>
        <label>
          纵轴
          <select
            aria-label="趋势纵轴范围"
            value={scale}
            onChange={(e) => setScale(e.target.value)}
          >
            <option value="zero">从零开始</option>
            <option value="local">局部变化</option>
          </select>
        </label>
      </div>
      <ResponsiveContainer width="100%" height={220}>
        <LineChart
          data={data.map((f) => ({
            ...f,
            value: Number.isFinite(f.value) ? f.value : null,
          }))}
          accessibilityLayer
          onClick={(e) => {
            if (e?.activeLabel !== undefined)
              selectFrame?.(Number(e.activeLabel));
          }}
          margin={{ top: 12, right: 12, left: -20, bottom: 0 }}
        >
          <CartesianGrid stroke="rgba(226, 236, 248, 0.06)" vertical={false} />
          <XAxis
            dataKey="frame"
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
            width={64}
            minTickGap={14}
            domain={
              scale === "zero"
                ? [0, Math.max(high + padding, 1)]
                : [Math.max(0, low - padding), high + padding]
            }
            tickFormatter={(value: number) =>
              Math.abs(value) >= 1000
                ? `${(value / 1000).toFixed(1)}k`
                : Number(value.toFixed(1)).toString()
            }
          />
          <Tooltip
            contentStyle={tooltip}
            labelFormatter={(v) => `采样帧 ${v}`}
            formatter={(value) =>
              typeof value === "number" ? `${value.toFixed(2)} ${unit}` : "—"
            }
          />
          {reference !== undefined && Number.isFinite(reference) && (
            <ReferenceLine
              ifOverflow="extendDomain"
              y={reference}
              stroke="#78a9ff"
              strokeDasharray="5 5"
            />
          )}
          {selectedFrame !== null && selectedFrame !== undefined && (
            <ReferenceLine
              x={selectedFrame}
              stroke="#ff8a3d"
              strokeDasharray="3 3"
            />
          )}
          <Line
            name="当前测量"
            type="linear"
            dataKey="value"
            stroke="#4cc9a4"
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
          <Line
            name="触发规则"
            dataKey="abnormal"
            stroke="none"
            dot={{ fill: "#f2747d", r: 4, strokeWidth: 0 }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
      <div className="chart-legend" aria-label="趋势图例">
        <span>
          <i className="current-line" />
          当前测量
        </span>
        <span>
          <i className="baseline-line" />
          基线参考
        </span>
        <span>
          <i className="abnormal-dot" />
          本帧触发规则（不限此指标）
        </span>
      </div>
      {scale === "local" && (
        <p className="muted small">
          局部纵轴放大变化；请结合数值判断，视觉幅度不代表异常程度。
        </p>
      )}
      {selectFrame && (
        <label className="chart-frame-picker">
          查看采样帧
          <select
            aria-label="查看趋势采样帧"
            value={selectedFrame ?? ""}
            onChange={(e) => selectFrame(Number(e.target.value))}
          >
            <option value="" disabled>
              选择帧查看测量与关联事件
            </option>
            {selectedFrame != null &&
              !valid.some((frame) => frame.frame === selectedFrame) && (
                <option value={selectedFrame}>
                  帧 {selectedFrame} · 当前窗口外
                </option>
              )}
            {valid
              .slice()
              .reverse()
              .map((f) => (
                <option key={f.frame} value={f.frame}>
                  帧 {f.frame} · {f.created} · {f.value.toFixed(2)}
                </option>
              ))}
          </select>
        </label>
      )}
    </div>
  );
}
export function Distribution({
  reference,
  current,
  metric,
}: {
  reference: Quality[];
  current: Quality[];
  metric: string;
}) {
  const a = reference.map((x) => x[metric]).filter(Number.isFinite),
    b = current.map((x) => x[metric]).filter(Number.isFinite);
  if (!a.length || !b.length)
    return (
      <div className="chart-empty" role="status">
        参考或当前窗口尚无有效样本。
      </div>
    );
  const low = Math.min(...a, ...b),
    high = Math.max(...a, ...b);
  const step = Math.max(high - low, 1) / 12;
  const bins = Array.from({ length: 12 }, (_, i) => ({
    name: (low + step * (i + 0.5)).toFixed(1),
    reference: 0,
    current: 0,
  }));
  for (const [values, key] of [
    [a, "reference"],
    [b, "current"],
  ] as const)
    for (const value of values)
      bins[Math.min(11, Math.floor((value - low) / step))][key] +=
        100 / values.length;
  return (
    <div className="chart">
      <div className="chart-toolbar muted small">
        基线 {a.length} 帧 · 当前窗口 {b.length} 帧 ·{" "}
        {metricDetails[metric]?.unit ?? "相对量"}
      </div>
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={bins}>
          <CartesianGrid stroke="rgba(226, 236, 248, 0.06)" vertical={false} />
          <XAxis
            dataKey="name"
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            unit="%"
            tick={{ fill: "#94a3b5", fontSize: 11 }}
            axisLine={false}
            tickLine={false}
            width={44}
          />
          <Tooltip
            contentStyle={tooltip}
            formatter={(value) =>
              typeof value === "number" ? `${value.toFixed(1)}%` : "—"
            }
          />
          <Bar
            name="基线样本 %"
            dataKey="reference"
            fill="#78a9ff"
            radius={[2, 2, 0, 0]}
          />
          <Bar
            name="当前窗口 %"
            dataKey="current"
            fill="#4cc9a4"
            radius={[2, 2, 0, 0]}
          />
        </BarChart>
      </ResponsiveContainer>
      <div className="chart-legend">
        <span>
          <i className="baseline-block" />
          基线样本比例
        </span>
        <span>
          <i className="current-block" />
          当前窗口比例
        </span>
      </div>
    </div>
  );
}
