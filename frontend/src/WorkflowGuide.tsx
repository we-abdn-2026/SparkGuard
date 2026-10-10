import { useEffect, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  Circle,
  Compass,
  RefreshCw,
} from "lucide-react";
import { api } from "./api";
import { Badge, Panel } from "./components";
import type { State } from "./types";

interface Workflow {
  session: string;
  observed_at: number;
  steps: {
    id: string;
    title: string;
    page: string;
    status: string;
    detail: string;
  }[];
  next_step: string;
}
const labels: Record<string, string> = {
  ready: "已具备",
  needed: "待操作",
  blocked: "需处理",
  active: "进行中",
  available: "可操作",
  optional: "可选",
};
export function WorkflowGuide({
  state,
  navigate,
}: {
  state: State;
  navigate: (page: string) => void;
}) {
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [demoConfirmed, setDemoConfirmed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api<Workflow>("/workflow", "GET", undefined, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setWorkflow(data);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [
    state.session,
    state.event_revision,
    state.baseline_generation,
    state.source,
    state.running,
    state.model.connected,
    state.model.error,
    retry,
  ]);
  const current = workflow?.session === state.session ? workflow : null;
  return (
    <Panel
      title="操作引导"
      eyebrow="从准备到留证"
      action={<Compass size={19} />}
      className="workflow-panel"
    >
      <p className="muted">
        按当前工作台状态提示下一步。已具备表示工程条件或记录存在，不代表检测与原因判断正确。
      </p>
      {error && (
        <div className="notice danger" role="alert">
          读取操作引导失败：{error}
          <button onClick={() => setRetry(retry + 1)}>
            <RefreshCw size={14} />
            重试引导
          </button>
        </div>
      )}
      {!current && !error && <p role="status">正在读取操作状态…</p>}
      {current && (
        <ol className="workflow-steps" aria-label="完整操作流程">
          {current.steps.map((step, index) => (
            <li
              key={step.id}
              className={step.id === current.next_step ? "next-step" : ""}
            >
              <span className="workflow-number">
                {step.status === "ready" ? (
                  <CheckCircle2 size={19} />
                ) : (
                  index + 1
                )}
              </span>
              <div>
                <strong>{step.title}</strong>
                <p>{step.detail}</p>
              </div>
              <Badge
                tone={
                  step.status === "ready"
                    ? "green"
                    : step.status === "blocked"
                      ? "red"
                      : ""
                }
              >
                {labels[step.status] ?? step.status}
              </Badge>
              <button
                onClick={() => navigate(step.page)}
                aria-label={`前往${step.title}`}
              >
                <ArrowRight size={15} />
                <span>前往</span>
              </button>
            </li>
          ))}
        </ol>
      )}
      <details className="workflow-demo">
        <summary>
          <Circle size={14} />
          合成演示与独立工作空间
        </summary>
        <p className="muted">
          日常数据库不会被清空。需要独立演示时，按启动说明选择新数据库和空闲端口。本页面仅提示，不启动其他服务。
        </p>
        <label className="check-label">
          <input
            type="checkbox"
            checked={demoConfirmed}
            onChange={(e) => setDemoConfirmed(e.target.checked)}
          />
          确认当前仅演示软件变化，不作为真实工位证据
        </label>
        {demoConfirmed && (
          <p>
            在“扰动演示”选择失焦或光照衰减 → 采样留存事件 → 查看规则事实 →
            可选模型复核 → 保存人工记录 →
            导出会话。恢复条件后继续采样，查看连续恢复记录。
          </p>
        )}
      </details>
    </Panel>
  );
}
