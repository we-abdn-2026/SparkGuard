import type { ReactNode } from "react";
import { Badge } from "./components";
import type { State } from "./types";
import { sourceLabels } from "./types";

export function RuntimeBoundary({
  state,
  children,
}: {
  state: State;
  children?: ReactNode;
}) {
  return (
    <div className="runtime-boundary">
      <div className="runtime-badges" aria-label="运行边界">
        <Badge>
          {state.source === "synthetic"
            ? "合成源"
            : (sourceLabels[state.source] ?? state.source)}
        </Badge>
        <Badge>停线仅软件模拟</Badge>
        <Badge>仅文本指标复核</Badge>
      </div>
      <details>
        <summary>运行与验收边界</summary>
        <p>
          旁路观察，人工决策。模型输入为结构化文本指标，模型假设不能替代现场核验。
          产线控制仅软件模拟，尚未接入实际 PLC，实际处置仍需人工核验。
        </p>
        {state.source === "synthetic" && (
          <p>
            合成演示不提供真实缺陷标签，检测结果仅用于演示，不代表产线验证。
          </p>
        )}
        {children}
      </details>
    </div>
  );
}
