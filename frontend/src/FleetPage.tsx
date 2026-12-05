import {
  Activity,
  ArrowRight,
  Cpu,
  Pencil,
  Plus,
  Search,
  Server,
} from "lucide-react";
import { useEffect, useState } from "react";

export type Station = {
  id: string;
  name: string;
  enabled: boolean;
  revision: number;
  status: string;
  error: string;
  observed_at: number | null;
  state: null | {
    running: boolean;
    frame_count: number;
    capture_error: string;
    alert: { active: boolean };
    line_control?: { state: string };
    model?: {
      name: string;
      connected: boolean;
      stale: boolean;
      checked_at: number | null;
      resources?: {
        platform?: string;
        architecture?: string;
        memory_available_bytes?: number | null;
      };
      resources_checked_at?: number | null;
    };
    vision_runtime?: { status: string };
  };
};
type Registration = {
  id: string;
  name: string;
  endpoint: string;
  enabled: boolean;
  revision?: number;
};
type Draft = Registration & { key: string };
export async function control<T>(
  path: string,
  body?: unknown,
  method?: string,
): Promise<T> {
  const response = await fetch(`/api/${path}`, {
    method: method ?? (body !== undefined ? "POST" : "GET"),
    headers:
      body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok)
    throw new Error(
      typeof value.detail === "string"
        ? value.detail
        : "请求未通过检查，请核对输入",
    );
  return value as T;
}
function attention(station: Station) {
  return (
    station.enabled &&
    (station.status !== "online" ||
      station.state?.alert?.active ||
      !!station.state?.capture_error ||
      ["stopped", "unknown", "pending"].includes(
        station.state?.line_control?.state ?? "",
      ))
  );
}
type FleetObservation = {
  kind: string;
  severity: "ok" | "info" | "warning" | "attention";
  cohort: string;
  affected_stations: string[];
  peer_stations: string[];
  summary: string;
  recommended_focus: string;
  is_observational_clue: boolean;
};
type FleetDiagnosticsResponse = {
  queried_at: number;
  coverage: {
    total_stations: number;
    enabled_stations: number;
    online_stations: number;
    offline_stations: number;
    disabled_stations: number;
    calibrated_online_stations: number;
  };
  observations: FleetObservation[];
  scope_boundary: string;
};
const blank: Draft = { id: "", name: "", endpoint: "", key: "", enabled: true };
function time(value?: number | null) {
  return value ? new Date(value * 1000).toLocaleTimeString() : "未取得";
}
export function FleetPage({
  stations,
  stale,
  refresh,
  canManage = true,
}: {
  stations: Station[];
  stale: boolean;
  refresh: () => Promise<void>;
  canManage?: boolean;
}) {
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [sort, setSort] = useState("attention");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [diagnostics, setDiagnostics] =
    useState<FleetDiagnosticsResponse | null>(null);
  const [diagnosticsStale, setDiagnosticsStale] = useState(false);
  const [diagnosticsError, setDiagnosticsError] = useState("");
  useEffect(() => {
    let live = true;
    void control<FleetDiagnosticsResponse>("fleet/diagnostics")
      .then((res) => {
        if (live) {
          setDiagnostics(res);
          setDiagnosticsStale(false);
          setDiagnosticsError("");
        }
      })
      .catch((err) => {
        if (live) {
          setDiagnosticsStale(true);
          setDiagnosticsError((err as Error).message);
        }
      });
    return () => {
      live = false;
    };
  }, [stations]);
  const mutate = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await work();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const visible = stations
    .filter(
      (s) =>
        `${s.name} ${s.id}`.toLowerCase().includes(search.toLowerCase()) &&
        (filter === "all" ||
          (filter === "attention" ? attention(s) : s.status === filter)),
    )
    .sort(
      (a, b) =>
        (sort === "attention"
          ? Number(attention(b)) - Number(attention(a))
          : 0) || a.name.localeCompare(b.name),
    );
  return (
    <>
      <div className="fleet-metrics" aria-label="工位摘要">
        {[
          ["已登记", stations.length],
          [
            "已连接",
            stale ? "—" : stations.filter((s) => s.status === "online").length,
          ],
          ["需要关注", stale ? "—" : stations.filter(attention).length],
          ["已停用", stations.filter((s) => !s.enabled).length],
        ].map(([label, value]) => (
          <div className="panel" key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
          </div>
        ))}
      </div>
      {(diagnostics || diagnosticsError) && (
        <section
          className="panel fleet-differential"
          aria-label="跨工位横向差分诊断"
        >
          <div className="panel-heading">
            <div>
              <h2>跨工位横向差分诊断</h2>
              <span className="muted small">
                {diagnostics
                  ? `读取时间 ${time(diagnostics.queried_at)}${stale || diagnosticsStale ? " · 状态已过期" : ""} · 已建基线在线 ${diagnostics.coverage.calibrated_online_stations} / ${diagnostics.coverage.enabled_stations} 启用工位${diagnostics.coverage.offline_stations > 0 ? ` · 离线排除 ${diagnostics.coverage.offline_stations}` : ""}`
                  : "暂未取得当前横向诊断读数"}
              </span>
            </div>
            <span
              className={`badge ${stale || diagnosticsStale ? "orange" : "blue"}`}
            >
              <Activity size={13} />{" "}
              {stale || diagnosticsStale ? "诊断已过期" : "候选排查线索"}
            </span>
          </div>
          <div className="fleet-card-body">
            {diagnosticsError && (
              <p className="notice small" role="alert">
                横向差分诊断刷新失败：{diagnosticsError}
                （不将旧读数视为当前正常状态）
              </p>
            )}
            {diagnostics && !stale && !diagnosticsStale && (
              <>
                <div className="differential-list">
                  {diagnostics.observations.map((obs, idx) => (
                    <div
                      key={`${obs.cohort}-${obs.kind}-${idx}`}
                      className={`differential-item severity-${obs.severity}`}
                    >
                      <div className="differential-head">
                        <strong>{obs.summary}</strong>
                        <span
                          className={`badge ${obs.severity === "ok" ? "green" : obs.severity === "attention" || obs.severity === "warning" ? "orange" : "blue"}`}
                        >
                          {obs.severity === "ok"
                            ? "同组一致"
                            : obs.severity === "attention"
                              ? "优先核查"
                              : obs.severity === "warning"
                                ? "分母受限"
                                : "观测提示"}
                        </span>
                      </div>
                      <p className="muted small">{obs.recommended_focus}</p>
                    </div>
                  ))}
                </div>
                <p className="muted small">{diagnostics.scope_boundary}</p>
              </>
            )}
          </div>
        </section>
      )}
      <div className="fleet-filters">
        <label className="fleet-search">
          <span>
            <Search size={14} /> 搜索工位
          </span>
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="名称或标识"
          />
        </label>
        <label>
          显示范围
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">全部工位</option>
            <option value="attention">需要关注</option>
            <option value="online">已连接</option>
            <option value="offline">不可用</option>
            <option value="disabled">已停用</option>
          </select>
        </label>
        <label>
          排序
          <select value={sort} onChange={(e) => setSort(e.target.value)}>
            <option value="attention">异常优先</option>
            <option value="name">按名称</option>
          </select>
        </label>
        {canManage && (
          <button
            disabled={busy}
            onClick={() => {
              setDraft({ ...blank });
              setEditing(false);
              setMessage("");
              setError("");
            }}
          >
            <Plus size={16} />
            登记工位
          </button>
        )}
      </div>
      {draft && (
        <section className="panel fleet-editor">
          <div className="panel-heading">
            <h2>{editing ? "编辑工位" : "登记工位"}</h2>
            <Server size={18} />
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void mutate(async () => {
                await control(
                  editing ? `fleet/stations/${draft.id}` : "fleet/stations",
                  { ...draft, key: draft.key || null },
                  editing ? "PUT" : "POST",
                );
                setDraft(null);
                setMessage(
                  "工位已保存。停用仅阻止集中入口访问，边缘采集继续保持原状态。",
                );
                await refresh();
              });
            }}
          >
            <div className="fleet-form-grid">
              <label>
                工位标识
                <input
                  required
                  disabled={editing || busy}
                  pattern="[a-z][a-z0-9-]{0,47}"
                  maxLength={48}
                  value={draft.id}
                  onChange={(e) => setDraft({ ...draft, id: e.target.value })}
                />
              </label>
              <label>
                工位名称
                <input
                  required
                  disabled={busy}
                  maxLength={100}
                  value={draft.name}
                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                />
              </label>
              <label>
                边缘服务地址
                <input
                  required
                  disabled={busy}
                  type="url"
                  placeholder="http://192.168.1.20:8501"
                  value={draft.endpoint}
                  onChange={(e) => {
                    setDraft({ ...draft, endpoint: e.target.value });
                    setMessage("");
                  }}
                />
              </label>
              <label>
                {editing ? "新访问密钥（留空保留）" : "边缘访问密钥"}
                <input
                  type="password"
                  autoComplete="off"
                  required={!editing}
                  disabled={busy}
                  minLength={32}
                  maxLength={256}
                  value={draft.key}
                  onChange={(e) => {
                    setDraft({ ...draft, key: e.target.value });
                    setMessage("");
                  }}
                />
              </label>
            </div>
            <label className="check-label">
              <input
                type="checkbox"
                disabled={busy}
                checked={draft.enabled}
                onChange={(e) =>
                  setDraft({ ...draft, enabled: e.target.checked })
                }
              />
              允许集中入口访问
            </label>

            <div className="fleet-actions">
              <button
                type="button"
                disabled={
                  busy ||
                  !draft.id ||
                  !draft.endpoint ||
                  (!editing && !draft.key)
                }
                onClick={() =>
                  void mutate(async () => {
                    await control("fleet/preflight", {
                      ...draft,
                      key: draft.key || null,
                    });
                    setMessage(
                      "连接与工位身份核验通过；保存时仍会重新检查连接变更。",
                    );
                  })
                }
              >
                连接预检
              </button>
              <button className="primary" disabled={busy}>
                {busy ? "正在处理…" : "保存工位"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setDraft(null);
                  setMessage("");
                  setError("");
                }}
              >
                取消编辑
              </button>
            </div>
          </form>
        </section>
      )}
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
      <div className="fleet-grid">
        {visible.map((station) => (
          <section className="panel" key={station.id}>
            <div className="panel-heading">
              <div>
                <h2>{station.name}</h2>
                <span className="muted small">{station.id}</span>
              </div>
              <span
                className={`badge ${!stale && station.status === "online" ? "green" : "orange"}`}
              >
                {stale
                  ? "状态过期"
                  : station.status === "online"
                    ? "边缘已连接"
                    : station.status === "disabled"
                      ? "已停用"
                      : "边缘不可用"}
              </span>
            </div>
            <div className="fleet-card-body">
              <div className="fleet-live">
                <strong>
                  {station.state
                    ? station.state.alert?.active
                      ? "活动告警待处理"
                      : station.state.capture_error
                        ? "采集出现异常"
                        : "无活动告警"
                    : "监测状态未知"}
                </strong>
                <span className="muted small">
                  读取时间 {time(station.observed_at)}
                  {stale ? " · 过期" : ""}
                </span>
              </div>
              <dl className="fact-list">
                <div>
                  <dt>采集状态</dt>
                  <dd>
                    {station.state
                      ? station.state.running
                        ? "监测中"
                        : "已暂停"
                      : "未知"}
                  </dd>
                </div>
                <div>
                  <dt>已采样帧</dt>
                  <dd>{station.state?.frame_count ?? "—"}</dd>
                </div>
                <div>
                  <dt>模拟产线</dt>
                  <dd>
                    {!station.state
                      ? "未知"
                      : ({
                          stopped: "已停线",
                          unknown: "状态待确认",
                          pending: "命令待反馈",
                          running: "运行中",
                        }[station.state.line_control?.state ?? ""] ?? "未启用")}
                  </dd>
                </div>
              </dl>
              <div className="fleet-equipment">
                <Cpu size={18} />
                <div>
                  <strong>
                    {station.state?.model?.name || "尚无模型读数"}
                  </strong>
                  <span>
                    {station.state?.model
                      ? station.state.model.stale
                        ? "模型检查过期"
                        : station.state.model.connected
                          ? "模型已连接"
                          : "模型未连接"
                      : "模型状态未知"}{" "}
                    · 检查 {time(station.state?.model?.checked_at)}
                  </span>
                </div>
              </div>
              <div className="fleet-equipment">
                <Server size={18} />
                <div>
                  <strong>
                    {[
                      station.state?.model?.resources?.platform,
                      station.state?.model?.resources?.architecture,
                    ]
                      .filter(Boolean)
                      .join(" / ") || "设备读数未取得"}
                  </strong>
                  <span>
                    设备检查 {time(station.state?.model?.resources_checked_at)}
                  </span>
                </div>
              </div>
              {(station.error || station.state?.capture_error) && (
                <p className="notice small">
                  {station.error || station.state?.capture_error}
                </p>
              )}
              <div className="fleet-actions">
                {station.enabled && (
                  <a
                    className="button primary"
                    href={`/stations/${station.id}/#monitor`}
                  >
                    进入工位
                    <ArrowRight size={16} />
                  </a>
                )}
                {canManage && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      void mutate(async () => {
                        const result = await control<{
                          stations: Registration[];
                        }>("fleet/registry");
                        const registration = result.stations.find(
                          (s) => s.id === station.id,
                        );
                        if (!registration)
                          throw new Error("工位不存在，请刷新");
                        setDraft({ ...registration, key: "" });
                        setEditing(true);
                      })
                    }
                  >
                    <Pencil size={16} />
                    编辑工位
                  </button>
                )}
              </div>
            </div>
          </section>
        ))}
      </div>
      {!visible.length && (
        <p className="notice">
          没有符合条件的工位。调整筛选，或登记新的边缘服务。
        </p>
      )}
    </>
  );
}
