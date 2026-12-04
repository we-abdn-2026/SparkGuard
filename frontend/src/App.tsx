import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Cpu,
  LayoutDashboard,
  Files,
  Layers,
  Settings2,
  Zap,
  ArrowUpRight,
  CircleHelp,
  Bell,
  ChevronRight,
  AlertTriangle,
  X,
  Menu,
  CheckCircle2,
  BarChart3,
} from "lucide-react";
import { api } from "./api";
import type { Incident, State } from "./types";
import { MonitorPage } from "./MonitorPage";
import { ReviewPage } from "./ReviewPage";
import { BaselinePage } from "./BaselinePage";
import { ModelPage } from "./ModelPage";
import { SettingsPage } from "./SettingsPage";
import { EvaluationPage } from "./EvaluationPage";
import "./styles.css";
import { useAccess } from "./AccessContext";

const pages = [
  { id: "monitor", name: "监测工作台", sub: "Monitor", icon: LayoutDashboard },
  { id: "review", name: "事件复核", sub: "Evidence", icon: Files },
  { id: "baseline", name: "基线与漂移", sub: "Baseline", icon: Layers },
  { id: "evaluation", name: "回放评估", sub: "Evaluation", icon: BarChart3 },
  { id: "models", name: "本地模型", sub: "Models", icon: Cpu },
  { id: "settings", name: "采集与维护", sub: "Workspace", icon: Settings2 },
];
const canonicalRoute = (route: string) =>
  route.replace(/^models\/vision(?=\?|$)/, "settings/vision");

