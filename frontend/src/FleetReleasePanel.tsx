import { useEffect, useState } from "react";
import { GitBranch, RefreshCw } from "lucide-react";
import { control, type Station } from "./FleetPage";

const modelTitle = (name: string) =>
  (
    ({
      "spark-drift:1.7b-q4": "Spark 1.7B Q4",
      "spark-drift:4b-q4": "Spark 4B Q4",
    }) as Record<string, string>
  )[name] ?? name;
type Plan = {
  id: string;
  name: string;
  kind: string;
  target: string;
  pilot: string;
  stations: string[];
  batch_size: number;
  status: string;
  message: string;
  checks: Record<string, { previous: string | null }>;
  stages: {
    kind: string;
    stations: string[];
    jobs: string[];
    statuses?: string[];
  }[];
  approvals?: { note: string; actor: string; created: number }[];
};
const labels: Record<string, string> = {
  prepared: "预检通过 · 尚未发送",
  pilot_running: "试运行任务进行中",
  awaiting_pilot: "等待人工确认试运行",
  ready: "可显式推进下一批",
  batch_running: "本批次任务进行中",
  paused: "已暂停 · 需核对",
  complete: "发布任务完成",
  rollback_running: "回退任务进行中",
  rolled_back: "回退任务完成",
  dispatching: "提交结果待确认",
};
export function FleetReleasePanel({ stations }: { stations: Station[] }) {
  const [plans, setPlans] = useState<Plan[]>([]),
    [selected, setSelected] = useState<string[]>([]);
  const [name, setName] = useState(""),
    [kind, setKind] = useState("language"),
    [target, setTarget] = useState("spark-drift:4b-q4"),
    [pilot, setPilot] = useState(""),
    [batch, setBatch] = useState(1);
  const [assets, setAssets] = useState<{ id: string; name: string }[]>([]),
    [notes, setNotes] = useState<Record<string, string>>({});
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(""),
    [cursor, setCursor] = useState<number | null>(null);
  const refresh = async () => {
    const result = await control<{ items: Plan[]; next_cursor: number | null }>(
      "fleet/releases",
    );
    setPlans((old) => [
      ...result.items,
      ...old.filter((o) => !result.items.some((p) => p.id === o.id)),
    ]);
    setCursor(result.next_cursor);
  };
  useEffect(() => {
    void Promise.all([
      refresh(),
      control<{ assets: typeof assets }>("fleet/assets").then((v) =>
        setAssets(v.assets),
      ),
    ]).catch((e) => setError(e.message));
  }, []);
  const run = async (action: string, body?: unknown) => {
    setBusy(action);
    setError("");
    try {
      await control(`fleet/releases${action ? "/" + action : ""}`, body ?? {});
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  return (
    <section className="panel">
      <div className="panel-heading">
        <h2>模型分批发布</h2>
        <GitBranch size={20} />
      </div>
      <p className="muted">
        预检后先在一个工位试运行，人工确认后逐批明确推进。接口接受不代表完成，失败或未知反馈暂停，不自动重试。语言模型执行真实推理切换门；视觉配方只登记，启用仍在原工位操作。
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run("", {
            name,
            stations: selected,
            pilot,
            kind,
            target,
            batch_size: batch,
          });
        }}
      >
        <div className="fleet-form-grid">
          <label>
            发布名称
            <input
              required
              maxLength={100}
              value={name}
              disabled={!!busy}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            发布对象
            <select
              value={kind}
              disabled={!!busy}
              onChange={(e) => {
                setKind(e.target.value);
                setTarget(
                  e.target.value === "language"
                    ? "spark-drift:4b-q4"
                    : (assets[0]?.id ?? ""),
                );
              }}
            >
              <option value="language">语言模型自检与切换</option>
              <option value="vision">视觉配方登记分发</option>
            </select>
          </label>
          <label>
            发布目标
            <select
              required
              value={target}
              disabled={!!busy}
              onChange={(e) => setTarget(e.target.value)}
            >
              {kind === "language" ? (
                <>
                  <option value="spark-drift:4b-q4">Spark 4B Q4</option>
                  <option value="spark-drift:1.7b-q4">Spark 1.7B Q4</option>
                </>
              ) : (
                <>
                  <option value="">选择已登记配方</option>
                  {assets.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </>
              )}
            </select>
          </label>
          <label>
            每批工位数
            <input
              type="number"
              min={1}
              max={8}
              required
              value={batch}
              disabled={!!busy}
              onChange={(e) => setBatch(Number(e.target.value))}
            />
          </label>
        </div>
        <fieldset className="fleet-release-selection">
          <legend>选择发布工位</legend>
          {stations
            .filter((s) => s.enabled)
            .map((s) => (
              <label className="check-label" key={s.id}>
                <input
                  type="checkbox"
                  checked={selected.includes(s.id)}
                  disabled={!!busy}
                  onChange={(e) => {
                    const next = e.target.checked
                      ? [...selected, s.id]
                      : selected.filter((id) => id !== s.id);
                    setSelected(next);
                    if (!next.includes(pilot)) setPilot(next[0] ?? "");
                  }}
                />
                {s.name}
              </label>
            ))}
        </fieldset>
        <label>
          试运行工位
          <select
            value={pilot}
            required
            disabled={!!busy}
            onChange={(e) => setPilot(e.target.value)}
          >
            <option value="">先选择工位</option>
            {selected.map((id) => (
              <option key={id} value={id}>
                {stations.find((s) => s.id === id)?.name ?? id}
              </option>
            ))}
          </select>
        </label>
        <p className="muted small">
          语言模型要求各工位已准备并校验候选文件、模型服务空闲且由工作台管理。预检保存原选择作为回退对象；不会下载文件或切换模型。
        </p>
        <button
          disabled={!!busy || !selected.length || !target}
          className="primary"
        >
          检查并保存发布计划
        </button>
      </form>
      {error && (
        <p className="notice error" role="alert">
          {error}
        </p>
      )}
      <div className="fleet-actions">
        <button
          disabled={!!busy}
          onClick={() => void refresh().catch((e) => setError(e.message))}
        >
          <RefreshCw size={16} />
          刷新发布列表
        </button>
      </div>
      <div className="fleet-release-list">
        {plans.map((plan) => (
          <article key={plan.id}>
            <div className="panel-heading">
              <div>
                <h3>{plan.name}</h3>
                <span className="muted small">
                  {plan.kind === "language"
                    ? modelTitle(plan.target)
                    : "视觉配方登记"}{" "}
                  · {plan.stations.length} 个工位 · 每批 {plan.batch_size}
                </span>
              </div>
              <span className="badge orange">
                {labels[plan.status] ?? plan.status}
              </span>
            </div>
            <div className="fleet-release-body">
              <p>{plan.message}</p>
              <dl className="fact-list">
                {plan.stations.map((id) => (
                  <div key={id}>
                    <dt>
                      {stations.find((s) => s.id === id)?.name ?? id}
                      {id === plan.pilot ? " · 试运行" : ""}
                    </dt>
                    <dd>
                      {plan.kind === "language"
                        ? `原模型 ${modelTitle(plan.checks[id]?.previous ?? "未知")}`
                        : "分发不启用"}
                    </dd>
                  </div>
                ))}
              </dl>
              {plan.stages.map((stage, i) => (
                <p className="muted small" key={i}>
                  {
                    (
                      {
                        pilot: "试运行",
                        batch: "批次发布",
                        rollback: "回退",
                      } as Record<string, string>
                    )[stage.kind]
                  }{" "}
                  ·{" "}
                  {stage.stations
                    .map((id) => stations.find((s) => s.id === id)?.name ?? id)
                    .join("、")}{" "}
                  ·{" "}
                  {(stage.statuses ?? [])
                    .map(
                      (s) =>
                        (
                          ({
                            succeeded: "成功",
                            failed: "失败",
                            unknown: "结果未知",
                            running: "进行中",
                            queued: "等待",
                            sending: "发送中",
                            interrupted: "中断",
                            manually_resolved: "已人工结束待核对",
                          }) as Record<string, string>
                        )[s] ?? s,
                    )
                    .join("／") || "等待核对"}
                </p>
              ))}
              {plan.approvals?.map((approval, i) => (
                <p className="muted small" key={i}>
                  试运行人工确认 · {approval.actor}：{approval.note}
                </p>
              ))}
              {plan.status === "awaiting_pilot" && (
                <label>
                  试运行核对说明
                  <textarea
                    value={notes[plan.id] ?? ""}
                    maxLength={500}
                    disabled={!!busy}
                    onChange={(e) =>
                      setNotes((old) => ({ ...old, [plan.id]: e.target.value }))
                    }
                  />
                </label>
              )}
              <div className="fleet-actions">
                <button
                  disabled={!!busy}
                  onClick={() => void run(plan.id + "/refresh")}
                >
                  核对任务终态
                </button>
                {plan.status === "prepared" && (
                  <button
                    disabled={!!busy}
                    onClick={() => void run(plan.id + "/pilot")}
                  >
                    提交单工位试运行
                  </button>
                )}
                {plan.status === "awaiting_pilot" && (
                  <button
                    disabled={
                      !!busy || (notes[plan.id]?.trim().length ?? 0) < 3
                    }
                    onClick={() =>
                      void run(plan.id + "/approve", { note: notes[plan.id] })
                    }
                  >
                    记录确认并放行后续批次
                  </button>
                )}
                {plan.status === "ready" && (
                  <button
                    disabled={!!busy}
                    onClick={() => void run(plan.id + "/advance")}
                  >
                    明确推进下一批
                  </button>
                )}
                {plan.kind === "language" &&
                  ["complete", "paused", "ready", "awaiting_pilot"].includes(
                    plan.status,
                  ) && (
                    <button
                      disabled={!!busy}
                      onClick={() => void run(plan.id + "/rollback")}
                    >
                      回退已确认发布工位
                    </button>
                  )}
              </div>
            </div>
          </article>
        ))}
      </div>
      {cursor && (
        <div className="fleet-actions">
          <button
            disabled={!!busy}
            onClick={() => {
              setBusy("older");
              void control<{ items: Plan[]; next_cursor: number | null }>(
                `fleet/releases?before=${cursor}`,
              )
                .then((v) => {
                  setPlans((old) => [
                    ...old,
                    ...v.items.filter((p) => !old.some((o) => o.id === p.id)),
                  ]);
                  setCursor(v.next_cursor);
                })
                .catch((e) => setError(e.message))
                .finally(() => setBusy(""));
            }}
          >
            加载更早发布计划
          </button>
        </div>
      )}
      {!plans.length && (
        <p className="muted">
          尚无发布计划。先准备工位模型或集中视觉配方，再执行预检。
        </p>
      )}
    </section>
  );
}
