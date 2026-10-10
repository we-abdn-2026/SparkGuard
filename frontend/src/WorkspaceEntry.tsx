import { useEffect, useState } from "react";
import { ArrowRight, LogOut, RefreshCw, Server } from "lucide-react";
import App from "./App";
import { FleetModelPanel } from "./FleetModelPanel";
import { FleetGuide } from "./FleetGuide";
import { FleetInbox } from "./FleetInbox";
import { FleetOperations } from "./FleetOperations";
import { FleetReleasePanel } from "./FleetReleasePanel";
import { RemoteAdminPanel } from "./RemoteAdminPanel";
import { FleetPage, control, type Station } from "./FleetPage";
import { stationScope } from "./api";
import "./styles.css";

type Access = {
  mode: "local" | "edge" | "fleet";
  authenticated: boolean;
  station_id: string | null;
  account_login?: boolean;
  user?: { username: string; role: string } | null;
};
export default function WorkspaceEntry() {
  const [access, setAccess] = useState<Access | null>(null);
  const [stations, setStations] = useState<Station[]>([]);
  const [key, setKey] = useState("");
  const [username, setUsername] = useState("");
  const [tab, setTab] = useState("stations");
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
        role={access.user?.role ?? "admin"}
        accountLogin={!!access.account_login}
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
          <h1>
            {access?.authenticated
              ? ({
                  stations: "工位总览",
                  models: "集中模型维护",
                  accounts: "账号与操作记录",
                  guide: "部署与操作引导",
                  inbox: "集中异常与待办",
                  operations: "集中运维",
                  releases: "模型分批发布",
                }[tab] ?? "工位总览")
              : "连接工作空间"}
          </h1>
          <p>
            {access?.authenticated
              ? "查看边缘状态，进入独立工位处理采集、模型与证据。"
              : access?.account_login
                ? "使用个人账号进入工作空间。"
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
                await control(
                  "access/login",
                  access.account_login ? { username, password: key } : { key },
                );
                setKey("");
                await refresh();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            {access.account_login && (
              <label>
                账号名称
                <input
                  autoComplete="username"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  maxLength={48}
                  required
                />
              </label>
            )}
            <label>
              {access.account_login ? "登录密码" : "访问密钥"}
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
          {
            <div className="fleet-toolbar">
              <span className="muted">
                {access.user?.username ?? "兼容密钥登录"} ·{" "}
                {
                  {
                    viewer: "查看权限",
                    operator: "操作权限",
                    admin: "管理权限",
                  }[access.user?.role ?? "admin"]
                }
              </span>
              {
                <div className="fleet-actions">
                  <button
                    onClick={() => setTab("stations")}
                    aria-pressed={tab === "stations"}
                  >
                    工位总览
                  </button>
                  <button
                    onClick={() => setTab("inbox")}
                    aria-pressed={tab === "inbox"}
                  >
                    集中异常与待办
                  </button>
                  {access.account_login && access.user?.role === "admin" && (
                    <button
                      onClick={() => setTab("accounts")}
                      aria-pressed={tab === "accounts"}
                    >
                      账号与操作记录
                    </button>
                  )}
                  {(!access.user || access.user.role === "admin") && (
                    <button
                      onClick={() => setTab("releases")}
                      aria-pressed={tab === "releases"}
                    >
                      模型分批发布
                    </button>
                  )}
                  {(!access.user || access.user.role === "admin") && (
                    <button
                      onClick={() => setTab("operations")}
                      aria-pressed={tab === "operations"}
                    >
                      集中运维
                    </button>
                  )}
                  {(!access.user || access.user.role === "admin") && (
                    <button
                      onClick={() => setTab("models")}
                      aria-pressed={tab === "models"}
                    >
                      集中模型维护
                    </button>
                  )}
                  <button
                    onClick={() => setTab("guide")}
                    aria-pressed={tab === "guide"}
                  >
                    部署与操作引导
                  </button>
                </div>
              }
            </div>
          }
          {tab === "releases" &&
          (!access.user || access.user.role === "admin") ? (
            <FleetReleasePanel stations={stations} />
          ) : tab === "operations" &&
            (!access.user || access.user.role === "admin") ? (
            <FleetOperations />
          ) : tab === "inbox" ? (
            <FleetInbox
              stations={stations}
              stale={!!error}
              canManage={!access.user || access.user.role === "admin"}
              open={setTab}
            />
          ) : tab === "guide" ? (
            <FleetGuide
              stations={stations}
              stale={!!error}
              accountLogin={!!access.account_login}
              open={setTab}
            />
          ) : tab === "models" &&
            (!access.user || access.user.role === "admin") ? (
            <FleetModelPanel stations={stations} />
          ) : tab === "accounts" && access.user?.role === "admin" ? (
            <RemoteAdminPanel />
          ) : (
            <FleetPage
              stations={stations}
              stale={!!error}
              refresh={refresh}
              canManage={!access.user || access.user.role === "admin"}
            />
          )}
        </>
      )}
    </main>
  );
}
