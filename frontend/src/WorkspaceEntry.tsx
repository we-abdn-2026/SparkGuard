import { ArrowRight, LogOut, RefreshCw, Server } from "lucide-react";
import { Suspense, lazy, useEffect, useState } from "react";
import { AccessProvider, type Access as AccessMetadata } from "./AccessContext";
import { PathAccessContext, type PathCapabilities } from "./PathAccessContext";
import { PageSkeleton } from "./Skeleton";
import { api, stationScope } from "./api";
import { control, type Station } from "./fleetApi";
import "./styles.css";

const App = lazy(() => import("./App"));
const FleetGuide = lazy(() =>
  import("./FleetGuide").then((m) => ({ default: m.FleetGuide })),
);
const FleetInbox = lazy(() =>
  import("./FleetInbox").then((m) => ({ default: m.FleetInbox })),
);
const FleetModelPanel = lazy(() =>
  import("./FleetModelPanel").then((m) => ({ default: m.FleetModelPanel })),
);
const FleetPage = lazy(() =>
  import("./FleetPage").then((m) => ({ default: m.FleetPage })),
);
const RemoteAdminPanel = lazy(() =>
  import("./RemoteAdminPanel").then((m) => ({ default: m.RemoteAdminPanel })),
);

type Access = AccessMetadata & {
  paths?: PathCapabilities;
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
  const fleetTabs = ["stations", "inbox", "accounts", "models", "guide"];
  const [tab, setTab] = useState(() => {
    const value = location.hash.slice(1).split("?")[0];
    return fleetTabs.includes(value) ? value : "stations";
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [observed, setObserved] = useState("");
  const refresh = async () => {
    const next = await control<Access>("access");
    if (stationScope && next.authenticated && next.mode === "fleet") {
      next.paths = undefined;
      next.capabilities = {};
      next.profile = undefined;
      try {
        const stationAccess = await api<Access>("/access");
        next.paths = stationAccess.paths;
        next.profile = stationAccess.profile;
        next.capabilities = stationAccess.capabilities;
      } catch {
        // Keep path inputs closed when this station's boundary is unavailable.
      }
    }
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
  useEffect(() => {
    const onHash = () => {
      const value = location.hash.slice(1).split("?")[0];
      setTab(fleetTabs.includes(value) ? value : "stations");
    };
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);

  const selectedId = stationScope.split("/")[2];
  const selected = stations.find((station) => station.id === selectedId);
  const isAdmin = !access?.user || access.user.role === "admin";
  const activeTab =
    (tab === "models" && !isAdmin) ||
    (tab === "accounts" &&
      !(access?.account_login && access.user?.role === "admin"))
      ? "stations"
      : tab;
  const selectTab = (value: string) => {
    setTab(value);
    location.hash = `#${value}`;
  };
  useEffect(() => {
    if (!access?.authenticated || access.mode !== "fleet" || selectedId) return;
    if (activeTab !== tab) {
      setTab("stations");
      history.replaceState(null, "", "#stations");
    } else if (location.hash !== `#${activeTab}`) {
      history.replaceState(null, "", `#${activeTab}`);
    }
  }, [access?.authenticated, access?.mode, activeTab, tab]);

  if (access?.authenticated && (access.mode !== "fleet" || selectedId)) {
    if (!access.profile)
      return (
        <main className="fleet-shell">
          <p role="alert">工位访问能力尚未核验，等待重新连接。</p>
          <a href="/#stations">返回工位总览</a>
        </main>
      );
    const content = (
      <AccessProvider value={access}>
        <Suspense
          fallback={
            <main className="fleet-shell">
              <PageSkeleton variant="monitor" label="正在加载工作台…" />
            </main>
          }
        >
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
        </Suspense>
      </AccessProvider>
    );
    return (
      <PathAccessContext.Provider value={access.paths}>
        {content}
      </PathAccessContext.Provider>
    );
  }

  const content = (
    <main className="fleet-shell">
      <div className="page-heading">
        <div>
          <h1>
            {access?.authenticated
              ? ({
                  stations: "工位总览",
                  models: "集中模型维护",
                  accounts: "账号与操作记录",
                  guide: "部署与操作引导",
                  inbox: "集中异常与待办",
                }[activeTab] ?? "工位总览")
              : "连接工作空间"}
          </h1>
        </div>
        {access?.authenticated && (
          <button
            onClick={async () => {
              try {
                await control("access/logout", {});
                setTab("stations");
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
      {!access && !error && (
        <PageSkeleton variant="cards" label="正在检查工作空间…" />
      )}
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
                    onClick={() => selectTab("stations")}
                    aria-pressed={activeTab === "stations"}
                  >
                    工位总览
                  </button>
                  <button
                    onClick={() => selectTab("inbox")}
                    aria-pressed={activeTab === "inbox"}
                  >
                    集中异常与待办
                  </button>
                  {access.account_login && access.user?.role === "admin" && (
                    <button
                      onClick={() => selectTab("accounts")}
                      aria-pressed={activeTab === "accounts"}
                    >
                      账号与操作记录
                    </button>
                  )}
                  {(!access.user || access.user.role === "admin") && (
                    <button
                      onClick={() => selectTab("models")}
                      aria-pressed={activeTab === "models"}
                    >
                      集中模型维护
                    </button>
                  )}
                  <button
                    onClick={() => selectTab("guide")}
                    aria-pressed={activeTab === "guide"}
                  >
                    部署与操作引导
                  </button>
                </div>
              }
            </div>
          }
          <Suspense
            fallback={
              <PageSkeleton variant="cards" label="正在加载集中运维模块…" />
            }
          >
            {activeTab === "inbox" ? (
              <FleetInbox
                stations={stations}
                stale={!!error}
                canManage={!access.user || access.user.role === "admin"}
                open={selectTab}
              />
            ) : activeTab === "guide" ? (
              <FleetGuide
                stations={stations}
                stale={!!error}
                accountLogin={!!access.account_login}
                open={selectTab}
              />
            ) : activeTab === "models" &&
              (!access.user || access.user.role === "admin") ? (
              <FleetModelPanel stations={stations} />
            ) : activeTab === "accounts" && access.user?.role === "admin" ? (
              <RemoteAdminPanel />
            ) : (
              <FleetPage
                stations={stations}
                stale={!!error}
                refresh={refresh}
                canManage={!access.user || access.user.role === "admin"}
              />
            )}
          </Suspense>
        </>
      )}
    </main>
  );
  return (
    <PathAccessContext.Provider value={access?.paths}>
      {content}
    </PathAccessContext.Provider>
  );
}
