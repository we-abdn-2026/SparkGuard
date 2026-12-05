import type { ReactNode } from "react";
import { useState } from "react";
import { ImageView } from "./components";
import type { SpatialCluster } from "./types";

export function ImageCompare({
  images,
  identity,
  extraTools,
}: {
  images: {
    label: string;
    src?: string | null;
    overlaySrc?: string | null;
    clusters?: SpatialCluster[];
    meta?: string;
  }[];
  identity: string;
  extraTools?: ReactNode;
}) {
  const [transform, setTransform] = useState({
    identity,
    zoom: 1,
    x: 50,
    y: 50,
  });
  const view =
    transform.identity === identity
      ? transform
      : { identity, zoom: 1, x: 50, y: 50 };
  return (
    <div className="image-comparison">
      <div className="comparison-tools">
        <label>
          同步缩放{" "}
          <input
            aria-label="同步缩放"
            type="range"
            min="1"
            max="4"
            step="0.25"
            value={view.zoom}
            onChange={(e) =>
              setTransform({ ...view, zoom: Number(e.target.value) })
            }
          />
        </label>
        <span>{view.zoom.toFixed(2)}×</span>
        <button
          type="button"
          onClick={() => setTransform({ identity, zoom: 1, x: 50, y: 50 })}
        >
          重置对照
        </button>
        {extraTools}
      </div>
      <div className="image-grid">
        {images.map((image) => (
          <div
            key={image.label}
            className={view.zoom > 1 ? "zoomed" : ""}
            tabIndex={0}
            role="group"
            aria-label={`${image.label}位置对照，放大后使用方向键移动`}
            onKeyDown={(e) => {
              const keys: Record<string, [number, number]> = {
                ArrowLeft: [-5, 0],
                ArrowRight: [5, 0],
                ArrowUp: [0, -5],
                ArrowDown: [0, 5],
              };
              if (keys[e.key] && view.zoom > 1) {
                e.preventDefault();
                setTransform({
                  ...view,
                  x: Math.min(100, Math.max(0, view.x + keys[e.key][0])),
                  y: Math.min(100, Math.max(0, view.y + keys[e.key][1])),
                });
              }
            }}
            onPointerDown={(e) => {
              if (view.zoom > 1 && e.pointerType !== "mouse")
                e.currentTarget.setPointerCapture(e.pointerId);
            }}
            onPointerMove={(e) => {
              if (view.zoom === 1) return;
              if (e.pointerType !== "mouse" && !e.buttons) return;
              const viewport = e.currentTarget.querySelector(".image-viewport");
              if (!viewport) return;
              const bounds = viewport.getBoundingClientRect();
              setTransform({
                ...view,
                x: Math.min(
                  100,
                  Math.max(0, (100 * (e.clientX - bounds.left)) / bounds.width),
                ),
                y: Math.min(
                  100,
                  Math.max(0, (100 * (e.clientY - bounds.top)) / bounds.height),
                ),
              });
            }}
          >
            <ImageView
              {...image}
              transform={{ zoom: view.zoom, x: view.x, y: view.y }}
            />
          </div>
        ))}
      </div>
    </div>
  );
}
