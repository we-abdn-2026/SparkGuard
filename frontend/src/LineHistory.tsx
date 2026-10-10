import { useEffect, useState } from "react";
import { api } from "./api";

type Command = {
  id: string;
  created: number;
  session: string;
  result: string;
  error: string;
  command: {
    action: string;
    reason: string;
    actor?: string;
    measurement?: { frame: number; baseline_generation: number } | null;
  };
  feedback: { acknowledged?: boolean; state?: string } | null;
  confirmation: { note: string; actor: string; state: string } | null;
};
export function LineHistory({ revision }: { revision: string }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Command[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setBusy(true);
    void api<{ items: Command[]; next_cursor: number | null }>(
      "/line-control/history?limit=10",
      "GET",
      undefined,
      controller.signal,
    )
      .then((result) => {
        setItems(result.items);
        setCursor(result.next_cursor);
        setError("");
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort();
  }, [open, revision]);
  return (
    <details
      className="line-command-history"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>命令与反馈历史</summary>
      <p className="muted small">
        包含当前工位各会话的软件模拟命令；人工确认保留原始未确认反馈。
      </p>
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {busy && <p role="status">正在读取控制记录…</p>}
      {!busy && !items.length && <p className="muted">尚无模拟控制命令。</p>}
      <div className="remote-audit-list">
        {items.map((item) => (
          <article key={item.id}>
            <div>
              <strong>
                {item.command.action === "stop" ? "模拟停线" : "人工复位"}
              </strong>
              <span>
                {item.result === "succeeded"
                  ? "模拟反馈已确认"
                  : item.result === "pending"
                    ? "等待反馈"
                    : "原始结果未确认"}
              </span>
            </div>
            <time>
              {new Date(item.created * 1000).toLocaleString()} ·{" "}
              {item.command.actor ?? "历史操作"}
            </time>
            <p>
              {item.command.reason === "automatic_rule"
                ? "连续规则触发"
                : item.command.reason === "operator_test"
                  ? "人工测试"
                  : item.command.reason}
            </p>
            {item.command.measurement && (
              <span>
                测量帧 {item.command.measurement.frame} · 基线版本{" "}
                {item.command.measurement.baseline_generation}
              </span>
            )}
            {item.error && <p className="notice small">{item.error}</p>}
            {item.confirmation && (
              <p>
                人工确认
                {item.confirmation.state === "stopped" ? "停线" : "运行"}：
                {item.confirmation.note} · {item.confirmation.actor}
              </p>
            )}
            <details>
              <summary>记录身份</summary>
              <code>{item.id}</code>
              <p className="muted small">会话 {item.session}</p>
            </details>
          </article>
        ))}
      </div>
      {cursor && (
        <button
          disabled={busy}
          onClick={() => {
            setBusy(true);
            void api<{ items: Command[]; next_cursor: number | null }>(
              `/line-control/history?limit=10&before=${cursor}`,
            )
              .then((result) => {
                setItems((old) => [...old, ...result.items]);
                setCursor(result.next_cursor);
                setError("");
              })
              .catch((e) => setError(e.message))
              .finally(() => setBusy(false));
          }}
        >
          加载更早命令
        </button>
      )}
    </details>
  );
}
