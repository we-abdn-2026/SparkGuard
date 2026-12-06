export type SkeletonVariant = "monitor" | "review" | "table" | "cards";

export function PageSkeleton({
  variant = "cards",
  label = "正在加载工作区…",
}: {
  variant?: SkeletonVariant;
  label?: string;
}) {
  return (
    <div
      className={`skeleton-page skeleton-page-${variant}`}
      role="status"
      aria-live="polite"
      aria-label={label}
    >
      <div className="skeleton-heading">
        <div className="skeleton-block skeleton-title" />
        <div className="skeleton-block skeleton-pill" />
      </div>

      {variant === "monitor" && (
        <>
          <div className="skeleton-metrics">
            {Array.from({ length: 5 }).map((_, i) => (
              <div key={i} className="skeleton-card">
                <div className="skeleton-block skeleton-line short" />
                <div className="skeleton-block skeleton-kpi" />
                <div className="skeleton-block skeleton-line tiny" />
              </div>
            ))}
          </div>
          <div className="skeleton-split">
            <div className="skeleton-card skeleton-tall">
              <div className="skeleton-block skeleton-line medium" />
              <div className="skeleton-block skeleton-canvas" />
              <div className="skeleton-block skeleton-chart" />
            </div>
            <div className="skeleton-card skeleton-tall">
              <div className="skeleton-block skeleton-line medium" />
              <div className="skeleton-block skeleton-line full" />
              <div className="skeleton-block skeleton-line full" />
              <div className="skeleton-block skeleton-line short" />
            </div>
          </div>
        </>
      )}

      {variant === "review" && (
        <div className="skeleton-review">
          <div className="skeleton-card skeleton-tall">
            {Array.from({ length: 6 }).map((_, i) => (
              <div key={i} className="skeleton-list-row">
                <div className="skeleton-block skeleton-line medium" />
                <div className="skeleton-block skeleton-line short" />
              </div>
            ))}
          </div>
          <div className="skeleton-card skeleton-tall">
            <div className="skeleton-block skeleton-line medium" />
            <div className="skeleton-block skeleton-canvas" />
            <div className="skeleton-block skeleton-line full" />
            <div className="skeleton-block skeleton-line medium" />
          </div>
        </div>
      )}

      {variant === "table" && (
        <div className="skeleton-card">
          <div className="skeleton-toolbar">
            <div className="skeleton-block skeleton-input" />
            <div className="skeleton-block skeleton-input" />
          </div>
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="skeleton-table-row">
              <div className="skeleton-block skeleton-line medium" />
              <div className="skeleton-block skeleton-line short" />
              <div className="skeleton-block skeleton-line short" />
            </div>
          ))}
        </div>
      )}

      {variant === "cards" && (
        <div className="skeleton-cards-grid">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="skeleton-card">
              <div className="skeleton-block skeleton-line medium" />
              <div className="skeleton-block skeleton-line full" />
              <div className="skeleton-block skeleton-line full" />
              <div className="skeleton-block skeleton-line short" />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function InlineSkeleton({
  rows = 3,
  label = "正在加载数据…",
}: {
  rows?: number;
  label?: string;
}) {
  return (
    <div
      className="skeleton-inline"
      role="status"
      aria-live="polite"
      aria-label={label}
    >
      {Array.from({ length: rows }).map((_, i) => (
        <div
          key={i}
          className={`skeleton-block skeleton-line ${i === rows - 1 ? "short" : "full"}`}
        />
      ))}
    </div>
  );
}
