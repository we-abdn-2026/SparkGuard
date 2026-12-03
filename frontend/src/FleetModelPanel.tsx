import { PathBoundaryNote } from "./PathAccessContext";
import { useEffect, useState } from "react";
import { control, type Station } from "./FleetPage";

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
  const refresh = async () => {
    const [tasks, catalog] = await Promise.all([
      control<{ items: Job[]; next_cursor: number | null }>("fleet/jobs"),
      control<{ assets: Asset[] }>("fleet/assets"),
    ]);
    setJobs((old) => {
      const updates = new Map(tasks.items.map((item) => [item.id, item]));
      return [...tasks.items, ...old.filter((item) => !updates.has(item.id))];
    });
    setCursor((old) => old ?? tasks.next_cursor);
    setAssets(catalog.assets);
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
                target: action === "distribute-vision" ? assetId : modelTarget,
              });
              setMessage(
                "维护任务已登记。请核对每个工位的独立结果；页面关闭不会取消已提交任务。",
              );
            });
          }}
        >
          <p className="muted">
            模型与服务仍由边缘管理。官方文件在各工位校验下载，视觉配方完整传输后登记；不会自动启用视觉检测或改变采集基线。
          </p>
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
                        {asset.mode === "aligned" ? "对齐版" : "原图版"}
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
                    <option value="spark-drift:1.7b-q4">Spark 1.7B</option>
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
          <PathBoundaryNote />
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
          <p className="muted small">
            路径指向集中入口设备。仅接受项目支持且身份、源码及依赖校验通过的完整
            PaDiM 配方，保留阈值和封存记录。
          </p>
          <button disabled={busy}>核验并登记配方</button>
        </form>
      </details>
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
      <section className="panel">
        <div className="panel-heading">
          <h2>模型维护任务</h2>
          <span className="muted small">不会自动重发</span>
        </div>
        <div className="fleet-card-body remote-audit-list">
          {!jobs.length && (
            <p className="muted">尚无集中维护任务。选择工位和操作后提交。</p>
          )}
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
                            await control(`fleet/jobs/${job.id}/reconcile`, {});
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
                    disabled={busy || (notes[job.id]?.trim().length ?? 0) < 3}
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
                  <p className="muted small">
                    仅解除集中任务占用，不表示执行成功；原结果保留，新操作需再次明确提交。
                  </p>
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
    </>
  );
}