export default function App({
  stationName,
  remoteMode = false,
  fleetMode = false,
  logout,
  role = "admin",
  accountLogin = false,
}: {
  stationName?: string;
  role?: string;
  accountLogin?: boolean;
  remoteMode?: boolean;
  fleetMode?: boolean;
  logout?: () => Promise<void>;
}) {
  const { profile = "workstation" } = useAccess();
  const visiblePages = pages.filter((p) =>
    profile === "edge"
      ? p.id !== "evaluation"
      : profile === "lab"
        ? !["monitor", "models"].includes(p.id)
        : true,
  );
  const defaultPage = profile === "lab" ? "evaluation" : "monitor";
  const initial = canonicalRoute(location.hash.slice(1));
  const [route, setRoute] = useState(
    visiblePages.some((p) => p.id === initial.split("/")[0].split("?")[0])
      ? initial
      : defaultPage,
  );
  const page = route.split("/")[0].split("?")[0];
  const [state, setState] = useState<State | null>(null),
    [incidents, setIncidents] = useState<Incident[]>([]);
  const [offline, setOffline] = useState(""),
    [error, setError] = useState(""),
    [toast, setToast] = useState("");
  const [busy, setBusy] = useState(false),
    [menu, setMenu] = useState(false),
    [selectedEvent, setSelectedEvent] = useState<number | undefined>(() => {
      const value = new URLSearchParams(initial.split("?")[1]).get("event");
      return value &&
        /^[1-9][0-9]*$/.test(value) &&
        Number.isSafeInteger(Number(value))
        ? Number(value)
        : undefined;
    });
  const [selectedSession, setSelectedSession] = useState<string | undefined>(
    () => {
      const value = new URLSearchParams(initial.split("?")[1]).get("session");
      return value && /^[a-zA-Z0-9]{1,100}$/.test(value) ? value : undefined;
    },
  );
  const busyRef = useRef(false);
  const stateRef = useRef<State | null>(null);
  const incidentRevision = useRef("");
  const refreshSequence = useRef(0);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const sequence = ++refreshSequence.current;
    const cached = stateRef.current;
    const payload = await api<
      Omit<State, "history"> & { history?: State["history"] }
    >(
      cached
        ? `/state?history_token=${encodeURIComponent(cached.history_token)}`
        : "/state",
      "GET",
      undefined,
      signal,
    );
    if (sequence !== refreshSequence.current || signal?.aborted) return;
    const next: State = {
      ...payload,
      history: payload.history ?? cached?.history ?? [],
    };
    stateRef.current = next;
    setState(next);
    setOffline("");
    const revision = `${next.session}:${next.event_revision}`;
    if (incidentRevision.current !== revision) {
      const items = await api<Incident[]>(
        `/sessions/${next.session}/incidents`,
        "GET",
        undefined,
        signal,
      );
      if (sequence !== refreshSequence.current || signal?.aborted) return;
      setIncidents(items);
      incidentRevision.current = revision;
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        await refresh(controller.signal);
      } catch (e) {
        if (!controller.signal.aborted) setOffline((e as Error).message);
      }
      if (!controller.signal.aborted) timer = setTimeout(tick, 900);
    };
    void tick();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [refresh]);
  useEffect(() => {
    const listener = () => {
      const id = canonicalRoute(location.hash.slice(1));
      if (id !== location.hash.slice(1))
        history.replaceState(null, "", `#${id}`);
      if (visiblePages.some((p) => p.id === id.split("/")[0].split("?")[0])) {
        const query = new URLSearchParams(id.split("?")[1]);
        const event = query.get("event"),
          session = query.get("session");
        if (
          event &&
          /^[1-9][0-9]*$/.test(event) &&
          Number.isSafeInteger(Number(event))
        ) {
          setSelectedEvent(Number(event));
          setSelectedSession(
            session && /^[a-zA-Z0-9]{1,100}$/.test(session)
              ? session
              : undefined,
          );
        }
        setRoute(id);
        setMenu(false);
        window.scrollTo({ top: 0, behavior: "instant" });
      } else {
        history.replaceState(null, "", `#${defaultPage}`);
        setRoute(defaultPage);
      }
    };
    listener();
    addEventListener("hashchange", listener);
    return () => removeEventListener("hashchange", listener);
  }, [profile]);
  useEffect(() => {
    if (toast) {
      const timer = setTimeout(() => setToast(""), 4500);
      return () => clearTimeout(timer);
    }
  }, [toast]);
  const navigate = (id: string) => {
    id = canonicalRoute(id);
    if (!visiblePages.some((p) => p.id === id.split("/")[0].split("?")[0]))
      id = defaultPage;
    location.hash = id;
    setRoute(id);
    setMenu(false);
    window.scrollTo({ top: 0, behavior: "instant" });
  };
  const openReview = (id?: number) => {
    setSelectedSession(undefined);
    setSelectedEvent(id);
    navigate("review");
  };
  const act = async (
    path: string,
    body?: unknown,
    message?: string,
    method = "POST",
  ) => {
    if (busyRef.current) return false;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setToast("");
    try {
      await api(path, method, body);
      await refresh();
      if (message) setToast(message);
      return true;
    } catch (e) {
      setError((e as Error).message);
      try {
        await refresh();
      } catch (refreshError) {
        setOffline((refreshError as Error).message);
      }
      return false;
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  const pending = incidents.filter((e) => !e.assessment).length;
  return (
    <div className={`app-shell ${menu ? "menu-open" : ""}`}>
      <a
        className="skip-link"
        href="#main"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        跳到工作区
      </a>
      <aside className="sidebar">
        <a
          href={`#${defaultPage}`}
          className="brand"
          onClick={() => navigate(defaultPage)}
        >
          <span className="brand-symbol">
            <Zap size={22} fill="currentColor" />
          </span>
          <span>
            Spark<span className="brand-light">Guard</span>
            <small>VISION OPERATIONS</small>
          </span>
        </a>
        <div className="workspace-label">
          工作空间{" "}
          <span>
            {profile === "lab"
              ? "LAB"
              : profile === "edge" || remoteMode
                ? "EDGE"
                : "LOCAL"}
          </span>
        </div>
        {fleetMode ? (
          <a
            className="station-switch"
            href="/#stations"
            aria-label="返回集中总览"
          >
            <span className="station-icon">
              <Activity size={18} />
            </span>
            <div>
              {stationName || state?.station?.name || "视觉质检工位"}
              <small>返回集中总览</small>
            </div>
            <ChevronRight size={14} />
          </a>
        ) : (
          <div className="station-switch">
            <span className="station-icon">
              <Activity size={18} />
            </span>
            <div>
              {stationName || state?.station?.name || "视觉质检工位"}
              <small>
                {profile === "lab"
                  ? "离线实验台 · 固定回放"
                  : `${remoteMode ? "边缘工位" : "本机工位"} · 视觉监测`}
              </small>
            </div>
          </div>
        )}
        {remoteMode && logout && (
          <button
            className="fleet-back"
            onClick={() => void logout().catch((e) => setError(e.message))}
          >
            退出登录
          </button>
        )}
        <div className="nav-label">WORKSPACE</div>
        <nav aria-label="主导航">
          {visiblePages.map((p) => (
            <button
              key={p.id}
              aria-current={page === p.id ? "page" : undefined}
              onClick={() => navigate(p.id)}
            >
              <p.icon size={18} />
              <span>{p.name}</span>
              {p.id === "review" && pending > 0 ? <b>{pending}</b> : null}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="local-card">
            <span className={`status-dot ${offline ? "" : "live"}`} />
            <span>
              端侧服务
              <small>
                {offline
                  ? "连接中断"
                  : !state
                    ? "正在连接"
                    : "边缘运行 · 数据保留在工位"}
              </small>
            </span>
            <ArrowUpRight size={14} />
          </div>
          <button
            className="help-link"
            onClick={() =>
              navigate(profile === "lab" ? "settings/data" : "settings/guide")
            }
          >
            <CircleHelp size={16} />
            {profile === "lab" ? "离线样本与回放" : "运行与使用说明"}
          </button>
          <div className="sidebar-version">
            <span>{remoteMode ? "远程访问 · 独立边缘" : "本地工作台"}</span>
          </div>
        </div>
      </aside>
      {menu && (
        <button
          aria-label="关闭导航"
          className="menu-scrim"
          onClick={() => setMenu(false)}
        />
      )}
      <div className="workspace">
        <header className="topbar">
          <div>
            <button
              className="icon-button mobile-menu"
              aria-label="打开导航"
              onClick={() => setMenu(true)}
            >
              <Menu size={20} />
            </button>
            <span className="breadcrumb">
              工作空间 <ChevronRight size={13} />
              <strong>{pages.find((p) => p.id === page)?.name}</strong>
            </span>
          </div>
          <div className="topbar-right">
            <span className={`connection ${offline ? "text-error" : ""}`}>
              <span className={`status-dot ${offline ? "" : "live"}`} />
              {offline
                ? "服务离线"
                : !state
                  ? "正在连接工位服务"
                  : "工位服务已连接"}
            </span>
            <span className="topbar-divider" />
            <button
              className="icon-button"
              aria-label="查看待复核事件"
              onClick={() => openReview()}
            >
              <Bell size={18} />
              {pending > 0 && <i className="notification-dot" />}
            </button>
            <span className="avatar">SG</span>
          </div>
        </header>
        <main id="main" tabIndex={-1} className={busy ? "is-busy" : ""}>
          {remoteMode && role !== "admin" && (
            <p className="notice">
              {role === "viewer"
                ? "当前为查看权限，操作区只读。"
                : "当前为操作权限；部署与维护设置由管理员管理。"}
            </p>
          )}
          <>
            {state?.maintenance_busy && (
              <div className="notice" role="status">
                工作空间维护进行中。状态仍可查看，新的保存、采集和模型操作需等待完成。
              </div>
            )}
            {offline && (
              <div role="alert" className="notice danger">
                <AlertTriangle size={16} />
                无法连接工位服务，当前数据显示可能已过期。{offline}
              </div>
            )}
            {error && (
              <div role="alert" className="notice danger">
                <AlertTriangle size={16} />
                {error}
                <button
                  className="icon-button"
                  aria-label="关闭错误"
                  onClick={() => setError("")}
                >
                  <X size={14} />
                </button>
              </div>
            )}
            {state?.capture_error && (
              <div role="alert" className="notice danger">
                采集失败：{state.capture_error}。当前画面为最后一次成功采样。
              </div>
            )}
            {state?.model.review_error && (
              <div role="alert" className="notice danger">
                模型复核未完成：{state.model.review_error}
              </div>
            )}
            {!state ? (
              <div className="empty-state">
                <Activity size={38} />
                <h1>连接本地工作站</h1>
                <p>正在加载采集状态与证据记录…</p>
              </div>
            ) : (
              <>
                {page === "monitor" && (
                  <MonitorPage
                    state={state}
                    incidents={incidents}
                    act={act}
                    openReview={openReview}
                  />
                )}
                {page === "review" && (
                  <ReviewPage
                    state={state}
                    act={act}
                    initialId={selectedEvent}
                    initialSession={selectedSession}
                    onOpened={() => setSelectedEvent(undefined)}
                  />
                )}
                {page === "baseline" && (
                  <BaselinePage state={state} act={act} />
                )}
                {page === "evaluation" && <EvaluationPage state={state} />}
                {page === "models" && (
                  <ModelPage
                    state={state}
                    act={act}
                    navigate={navigate}
                    requestedSection={route.split("/")[1]?.split("?")[0]}
                  />
                )}
                {page === "settings" && (
                  <SettingsPage
                    state={state}
                    act={act}
                    navigate={navigate}
                    requestedSection={route.split("/")[1]?.split("?")[0]}
                    showRemoteAdmin={
                      remoteMode &&
                      !fleetMode &&
                      accountLogin &&
                      role === "admin"
                    }
                  />
                )}
              </>
            )}
          </>
        </main>
        <footer className="app-footer">
          <span>
            <span className="status-dot live" />
            Spark Guard · 工业视觉旁路复核
          </span>
          <span>观测 → 证据 → 人工核验</span>
        </footer>
      </div>
      {toast && (
        <div role="status" className="toast">
          <CheckCircle2 size={17} />
          {toast}
        </div>
      )}
      {busy && (
        <div className="request-progress" role="status">
          正在处理…
        </div>
      )}
    </div>
  );
}
