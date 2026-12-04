import { useAccess } from "./AccessContext";
import { useEffect, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { LineHistory } from "./LineHistory";
import { Panel, Badge } from "./components";
import type { State } from "./types";
import type { Act } from "./MonitorPage";

const ruleNames = {
  optical: "光学变化",
  illumination: "光照变化",
  mechanical: "位置变化",
  product: "检测结果变化",
};
export function LineControlPanel({ state, act }: { state: State; act: Act }) {
  const control = state.line_control;
  const { can } = useAccess();
  const [enabled, setEnabled] = useState(false);
  const [count, setCount] = useState(3);
  const [rules, setRules] = useState<string[]>(["optical"]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [scenario, setScenario] = useState("normal");
  const [delay, setDelay] = useState(1);
  const [timeout, setTimeout] = useState(2);
  const [confirmed, setConfirmed] = useState("stopped");
  useEffect(() => {
    if (!control || dirty) return;
    setEnabled(control.policy.enabled);
    setCount(control.policy.consecutive_frames);
    setRules(control.policy.rule_types);
  }, [
    control?.policy.enabled,
    control?.policy.consecutive_frames,
    control?.policy.rule_types.join(","),
    dirty,
  ]);
  useEffect(() => {
    if (!control?.simulation) return;
    setScenario(control.simulation.scenario);
    setDelay(control.simulation.delay_seconds);
    setTimeout(control.simulation.timeout_seconds);
  }, [
    control?.simulation.scenario,
    control?.simulation.delay_seconds,
    control?.simulation.timeout_seconds,
  ]);
  if (!control) return null;
  const run = async (path: string, body?: unknown) => {
    setBusy(true);
    try {
      const ok = await act(path, body);
      if (ok) {
        setDirty(false);
        setNote("");
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <Panel title="模拟产线控制" action={<ShieldCheck size={19} />}>
      <div className="line-control-body">
        <div className="line-control-summary">
          <Badge tone={control.state === "running" ? "green" : "orange"}>
            {control.state === "running"
              ? "模拟运行中"
              : control.state === "stopped"
                ? "模拟已停线"
                : control.state === "pending"
                  ? "命令待反馈"
                  : "执行结果待确认"}
          </Badge>
          <p className="muted small">
            仅运行软件模拟，不连接 PLC。采集继续留证，停线不会自动复位。
          </p>
          <dl className="fact-list">
            <div>
              <dt>自动触发</dt>
              <dd>{control.policy.enabled ? "已启用" : "已关闭"}</dd>
            </div>
            <div>
              <dt>连续有效触发</dt>
              <dd>
                {control.streak} / {control.policy.consecutive_frames} 帧
              </dd>
            </div>
          </dl>
          <p className="muted small" role="status">
            {control.reason}
          </p>
          {control.error && (
            <p className="notice small" role="alert">
              {control.error}
            </p>
          )}
        </div>
        <div className="line-control-actions">
          <details>
            <summary>自动停线规则</summary>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void run("/line-control/policy", {
                  enabled,
                  consecutive_frames: count,
                  rule_types: rules,
                });
              }}
            >
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={enabled}
                  disabled={
                    !can("line_control", "line_policy") ||
                    busy ||
                    (control.state !== "running" && !enabled)
                  }
                  onChange={(event) => {
                    setEnabled(event.target.checked);
                    setDirty(true);
                  }}
                />
                启用模拟自动停线
              </label>
              <label>
                连续触发帧数
                <input
                  disabled={!can("line_control", "line_policy")}
                  type="number"
                  min={1}
                  max={30}
                  value={count}
                  onChange={(event) => {
                    setCount(Number(event.target.value));
                    setDirty(true);
                  }}
                />
              </label>
              <fieldset>
                <legend>触发规则</legend>
                {Object.entries(ruleNames).map(([id, name]) => (
                  <label className="check-label" key={id}>
                    <input
                      disabled={!can("line_control", "line_policy")}
                      type="checkbox"
                      checked={rules.includes(id)}
                      onChange={(event) => {
                        setRules((current) =>
                          event.target.checked
                            ? [...current, id]
                            : current.filter((value) => value !== id),
                        );
                        setDirty(true);
                      }}
                    />
                    {name}
                  </label>
                ))}
              </fieldset>
              <p className="muted small">
                预热、检测不可用及采集失败不计数。变更基线或会话重新计数；重启后须重新启用。
              </p>
              <button
                type="submit"
                disabled={
                  !can("line_control", "line_policy") ||
                  busy ||
                  !rules.length ||
                  !dirty
                }
              >
                保存模拟规则
              </button>
            </form>
          </details>
          {control.state === "running" ? (
            <button
              disabled={!can("line_control", "line_stop") || busy}
              onClick={() => void run("/line-control/stop")}
            >
              测试模拟停线
            </button>
          ) : (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void run("/line-control/reset", { note });
              }}
            >
              <label>
                人工复位说明
                <textarea
                  disabled={!can("line_control", "line_reset")}
                  value={note}
                  maxLength={2000}
                  required
                  onChange={(event) => setNote(event.target.value)}
                  placeholder="确认模拟状态和复位原因"
                />
              </label>
              <button
                disabled={
                  !can("line_control", "line_reset") ||
                  busy ||
                  !note.trim() ||
                  control.state === "pending"
                }
              >
                人工复位模拟产线
              </button>
            </form>
          )}
          {control.state === "unknown" && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run("/line-control/confirm", { state: confirmed, note });
              }}
            >
              <label>
                人工确认模拟状态
                <select
                  disabled={!can("line_control", "line_confirm")}
                  aria-label="人工确认模拟状态"
                  value={confirmed}
                  onChange={(e) => setConfirmed(e.target.value)}
                >
                  <option value="stopped">模拟已停线</option>
                  <option value="running">模拟运行中</option>
                </select>
              </label>
              <p className="muted small">
                确认使用上方说明，不发送新的执行命令。原始失败反馈继续保留，自动触发保持关闭。
              </p>
              <button
                disabled={
                  !can("line_control", "line_confirm") ||
                  busy ||
                  note.trim().length < 3
                }
              >
                记录人工状态确认
              </button>
            </form>
          )}
          <details
            className="demo-drawer"
            open={control.simulation.scenario !== "normal"}
          >
            <summary>
              模拟反馈场景 <Badge tone="orange">演练</Badge>
              <span>
                {control.simulation.scenario === "normal"
                  ? "正常反馈，按需展开"
                  : "已启用模拟故障"}
              </span>
            </summary>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run("/line-control/simulation", {
                  scenario,
                  delay_seconds: delay,
                  timeout_seconds: timeout,
                });
              }}
            >
              <label>
                反馈场景
                <select
                  aria-label="反馈场景"
                  disabled={
                    !can("line_control", "line_simulation") ||
                    busy ||
                    control.state === "pending"
                  }
                  value={scenario}
                  onChange={(e) => setScenario(e.target.value)}
                >
                  <option value="normal">正常确认</option>
                  <option value="delayed">延迟确认</option>
                  <option value="rejected">拒绝执行</option>
                  <option value="timeout">反馈超时</option>
                  <option value="disconnected">连接断开</option>
                </select>
              </label>
              <div className="fleet-form-grid">
                <label>
                  模拟延迟（秒）
                  <input
                    disabled={!can("line_control", "line_simulation")}
                    type="number"
                    min={0.1}
                    max={5}
                    step={0.1}
                    value={delay}
                    onChange={(e) => setDelay(Number(e.target.value))}
                  />
                </label>
                <label>
                  等待反馈上限（秒）
                  <input
                    disabled={!can("line_control", "line_simulation")}
                    type="number"
                    min={0.1}
                    max={5}
                    step={0.1}
                    value={timeout}
                    onChange={(e) => setTimeout(Number(e.target.value))}
                  />
                </label>
              </div>
              <p className="muted small">
                仅模拟执行反馈。延迟期间采集继续；超过等待上限或未取得确认，结果保持待核对。重启恢复正常模拟场景，自动触发仍关闭。
              </p>
              <button
                disabled={
                  !can("line_control", "line_simulation") ||
                  busy ||
                  control.state === "pending"
                }
              >
                保存模拟反馈场景
              </button>
            </form>
          </details>

          {control.last_command && (
            <details>
              <summary>最近命令与反馈</summary>
              <dl className="fact-list">
                <div>
                  <dt>动作</dt>
                  <dd>
                    {control.last_command.action === "stop"
                      ? "模拟停线"
                      : "人工复位"}
                  </dd>
                </div>
                <div>
                  <dt>原因</dt>
                  <dd>
                    {control.last_command.reason === "automatic_rule"
                      ? "连续规则触发"
                      : control.last_command.reason === "operator_test"
                        ? "人工测试"
                        : control.last_command.reason}
                  </dd>
                </div>
                <div>
                  <dt>反馈</dt>
                  <dd>
                    {control.state !== "unknown" &&
                    control.last_feedback?.acknowledged
                      ? "模拟确认"
                      : "未确认"}
                  </dd>
                </div>
              </dl>
              <p className="muted small">
                命令、引用测量与执行反馈保留在所选工位的会话证据中。
              </p>
            </details>
          )}
        </div>
        <div className="line-history-wide">
          {" "}
          <LineHistory
            revision={`${control.last_command?.id}:${control.state}:${control.reason}`}
          />
        </div>
      </div>
    </Panel>
  );
}
