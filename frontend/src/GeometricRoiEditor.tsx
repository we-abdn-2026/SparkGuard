import {
  Check,
  Copy,
  Download,
  Pentagon,
  RefreshCw,
  Square,
  Trash2,
  Undo2,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { useApi } from "./ApiScope";
import { download } from "./api";
import { Badge } from "./components";

const FRAME_W = 640;
const FRAME_H = 480;
const MIN_SIDE = 32;
const MIN_POLY_AREA = 512;
const MAX_POLY_POINTS = 32;

type Point = [number, number];
type RectTuple = [number, number, number, number];

export type GeometricRoiSpec =
  | { kind: "rect"; rect: RectTuple }
  | { kind: "polygon"; polygon: Point[] };

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, Math.round(value)));
}

function polygonArea(points: Point[]): number {
  if (points.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < points.length; i += 1) {
    const [x1, y1] = points[i];
    const [x2, y2] = points[(i + 1) % points.length];
    sum += x1 * y2 - x2 * y1;
  }
  return Math.abs(sum) / 2;
}

export function GeometricRoiEditor({
  frameCount,
  hasBaseline,
}: {
  frameCount: number;
  hasBaseline: boolean;
}) {
  const { apiUrl } = useApi();
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [kind, setKind] = useState<"rect" | "polygon">("rect");
  const [rect, setRect] = useState<RectTuple>([96, 72, 448, 336]);
  const [polygon, setPolygon] = useState<Point[]>([
    [120, 90],
    [520, 90],
    [540, 390],
    [100, 390],
  ]);
  const [closed, setClosed] = useState(true);
  const [dragOrigin, setDragOrigin] = useState<Point | null>(null);
  const [dragVertex, setDragVertex] = useState<number | null>(null);
  const [imageTick, setImageTick] = useState(0);
  const [imageError, setImageError] = useState(false);
  const [copied, setCopied] = useState(false);

  const imageSrc = apiUrl(
    `/api/images/${frameCount > 0 ? "current" : "baseline"}?t=${frameCount}-${imageTick}`,
  );

  const toFramePoint = (
    event: React.PointerEvent<SVGSVGElement>,
  ): Point | null => {
    const svg = svgRef.current;
    if (!svg) return null;
    const box = svg.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return null;
    const x = clamp(
      ((event.clientX - box.left) / box.width) * FRAME_W,
      0,
      FRAME_W,
    );
    const y = clamp(
      ((event.clientY - box.top) / box.height) * FRAME_H,
      0,
      FRAME_H,
    );
    return [x, y];
  };

  const validation = useMemo(() => {
    if (kind === "rect") {
      const [x, y, w, h] = rect;
      if (
        x < 0 ||
        y < 0 ||
        w < MIN_SIDE ||
        h < MIN_SIDE ||
        x + w > FRAME_W ||
        y + h > FRAME_H
      ) {
        return {
          valid: false,
          error: "矩形 ROI 须位于 640×480 边界内且宽高不小于 32 px。",
          area: w * h,
          bbox: rect,
        };
      }
      return { valid: true, error: "", area: w * h, bbox: rect };
    }
    if (!closed || polygon.length < 3) {
      return {
        valid: false,
        error: "请在画布上依次点选至少 3 个顶点并闭合多边形。",
        area: 0,
        bbox: null,
      };
    }
    if (polygon.length > MAX_POLY_POINTS) {
      return {
        valid: false,
        error: `多边形顶点数不能超过 ${MAX_POLY_POINTS} 个。`,
        area: 0,
        bbox: null,
      };
    }
    const xs = polygon.map((p) => p[0]);
    const ys = polygon.map((p) => p[1]);
    const x0 = Math.min(...xs);
    const x1 = Math.max(...xs);
    const y0 = Math.min(...ys);
    const y1 = Math.max(...ys);
    const area = Math.round(polygonArea(polygon));
    const bbox: RectTuple = [x0, y0, x1 - x0, y1 - y0];
    if (x1 - x0 < MIN_SIDE || y1 - y0 < MIN_SIDE) {
      return {
        valid: false,
        error: "多边形外接包络需至少 32×32 px。",
        area,
        bbox,
      };
    }
    if (area < MIN_POLY_AREA) {
      return {
        valid: false,
        error: "多边形有效面积需至少 512 px²。",
        area,
        bbox,
      };
    }
    return { valid: true, error: "", area, bbox };
  }, [kind, rect, polygon, closed]);

  const spec: GeometricRoiSpec | null = validation.valid
    ? kind === "rect"
      ? { kind: "rect", rect }
      : { kind: "polygon", polygon }
    : null;

  const specJson = useMemo(
    () => (spec ? JSON.stringify(spec, null, 2) : ""),
    [spec],
  );

  const coveragePct = ((validation.area / (FRAME_W * FRAME_H)) * 100).toFixed(
    1,
  );

  const onPointerDown = (event: React.PointerEvent<SVGSVGElement>) => {
    const pt = toFramePoint(event);
    if (!pt) return;
    if (kind === "rect") {
      event.currentTarget.setPointerCapture(event.pointerId);
      setDragOrigin(pt);
      setRect([pt[0], pt[1], MIN_SIDE, MIN_SIDE]);
      return;
    }
    if (closed) {
      const hitIndex = polygon.findIndex(
        ([px, py]) => Math.hypot(px - pt[0], py - pt[1]) <= 14,
      );
      if (hitIndex >= 0) {
        event.currentTarget.setPointerCapture(event.pointerId);
        setDragVertex(hitIndex);
      }
      return;
    }
    if (polygon.length >= 3) {
      const [fx, fy] = polygon[0];
      if (Math.hypot(fx - pt[0], fy - pt[1]) <= 16) {
        setClosed(true);
        return;
      }
    }
    if (polygon.length < MAX_POLY_POINTS) {
      setPolygon((prev) => [...prev, pt]);
    }
  };

  const onPointerMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const pt = toFramePoint(event);
    if (!pt) return;
    if (kind === "rect" && dragOrigin) {
      const x0 = Math.min(dragOrigin[0], pt[0]);
      const y0 = Math.min(dragOrigin[1], pt[1]);
      const x1 = Math.max(dragOrigin[0], pt[0]);
      const y1 = Math.max(dragOrigin[1], pt[1]);
      const w = Math.max(MIN_SIDE, Math.min(FRAME_W - x0, x1 - x0));
      const h = Math.max(MIN_SIDE, Math.min(FRAME_H - y0, y1 - y0));
      setRect([Math.min(x0, FRAME_W - w), Math.min(y0, FRAME_H - h), w, h]);
    } else if (kind === "polygon" && dragVertex !== null) {
      setPolygon((prev) =>
        prev.map((item, idx) => (idx === dragVertex ? pt : item)),
      );
    }
  };

  const onPointerUp = (event: React.PointerEvent<SVGSVGElement>) => {
    if (dragOrigin) {
      setDragOrigin(null);
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
    if (dragVertex !== null) {
      setDragVertex(null);
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
  };

  const updateRectField = (index: 0 | 1 | 2 | 3, raw: string) => {
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) return;
    setRect((prev) => {
      const next: RectTuple = [...prev] as RectTuple;
      next[index] = Math.round(parsed);
      return next;
    });
  };

  const copyJson = async () => {
    if (!specJson) return;
    try {
      await navigator.clipboard.writeText(specJson);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  return (
    <div className="roi-editor">
      <div className="roi-editor-toolbar">
        <div className="segmented" role="group" aria-label="几何 ROI 形状模式">
          <button
            type="button"
            className={kind === "rect" ? "active" : ""}
            aria-pressed={kind === "rect"}
            onClick={() => setKind("rect")}
          >
            <Square size={14} />
            矩形 ROI
          </button>
          <button
            type="button"
            className={kind === "polygon" ? "active" : ""}
            aria-pressed={kind === "polygon"}
            onClick={() => setKind("polygon")}
          >
            <Pentagon size={14} />
            多边形 ROI
          </button>
        </div>
        <div className="actions">
          {kind === "polygon" && (
            <>
              {closed ? (
                <button
                  type="button"
                  onClick={() => {
                    setPolygon([]);
                    setClosed(false);
                  }}
                >
                  <Trash2 size={14} />
                  重新绘制
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={polygon.length < 3}
                    onClick={() => setClosed(true)}
                  >
                    闭合多边形
                  </button>
                  <button
                    type="button"
                    disabled={polygon.length === 0}
                    onClick={() => setPolygon((prev) => prev.slice(0, -1))}
                  >
                    <Undo2 size={14} />
                    撤销顶点
                  </button>
                </>
              )}
            </>
          )}
          <button
            type="button"
            onClick={() => {
              setImageError(false);
              setImageTick((v) => v + 1);
            }}
          >
            <RefreshCw size={14} />
            刷新底图
          </button>
        </div>
      </div>

      <div className="roi-canvas-wrap">
        {(frameCount > 0 || hasBaseline) && !imageError ? (
          <img
            src={imageSrc}
            alt="640×480 原生几何 ROI 绘制底图"
            className="roi-canvas-img"
            onError={() => setImageError(true)}
            draggable={false}
          />
        ) : (
          <div className="roi-canvas-placeholder">
            <span>640 × 480 坐标系（采集一帧或建立基线后显示实景底图）</span>
          </div>
        )}
        <svg
          ref={svgRef}
          className="roi-canvas-svg"
          viewBox={`0 0 ${FRAME_W} ${FRAME_H}`}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          role="application"
          aria-label="640×480 几何 ROI 绘制画布"
        >
          <defs>
            <pattern
              id="roi-grid"
              width="64"
              height="64"
              patternUnits="userSpaceOnUse"
            >
              <path
                d="M 64 0 L 0 0 0 64"
                fill="none"
                stroke="rgba(255,255,255,0.08)"
                strokeWidth="1"
              />
            </pattern>
          </defs>
          <rect width={FRAME_W} height={FRAME_H} fill="url(#roi-grid)" />

          {kind === "rect" && (
            <g>
              <rect
                x={rect[0]}
                y={rect[1]}
                width={Math.max(0, rect[2])}
                height={Math.max(0, rect[3])}
                fill="rgba(255, 138, 61, 0.18)"
                stroke="#FF8A3D"
                strokeWidth="2.5"
                strokeDasharray="6 4"
              />
              <text
                x={Math.min(FRAME_W - 140, rect[0] + 8)}
                y={Math.max(22, rect[1] + 20)}
                fill="#FF8A3D"
                fontSize="14"
                fontFamily="monospace"
              >
                {rect[2]}×{rect[3]} px
              </text>
            </g>
          )}

          {kind === "polygon" && polygon.length > 0 && (
            <g>
              {closed ? (
                <polygon
                  points={polygon.map(([x, y]) => `${x},${y}`).join(" ")}
                  fill="rgba(255, 138, 61, 0.2)"
                  stroke="#FF8A3D"
                  strokeWidth="2.5"
                />
              ) : (
                <polyline
                  points={polygon.map(([x, y]) => `${x},${y}`).join(" ")}
                  fill="none"
                  stroke="#FF8A3D"
                  strokeWidth="2.5"
                  strokeDasharray="6 4"
                />
              )}
              {polygon.map(([px, py], idx) => (
                <circle
                  key={`${idx}-${px}-${py}`}
                  cx={px}
                  cy={py}
                  r={idx === 0 && !closed ? 7 : 5.5}
                  fill={idx === 0 && !closed ? "#4CC9A4" : "#FF8A3D"}
                  stroke="#121416"
                  strokeWidth="2"
                />
              ))}
            </g>
          )}
        </svg>
      </div>

      <div className="roi-meta-bar">
        <Badge tone={validation.valid ? "green" : "orange"}>
          {validation.valid ? "ROI 合法 · 可用于 v4 配方" : "ROI 未就绪"}
        </Badge>
        <span className="muted small">
          {kind === "rect"
            ? `rect = [${rect.join(", ")}] · 覆盖 ${coveragePct}%`
            : `顶点 ${polygon.length}/${MAX_POLY_POINTS} · 面积 ${validation.area} px²（${coveragePct}%）`}
        </span>
      </div>

      {kind === "rect" && (
        <div className="roi-rect-inputs">
          <label>
            X
            <input
              type="number"
              min={0}
              max={FRAME_W - MIN_SIDE}
              value={rect[0]}
              onChange={(e) => updateRectField(0, e.target.value)}
            />
          </label>
          <label>
            Y
            <input
              type="number"
              min={0}
              max={FRAME_H - MIN_SIDE}
              value={rect[1]}
              onChange={(e) => updateRectField(1, e.target.value)}
            />
          </label>
          <label>
            宽度 W
            <input
              type="number"
              min={MIN_SIDE}
              max={FRAME_W}
              value={rect[2]}
              onChange={(e) => updateRectField(2, e.target.value)}
            />
          </label>
          <label>
            高度 H
            <input
              type="number"
              min={MIN_SIDE}
              max={FRAME_H}
              value={rect[3]}
              onChange={(e) => updateRectField(3, e.target.value)}
            />
          </label>
        </div>
      )}

      {kind === "polygon" && (
        <p className="muted small">
          {closed
            ? "已闭合：可拖动任意橙色顶点微调轮廓，或点击“重新绘制”重新选点。"
            : "在画布上依次点击添加顶点（3–32 个），点击绿色起点或“闭合多边形”完成。"}
        </p>
      )}

      {validation.error && (
        <p className="notice danger" role="alert">
          {validation.error}
        </p>
      )}

      {spec && (
        <div className="roi-export-box">
          <pre className="roi-json">{specJson}</pre>
          <div className="actions">
            <button type="button" onClick={() => void copyJson()}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
              {copied ? "已复制 JSON" : "复制 GeometricRoiSpec"}
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => download("roi-spec.json", spec)}
            >
              <Download size={14} />
              导出 roi-spec.json
            </button>
          </div>
          <p className="muted small">
            导出文件完全符合 <code>stratified-shrinkage-padim-v1</code>（v4{" "}
            <code>roi_crop</code> / <code>aligned_roi_crop</code>）原生 640×480
            几何裁剪与坐标逆映射协议。
          </p>
        </div>
      )}
    </div>
  );
}
