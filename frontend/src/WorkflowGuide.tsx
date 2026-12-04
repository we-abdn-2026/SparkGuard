import { ArrowRight, CheckCircle2, Compass, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { useApi } from "./ApiScope";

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
  const { api } = useApi();

  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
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
      action={<Compass size={19} />}
      className="workflow-panel"
    >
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
    </Panel>
  );
}
