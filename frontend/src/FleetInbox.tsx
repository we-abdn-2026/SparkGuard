import { useEffect, useState } from "react";
import { ArrowUpRight, ClipboardList, RefreshCw } from "lucide-react";
import { control, type Station } from "./FleetPage";
import { driftLabels, stamp, sourceLabels } from "./types";

type Event = {
  id: number;
  session: string;
  created: number;
  drift_type: string;
  trigger: string;
  source: string;
};
type Queue = {
  id: string;
  name: string;
  status: string;
  items: Event[];
  next_before: number | null;
  pending_count: number | null;
  observed_at: number | null;
  error?: string;
};
export function FleetInbox({
  stations,
  stale,
  canManage,
  open,
}: {
  stations: Station[];
  stale: boolean;
  canManage: boolean;
  open: (tab: string) => void;
}) {
  const [queues, setQueues] = useState<Queue[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [jobs, setJobs] = useState<
    { id: string; station_id: string; status: string; message: string }[]
  >([]);
  const [jobError, setJobError] = useState("");
  const [jobCursor, setJobCursor] = useState<number | null>(null);
  const [selected, setSelected] = useState("all");
  const refresh = async () => {
    const result = await control<{ stations: Queue[] }>("fleet/inbox");
    setQueues(result.stations);
    setError("");
    setLoaded(true);
    if (canManage) {
      try {
        const pending = await control<{
          items: typeof jobs;
          next_cursor: number | null;
        }>("fleet/jobs?attention=true");
        setJobs(pending.items);
        setJobCursor(pending.next_cursor);
        setJobError("");
      } catch (e) {
        setJobError((e as Error).message);
      }
    }
  };
  useEffect(() => {
    void refresh().catch((e) => setError(e.message));
  }, []);
  const more = async (queue: Queue) => {
    setBusy(queue.id);
    setError("");
    try {
      const result = await control<{ stations: Queue[] }>(
        `fleet/inbox?station_id=${queue.id}&before=${queue.next_before}`,
      );
      const next = result.stations[0];
      if (next.status !== "available")
        throw new Error(next.error ?? "待办不可读取");
      setQueues((old) =>
        old.map((q) =>
          q.id === next.id
            ? {
                ...next,
                items: [
                  ...q.items,
                  ...next.items.filter(
                    (e) => !q.items.some((old) => old.id === e.id),
                  ),
                ],
              }
            : q,
        ),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const unavailable = queues.filter((q) => q.status === "unavailable");
  const issues = stations.filter(
    (s) =>
      s.enabled &&
      (s.status !== "online" ||
        s.state?.capture_error ||
        ["unknown", "pending", "stopped"].includes(
          s.state?.line_control?.state ?? "",
        )),
  );
  return (
    <>
      <section className="panel fleet-inbox-intro">
        <div className="panel-heading">
          <h2>集中异常与待办</h2>
          <ClipboardList size={20} />
        </div>
        <p className="muted">
          待复核来自各工位活动数据库的全部会话，以是否存在人工记录判断；归档证据需在原工位查询。恢复的告警仍可待复核，人工记录也不代表设备已恢复。
        </p>
        <div className="fleet-actions">
          <button
            disabled={!!busy}
            onClick={() => {
              setBusy("refresh");
              void refresh()
                .catch((e) => setError(e.message))
                .finally(() => setBusy(""));
            }}
          >
            <RefreshCw size={16} />
            重新读取待办
          </button>
          <label>
            工位范围
            <select
              value={selected}
              onChange={(e) => setSelected(e.target.value)}
            >
              <option value="all">全部工位</option>
              {queues.map((q) => (
                <option key={q.id} value={q.id}>
                  {q.name}
                </option>
              ))}
            </select>
          </label>
        </div>
        {(!loaded || error || stale || unavailable.length > 0) && (
          <p className="notice" role={error ? "alert" : "status"}>
            {error ||
              (!loaded
                ? "正在读取待办…"
                : stale
                  ? "工位总览读取中断，运行状态待刷新。"
                  : `${unavailable.length} 个工位待办不可读取；总数不完整。`)}
          </p>
        )}
        <p className="muted small">
          已读取工位待复核：
          {loaded && !error
            ? queues.reduce((n, q) => n + (q.pending_count ?? 0), 0)
            : "—"}{" "}
          条{unavailable.length ? "（部分工位未知）" : ""}
          。上次列表不会被读取失败替换为空；处理后请重新读取。
        </p>
      </section>
      {issues.length > 0 && (
        <section className="panel">
          <div className="panel-heading">
            <h2>运行状态需要关注</h2>
          </div>
          <div className="fleet-inbox-list">
            {issues.map((s) => (
              <article key={s.id}>
                <strong>{s.name}</strong>
                <p>
                  {stale
                    ? "总览状态已过期"
                    : s.status !== "online"
                      ? "边缘连接不可用，监测与控制状态未知"
                      : s.state?.capture_error ||
                        ({
                          unknown: "模拟控制反馈待核对",
                          pending: "模拟命令等待反馈",
                          stopped: "模拟停线锁定，需人工核对",
                        }[s.state?.line_control?.state ?? ""] ??
                          "状态待核对")}
                </p>
                <a className="button" href={`/stations/${s.id}/#monitor`}>
                  进入工位核对
                  <ArrowUpRight size={16} />
                </a>
              </article>
            ))}
          </div>
        </section>
      )}
      <div className="fleet-inbox-grid">
        {queues
          .filter((q) => selected === "all" || q.id === selected)
          .map((q) => (
            <section className="panel" key={q.id}>
              <div className="panel-heading">
                <div>
                  <h2>{q.name}</h2>
                  <span className="muted small">
                    读取 {q.observed_at ? stamp(q.observed_at) : "未取得"}
                  </span>
                </div>
                <span
                  className={`badge ${q.status === "available" ? "blue" : "orange"}`}
                >
                  {q.status === "available"
                    ? `${q.pending_count} 条待复核`
                    : q.status === "disabled"
                      ? "已停用"
                      : "待办未知"}
                </span>
              </div>
              {q.status !== "available" ? (
                <p className="notice">
                  {q.error ?? "停用工位不读取待办，原证据仍保留。"}
                </p>
              ) : (
                <>
                  <div className="fleet-inbox-list">
                    {q.items.map((e) => (
                      <article key={e.id}>
                        <div className="fleet-actions">
                          <strong>事件 #{e.id}</strong>
                          <span className="muted small">
                            {stamp(e.created)}
                          </span>
                        </div>
                        <p>
                          {driftLabels[e.drift_type] ?? "原因待核验"} ·{" "}
                          {sourceLabels[e.source] ?? e.source}
                        </p>
                        <a
                          className="button"
                          href={`/stations/${q.id}/#review?session=${encodeURIComponent(e.session)}&event=${e.id}`}
                        >
                          查看原始证据
                          <ArrowUpRight size={16} />
                        </a>
                      </article>
                    ))}
                  </div>
                  {!q.items.length && (
                    <p className="muted">本次读取没有待复核记录。</p>
                  )}
                  {q.next_before && (
                    <div className="fleet-actions">
                      <button disabled={!!busy} onClick={() => void more(q)}>
                        加载更早待办
                      </button>
                    </div>
                  )}
                </>
              )}
            </section>
          ))}
      </div>
      {canManage && (
        <section className="panel">
          <div className="panel-heading">
            <h2>模型维护待办</h2>
          </div>
          <p className="muted">
            集中模型维护保留进行中、失败和未知反馈任务。未知结果需进入原工位核对后处理，不能从事件已复核推断模型任务成功。
          </p>
          {jobError && (
            <p className="notice" role="alert">
              {jobError}；维护待办不可确认。
            </p>
          )}
          <div className="fleet-inbox-list">
            {jobs.map((job) => (
              <article key={job.id}>
                <strong>
                  {stations.find((s) => s.id === job.station_id)?.name ??
                    job.station_id}{" "}
                  ·{" "}
                  {
                    (
                      {
                        queued: "等待发送",
                        sending: "正在发送",
                        running: "维护进行中",
                        unknown: "结果待核对",
                        failed: "维护失败",
                        interrupted: "维护中断",
                      } as Record<string, string>
                    )[job.status]
                  }
                </strong>
                <p>{job.message}</p>
              </article>
            ))}
          </div>
          {jobCursor && (
            <div className="fleet-actions">
              <button
                disabled={!!busy}
                onClick={() => {
                  setBusy("jobs");
                  void control<{
                    items: typeof jobs;
                    next_cursor: number | null;
                  }>(`fleet/jobs?attention=true&before=${jobCursor}`)
                    .then((result) => {
                      setJobs((old) => [
                        ...old,
                        ...result.items.filter(
                          (j) => !old.some((o) => o.id === j.id),
                        ),
                      ]);
                      setJobCursor(result.next_cursor);
                      setJobError("");
                    })
                    .catch((e) => setJobError(e.message))
                    .finally(() => setBusy(""));
                }}
              >
                加载更早维护待办
              </button>
            </div>
          )}
          <div className="fleet-actions">
            <button onClick={() => open("models")}>
              打开模型维护历史
              <ArrowUpRight size={16} />
            </button>
          </div>
        </section>
      )}
    </>
  );
}
