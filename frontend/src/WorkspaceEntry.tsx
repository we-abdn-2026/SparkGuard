import { useEffect, useState } from "react";
import { Activity, ArrowRight, LogOut, RefreshCw, Server } from "lucide-react";
import App from "./App";
import { stationScope } from "./api";
import "./styles.css";

type Access = {
  mode: "local" | "edge" | "fleet";
  authenticated: boolean;
  station_id: string | null;
};
type Station = {
  id: string;
  name: string;
  status: string;
  error: string;
  state: null | {
    running: boolean;
    frame_count: number;
    capture_error: string;
    alert: { active: boolean };
    line_control?: { state: string };
  };
};

async function control<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/${path}`, {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail ?? "集中入口暂不可用");
  return value as T;
}

export default function WorkspaceEntry() {
  const [access, setAccess] = useState<Access | null>(null);
  const [stations, setStations] = useState<Station[]>([]);
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [observed, setObserved] = useState("");
  const refresh = async () => {
    const next = await control<Access>("access");
    setAccess(next);
    if (next.authenticated && next.mode === "fleet") {
      const result = await control<{ stations: Station[] }>("fleet");
      setStations(result.stations);
      setObserved(new Date().toLocaleTimeString());
    }
    setError("");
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
      if (live) timer = setTimeout(tick, 5000);
    };
    void tick();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, []);

  const selectedId = stationScope.split("/")[2];
  const selected = stations.find((station) => station.id === selectedId);
  if (access?.authenticated && (access.mode !== "fleet" || selectedId)) {
    return (
      <App
        stationName={selected?.name}
        remoteMode={access.mode !== "local"}
        fleetMode={access.mode === "fleet"}
        logout={async () => {
          await control("access/logout", {});
          location.assign("/");
        }}
      />
    );
  }
  return (
    <main className="fleet-shell">
      <div className="page-heading">
        <div>
          <div className="eyebrow">SPARK GUARD</div>
          <h1>{access?.authenticated ? "工位总览" : "连接工作空间"}</h1>
          <p>
            {access?.authenticated
              ? "查看边缘状态，进入独立工位处理采集、模型与证据。"
              : "使用部署管理员提供的访问密钥登录。"}
          </p>
        </div>
        {access?.authenticated && (
          <button
            onClick={async () => {
              try {
                await control("access/logout", {});
                setAccess(null);
                setStations([]);
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            <LogOut size={16} />
            退出登录
          </button>
        )}
      </div>
      {error && (
        <div className="notice error" role="alert">
          {error}
          <button
            onClick={() => void refresh().catch((e) => setError(e.message))}
          >
            重试连接
          </button>
        </div>
      )}
      {!access && !error && <p role="status">正在检查工作空间…</p>}
      {access && !access.authenticated && (
        <section className="panel remote-login">
          <div className="panel-heading">
            <h2>远程访问</h2>
            <Server size={20} />
          </div>
          <form
            onSubmit={async (event) => {
              event.preventDefault();
              setBusy(true);
              setError("");
              try {
                await control("access/login", { key });
                setKey("");
                await refresh();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <label>
              访问密钥
              <input
                type="password"
                autoComplete="current-password"
                value={key}
                onChange={(event) => setKey(event.target.value)}
                maxLength={256}
                required
              />
            </label>
            <button className="primary" disabled={busy}>
              {busy ? "正在登录…" : "登录工作空间"}
              <ArrowRight size={16} />
            </button>
            <p className="muted small">
              密钥不会写入浏览器存储。工作空间内的模型与数据保留在各自边缘设备。
            </p>
          </form>
        </section>
      )}
      {access?.authenticated && (
        <>
          <div className="fleet-toolbar">
            <span className="muted">
              最近查询：{observed || "等待查询"}
              {error ? " · 查询中断，以下为上次状态" : ""}
            </span>
            <button
              onClick={() => void refresh().catch((e) => setError(e.message))}
            >
              <RefreshCw size={16} />
              刷新工位
            </button>
          </div>
          <div className="fleet-grid">
            {stations.map((station) => (
              <section className="panel" key={station.id}>
                <div className="panel-heading">
                  <h2>{station.name}</h2>
                  <Activity size={20} />
                </div>
                <div className="fleet-card-body">
                  <span
                    className={`badge ${station.status === "online" && !error ? "green" : "orange"}`}
                  >
                    {error
                      ? "状态过期"
                      : station.status === "online"
                        ? "边缘已连接"
                        : "边缘不可用"}
                  </span>
                  <dl className="fact-list">
                    <div>
                      <dt>工位标识</dt>
                      <dd>{station.id}</dd>
                    </div>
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
                      <dt>告警</dt>
                      <dd>
                        {station.state
                          ? station.state.alert.active
                            ? "待处理"
                            : "无活动告警"
                          : "未知"}
                      </dd>
                    </div>
                    <div>
                      <dt>模拟产线</dt>
                      <dd>
                        {!station.state
                          ? "未知"
                          : station.state.line_control?.state === "stopped"
                            ? "已停线"
                            : station.state?.line_control?.state === "unknown"
                              ? "状态待确认"
                              : station.state?.line_control?.state === "pending"
                                ? "命令待反馈"
                                : station.state?.line_control
                                  ? "运行中"
                                  : "未启用"}
                      </dd>
                    </div>
                  </dl>
                  {(station.error || station.state?.capture_error) && (
                    <p className="notice small">
                      {station.error || station.state?.capture_error}
                    </p>
                  )}
                  <a
                    className="button primary"
                    href={`/stations/${station.id}/#monitor`}
                  >
                    进入工位
                    <ArrowRight size={16} />
                  </a>
                </div>
              </section>
            ))}
          </div>
          <p className="muted small">
            切换工位不会暂停采集。各工位的基线、模型配置、会话、草稿和证据互相隔离。
          </p>
        </>
      )}
    </main>
  );
}
