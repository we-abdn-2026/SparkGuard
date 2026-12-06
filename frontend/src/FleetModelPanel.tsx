import { useEffect, useState } from "react";
import { control, type Station } from "./FleetPage";
import { SectionTabs } from "./SectionTabs";

type Job = {
  id: string;
  station_id: string;
  action: string;
  target: string | null;
  status: string;
  message: string;
  created: number;
  edge_task_id: string | null;
  confirmation?: string;
};
type Asset = { id: string; name: string; mode: string; file_status?: string };
type CanaryStage = {
  index: number;
  kind: "canary" | "batch";
  stations: string[];
  job_ids: string[];
  status: string;
  evaluation?: {
    passed: boolean;
    gate: string;
    reasons: string[];
  } | null;
};
type CanaryRollout = {
  id: string;
  created: number;
  updated: number;
  action: "switch" | "distribute-vision";
  target: string;
  rollback_target: string | null;
  batch_size: number;
  status: string;
  current_stage: number;
  message: string;
  stages: CanaryStage[];
  rollback?: {
    action: string;
    target: string | null;
    dispatched_stations: string[];
    skipped_attention_stations: { station_id: string; reason: string }[];
  } | null;
};
const canaryStatusLabels: Record<string, string> = {
  canary_running: "金丝雀观测中",
  canary_ready: "金丝雀通过 · 待推进",
  batch_running: "批次执行中",
  batch_ready: "批次通过 · 待推进",
  halted_attention: "门禁熔断暂停",
  paused_interrupted: "重启已暂停",
  succeeded: "全量完成",
  aborted: "已人工终止",
  rolled_back: "已发起回滚",
};
const fleetModeLabels: Record<string, string> = {
  raw: "原图版",
  aligned: "对齐版",
  roi_crop: "几何裁剪版",
  aligned_roi_crop: "对齐+裁剪版",
};
const actions: Record<string, string> = {
  check: "检查连接",
  prepare: "准备官方文件",
  start: "启动模型",
  stop: "停止自有服务",
  restart: "重启自有服务",
  validate: "当前模型推理自检",
  switch: "自检并切换候选",
  rollback: "回滚上一模型",
  "distribute-vision": "分发视觉配方",
};
const states: Record<string, string> = {
  queued: "等待发送",
  sending: "正在发送",
  running: "边缘处理中",
  succeeded: "已完成",
  failed: "失败",
  unknown: "结果待核对",
  interrupted: "已中断",
  cancelled: "已取消",
  manually_resolved: "已人工结束待核对",
};
export function FleetModelPanel({ stations }: { stations: Station[] }) {
  const [selected, setSelected] = useState<string[]>([]);
  const [action, setAction] = useState("check");
  const [target, setTarget] = useState("spark-drift:1.7b-q4");
  const [assetId, setAssetId] = useState("");
  const [assets, setAssets] = useState<Asset[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [rollouts, setRollouts] = useState<CanaryRollout[]>([]);
  const [canaryCursor, setCanaryCursor] = useState<number | null>(null);
  const [canaryAction, setCanaryAction] = useState<
    "switch" | "distribute-vision"
  >("switch");
  const [canaryTarget, setCanaryTarget] = useState("spark-drift:1.7b-q4");
  const [canaryAssetId, setCanaryAssetId] = useState("");
  const [canaryStation, setCanaryStation] = useState("");
  const [canaryRemaining, setCanaryRemaining] = useState<string[]>([]);
  const [canaryBatchSize, setCanaryBatchSize] = useState(2);
  const [canaryRollbackTarget, setCanaryRollbackTarget] = useState("");
  const [fleetTab, setFleetTab] = useState<"jobs" | "canary">("jobs");
  const refresh = async () => {
    const [tasks, catalog, canaryRes] = await Promise.all([
      control<{ items: Job[]; next_cursor: number | null }>("fleet/jobs"),
      control<{ assets: Asset[] }>("fleet/assets"),
      control<{ items: CanaryRollout[]; next_cursor: number | null }>(
        "fleet/canary",
      ),
    ]);
    setJobs((old) => {
      const updates = new Map(tasks.items.map((item) => [item.id, item]));
      return [...tasks.items, ...old.filter((item) => !updates.has(item.id))];
    });
    setCursor((old) => old ?? tasks.next_cursor);
    setAssets(catalog.assets);
    setRollouts((old) => {
      const updates = new Map(canaryRes.items.map((item) => [item.id, item]));
      return [
        ...canaryRes.items,
        ...old.filter((item) => !updates.has(item.id)),
      ];
    });
    setCanaryCursor((old) => old ?? canaryRes.next_cursor);
  };
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        if (live) await refresh();
      } catch (e) {
        if (live) setError((e as Error).message);
      }
      if (live) timer = setTimeout(tick, 4000);
    };
    void tick();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, []);
  const operate = async (work: () => Promise<void>, refreshAfter = true) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await work();
      if (refreshAfter) await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      {error && (
        <p className="notice error" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      <SectionTabs
        id="fleet-models"
        label="集中模型维护分区"
        items={[
          { id: "jobs", title: "逐工位维护与任务" },
          {
            id: "canary",
            title: rollouts.some((r) =>
              [
                "canary_running",
                "canary_ready",
                "batch_running",
                "batch_ready",
                "halted_attention",
              ].includes(r.status),
            )
              ? "金丝雀分批灰度 · 进行中"
              : "金丝雀分批灰度",
          },
        ]}
        value={fleetTab}
        onChange={(val) => setFleetTab(val as "jobs" | "canary")}
      />
      <section
        role="tabpanel"
        id="fleet-models-panel-jobs"
        aria-labelledby="fleet-models-tab-jobs"
        hidden={fleetTab !== "jobs"}
      >
        <div className="fleet-split-grid">
          <div className="fleet-left-stack">
            <section className="panel fleet-editor">
              <div className="panel-heading">
                <h2>逐工位模型维护</h2>
                <button disabled={busy} onClick={() => void operate(refresh)}>
                  刷新任务
                </button>
              </div>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void operate(async () => {
                    const modelTarget = ["prepare", "switch"].includes(action)
                      ? target
                      : null;
                    await control("fleet/jobs", {
                      stations: selected,
                      action,
                      target:
                        action === "distribute-vision" ? assetId : modelTarget,
                    });
                    setMessage(
                      "维护任务已登记。请核对每个工位的独立结果；页面关闭不会取消已提交任务。",
                    );
                  });
                }}
              >
                <div className="fleet-targets">
                  {stations.map((station) => (
                    <label className="check-label" key={station.id}>
                      <input
                        type="checkbox"
                        disabled={busy || !station.enabled}
                        checked={selected.includes(station.id)}
                        onChange={(e) =>
                          setSelected((old) =>
                            e.target.checked
                              ? [...old, station.id]
                              : old.filter((id) => id !== station.id),
                          )
                        }
                      />
                      <span>
                        <strong>{station.name}</strong>
                        <small>
                          {station.state?.model?.name ?? "模型未知"} ·{" "}
                          {station.status === "online"
                            ? station.state?.model?.connected
                              ? "已连接"
                              : "未连接"
                            : station.status === "disabled"
                              ? "工位已停用"
                              : "工位不可用"}
                        </small>
                      </span>
                    </label>
                  ))}
                </div>
                <div className="fleet-form-grid">
                  <label>
                    维护操作
                    <select
                      aria-label="维护操作"
                      value={action}
                      disabled={busy}
                      onChange={(e) => setAction(e.target.value)}
                    >
                      {Object.entries(actions).map(([value, label]) => (
                        <option value={value} key={value}>
                          {label}
                        </option>
                      ))}
                    </select>
                  </label>
                  {action === "distribute-vision" ? (
                    <label>
                      视觉配方
                      <select
                        required
                        disabled={busy}
                        value={assetId}
                        onChange={(e) => setAssetId(e.target.value)}
                      >
                        <option value="">请选择已登记配方</option>
                        {assets
                          .filter((a) => a.file_status === "compatible")
                          .map((asset) => (
                            <option key={asset.id} value={asset.id}>
                              {asset.name} ·{" "}
                              {fleetModeLabels[asset.mode] ?? asset.mode}
                            </option>
                          ))}
                      </select>
                    </label>
                  ) : (
                    ["prepare", "switch"].includes(action) && (
                      <label>
                        官方模型候选
                        <select
                          disabled={busy}
                          value={target}
                          onChange={(e) => setTarget(e.target.value)}
                        >
                          <option value="spark-drift:1.7b-q4">
                            Spark 1.7B
                          </option>
                          <option value="spark-drift:4b-q4">Spark 4B</option>
                        </select>
                      </label>
                    )
                  )}
                </div>
                <button
                  className="primary"
                  disabled={
                    busy ||
                    !selected.length ||
                    (action === "distribute-vision" && !assetId)
                  }
                >
                  {busy ? "正在提交…" : `提交到 ${selected.length} 个工位`}
                </button>
              </form>
            </section>
            <details className="panel fleet-asset-import">
              <summary>登记待分发视觉配方</summary>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void operate(async () => {
                    await control("fleet/assets", { path, name });
                    setPath("");
                    setName("");
                    setMessage("配方已核验并登记，可选择工位分发。");
                  });
                }}
              >
                <div className="fleet-form-grid">
                  <label>
                    集中入口上的配方目录
                    <input
                      required
                      disabled={busy}
                      value={path}
                      onChange={(e) => setPath(e.target.value)}
                      placeholder="部署配方文件所在目录"
                    />
                  </label>
                  <label>
                    配方名称
                    <input
                      required
                      maxLength={100}
                      disabled={busy}
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                    />
                  </label>
                </div>

                <button disabled={busy}>核验并登记配方</button>
              </form>
            </details>
          </div>
          <section className="panel">
            <div className="panel-heading">
              <h2>模型维护任务</h2>
            </div>
            <div className="fleet-card-body remote-audit-list">
              {!jobs.length && <p className="muted">尚无集中维护任务。</p>}
              {jobs.map((job) => (
                <article key={job.id}>
                  <div>
                    <strong>
                      {stations.find((s) => s.id === job.station_id)?.name ??
                        job.station_id}{" "}
                      · {actions[job.action]}
                    </strong>
                    <span
                      className={`badge ${job.status === "succeeded" ? "green" : "orange"}`}
                    >
                      {states[job.status] ?? job.status}
                    </span>
                  </div>
                  <span>
                    {new Date(job.created * 1000).toLocaleString()} ·{" "}
                    {job.target
                      ? (assets.find((a) => a.id === job.target)?.name ??
                        job.target)
                      : "当前模型"}
                  </span>
                  <p>{job.message}</p>
                  {job.confirmation && (
                    <p className="muted">人工核对：{job.confirmation}</p>
                  )}
                  {job.status === "unknown" && (
                    <>
                      <div className="fleet-actions">
                        <a
                          className="button"
                          href={`/stations/${job.station_id}/#models`}
                        >
                          进入工位核对
                        </a>
                        {job.edge_task_id && (
                          <button
                            disabled={busy}
                            onClick={() =>
                              void operate(async () => {
                                await control(
                                  `fleet/jobs/${job.id}/reconcile`,
                                  {},
                                );
                              })
                            }
                          >
                            核对边缘任务
                          </button>
                        )}
                      </div>
                      <label>
                        核对说明
                        <input
                          value={notes[job.id] ?? ""}
                          disabled={busy}
                          onChange={(e) =>
                            setNotes({ ...notes, [job.id]: e.target.value })
                          }
                          placeholder="核对边缘状态后，记录处理结果"
                          maxLength={500}
                        />
                      </label>
                      <button
                        disabled={
                          busy || (notes[job.id]?.trim().length ?? 0) < 3
                        }
                        onClick={() =>
                          void operate(async () => {
                            await control(`fleet/jobs/${job.id}/confirm`, {
                              note: notes[job.id],
                            });
                          })
                        }
                      >
                        人工结束待核对
                      </button>
                    </>
                  )}
                </article>
              ))}
              {cursor && (
                <button
                  disabled={busy}
                  onClick={() =>
                    void operate(async () => {
                      const result = await control<{
                        items: Job[];
                        next_cursor: number | null;
                      }>(`fleet/jobs?before=${cursor}`);
                      setJobs((old) => [
                        ...old,
                        ...result.items.filter(
                          (item) =>
                            !old.some((previous) => previous.id === item.id),
                        ),
                      ]);
                      setCursor(result.next_cursor);
                    })
                  }
                >
                  加载更早任务
                </button>
              )}
            </div>
          </section>
        </div>
      </section>
      <section
        role="tabpanel"
        id="fleet-models-panel-canary"
        aria-labelledby="fleet-models-tab-canary"
        hidden={fleetTab !== "canary"}
      >
        <div className="fleet-split-grid">
          <section className="panel fleet-editor fleet-canary-builder">
            <div className="panel-heading">
              <h2>金丝雀分批灰度发布编排</h2>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void operate(async () => {
                  const chosenTarget =
                    canaryAction === "distribute-vision"
                      ? canaryAssetId
                      : canaryTarget;
                  await control("fleet/canary", {
                    action: canaryAction,
                    target: chosenTarget,
                    canary_station_id: canaryStation,
                    remaining_stations: canaryRemaining,
                    batch_size: canaryBatchSize,
                    rollback_target: canaryRollbackTarget.trim() || null,
                  });
                  setMessage(
                    "金丝雀编排已创建并仅向首台试运行工位下发；观察稳定后请手动执行阶段核验并推进下一批。",
                  );
                });
              }}
            >
              <div className="fleet-form-grid">
                <label>
                  灰度发布类型
                  <select
                    aria-label="灰度发布类型"
                    disabled={busy}
                    value={canaryAction}
                    onChange={(e) =>
                      setCanaryAction(
                        e.target.value as "switch" | "distribute-vision",
                      )
                    }
                  >
                    <option value="switch">切换官方 Spark 模型</option>
                    <option value="distribute-vision">
                      分发已登记视觉配方
                    </option>
                  </select>
                </label>
                {canaryAction === "distribute-vision" ? (
                  <label>
                    目标视觉配方
                    <select
                      required
                      disabled={busy}
                      value={canaryAssetId}
                      onChange={(e) => setCanaryAssetId(e.target.value)}
                    >
                      <option value="">请选择目标配方</option>
                      {assets
                        .filter((a) => a.file_status === "compatible")
                        .map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.name} · {fleetModeLabels[a.mode] ?? a.mode}
                          </option>
                        ))}
                    </select>
                  </label>
                ) : (
                  <label>
                    目标 Spark 模型
                    <select
                      disabled={busy}
                      value={canaryTarget}
                      onChange={(e) => setCanaryTarget(e.target.value)}
                    >
                      <option value="spark-drift:1.7b-q4">Spark 1.7B</option>
                      <option value="spark-drift:4b-q4">Spark 4B</option>
                    </select>
                  </label>
                )}
                <label>
                  首台金丝雀试跑工位
                  <select
                    aria-label="首台金丝雀试跑工位"
                    required
                    disabled={busy}
                    value={canaryStation}
                    onChange={(e) => {
                      const next = e.target.value;
                      setCanaryStation(next);
                      setCanaryRemaining((old) =>
                        old.filter((id) => id !== next),
                      );
                    }}
                  >
                    <option value="">选择单台金丝雀工位</option>
                    {stations
                      .filter((s) => s.enabled)
                      .map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.name} ({s.id})
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  后续每批推进工位数
                  <input
                    aria-label="后续每批推进工位数"
                    type="number"
                    min={1}
                    max={16}
                    disabled={busy}
                    value={canaryBatchSize}
                    onChange={(e) => setCanaryBatchSize(Number(e.target.value))}
                  />
                </label>
                <label>
                  显式回滚目标（选填，视觉回滚必填父配方 ID）
                  <input
                    aria-label="显式回滚目标"
                    disabled={busy}
                    maxLength={100}
                    placeholder={
                      canaryAction === "switch"
                        ? "留空默认调用边缘上一模型回滚"
                        : "填写回滚目标视觉配方 ID"
                    }
                    value={canaryRollbackTarget}
                    onChange={(e) => setCanaryRollbackTarget(e.target.value)}
                  />
                </label>
              </div>
              {canaryStation && (
                <div className="fleet-targets">
                  {stations
                    .filter((s) => s.enabled && s.id !== canaryStation)
                    .map((station) => (
                      <label className="check-label" key={station.id}>
                        <input
                          type="checkbox"
                          disabled={busy}
                          checked={canaryRemaining.includes(station.id)}
                          onChange={(e) =>
                            setCanaryRemaining((old) =>
                              e.target.checked
                                ? [...old, station.id]
                                : old.filter((id) => id !== station.id),
                            )
                          }
                        />
                        <span>
                          <strong>后续批次：{station.name}</strong>
                          <small>{station.id}</small>
                        </span>
                      </label>
                    ))}
                </div>
              )}
              <button
                className="primary"
                disabled={
                  busy ||
                  !canaryStation ||
                  !canaryRemaining.length ||
                  (canaryAction === "distribute-vision" && !canaryAssetId)
                }
              >
                启动金丝雀分批编排（1 + {canaryRemaining.length} 台）
              </button>
            </form>
          </section>
          <section className="panel" aria-label="金丝雀发布记录">
            <div className="panel-heading">
              <h2>金丝雀分批发布进度</h2>
            </div>
            <div className="fleet-card-body remote-audit-list">
              {!rollouts.length && (
                <p className="muted">
                  尚无金丝雀灰度发布记录。在左侧配置单台试跑工位与后续批次后即可启动门禁式推进。
                </p>
              )}
              {rollouts.map((r) => (
                <article key={r.id}>
                  <div>
                    <strong>
                      {actions[r.action]} ·{" "}
                      {assets.find((a) => a.id === r.target)?.name ?? r.target}
                    </strong>
                    <span
                      className={`badge ${r.status === "succeeded" ? "green" : r.status === "canary_ready" || r.status === "batch_ready" ? "blue" : "orange"}`}
                    >
                      {canaryStatusLabels[r.status] ?? r.status}
                    </span>
                  </div>
                  <span>
                    阶段 {r.current_stage + 1}/{r.stages.length} ·{" "}
                    {r.stages
                      .map(
                        (st) =>
                          `${st.kind === "canary" ? "金丝雀" : `批${st.index}`}[${st.stations.join(",")}:${st.status}]`,
                      )
                      .join(" → ")}
                  </span>
                  <p>{r.message}</p>
                  <div className="fleet-actions">
                    {[
                      "canary_running",
                      "canary_ready",
                      "batch_running",
                      "batch_ready",
                    ].includes(r.status) && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void operate(async () => {
                            await control(`fleet/canary/${r.id}/evaluate`, {});
                          })
                        }
                      >
                        执行阶段健康门禁
                      </button>
                    )}
                    {["canary_ready", "batch_ready"].includes(r.status) && (
                      <button
                        type="button"
                        className="primary"
                        disabled={busy}
                        onClick={() =>
                          void operate(async () => {
                            await control(`fleet/canary/${r.id}/advance`, {});
                          })
                        }
                      >
                        推进下一批次
                      </button>
                    )}
                    {![
                      "succeeded",
                      "aborted",
                      "rolled_back",
                      "halted_attention",
                    ].includes(r.status) && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void operate(async () => {
                            await control(`fleet/canary/${r.id}/abort`, {});
                          })
                        }
                      >
                        终止后续批次
                      </button>
                    )}
                    {[
                      "halted_attention",
                      "aborted",
                      "paused_interrupted",
                      "canary_ready",
                      "batch_ready",
                      "succeeded",
                    ].includes(r.status) && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void operate(async () => {
                            await control(`fleet/canary/${r.id}/rollback`, {
                              rollback_target: r.rollback_target,
                            });
                          })
                        }
                      >
                        回滚已触达工位
                      </button>
                    )}
                  </div>
                </article>
              ))}
              {canaryCursor && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void operate(async () => {
                      const more = await control<{
                        items: CanaryRollout[];
                        next_cursor: number | null;
                      }>(`fleet/canary?before=${canaryCursor}`);
                      setRollouts((old) => [
                        ...old,
                        ...more.items.filter(
                          (item) =>
                            !old.some((previous) => previous.id === item.id),
                        ),
                      ]);
                      setCanaryCursor(more.next_cursor);
                    }, false)
                  }
                >
                  加载更早灰度编排
                </button>
              )}
            </div>
          </section>
        </div>
      </section>
    </>
  );
}
