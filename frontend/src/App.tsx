import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bell,
  CheckCircle2,
  ChevronRight,
  Cpu,
  Files,
  FlaskConical,
  Layers,
  LayoutDashboard,
  Menu,
  Settings2,
  X,
  Zap,
} from "lucide-react";
import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { AccessProvider, useAccess } from "./AccessContext";
import { ApiScope, useApi } from "./ApiScope";
import { PageSkeleton, type SkeletonVariant } from "./Skeleton";
import "./styles.css";
import type { Incident, State } from "./types";

const BaselinePage = lazy(() =>
  import("./BaselinePage").then((m) => ({ default: m.BaselinePage })),
);
const CompositionPanel = lazy(() =>
  import("./CompositionPanel").then((m) => ({ default: m.CompositionPanel })),
);
const DatasetPanel = lazy(() =>
  import("./DatasetPanel").then((m) => ({ default: m.DatasetPanel })),
);
const EvaluationPage = lazy(() =>
  import("./EvaluationPage").then((m) => ({ default: m.EvaluationPage })),
);
const ModelPage = lazy(() =>
  import("./ModelPage").then((m) => ({ default: m.ModelPage })),
);
const MonitorPage = lazy(() =>
  import("./MonitorPage").then((m) => ({ default: m.MonitorPage })),
);
const ReviewPage = lazy(() =>
  import("./ReviewPage").then((m) => ({ default: m.ReviewPage })),
);
const ReviewStudyPanel = lazy(() =>
  import("./ReviewStudyPanel").then((m) => ({ default: m.ReviewStudyPanel })),
);
const SettingsPage = lazy(() =>
  import("./SettingsPage").then((m) => ({ default: m.SettingsPage })),
);

const pageSkeletonVariant = (page: string): SkeletonVariant => {
  if (page === "monitor") return "monitor";
  if (page === "review" || page === "lab/review") return "review";
  if (page === "models" || page === "settings") return "cards";
  return "table";
};

const productionPages = [
  { id: "monitor", name: "监测工作台", icon: LayoutDashboard },
  { id: "review", name: "事件复核", icon: Files },
  { id: "baseline", name: "基线与漂移", icon: Layers },
  { id: "models", name: "本地模型", icon: Cpu },
  { id: "settings", name: "采集与维护", icon: Settings2 },
];
const labPages = [
  { id: "lab/datasets", name: "样本与回放", icon: Files },
  { id: "lab/composition", name: "数据集编排", icon: Layers },
  { id: "lab/evaluation", name: "回放评估", icon: BarChart3 },
  { id: "lab/study", name: "复核研究", icon: FlaskConical },
  { id: "lab/baseline", name: "实验基线", icon: Layers },
  { id: "lab/review", name: "实验事件", icon: Files },
];
const pageKey = (route: string) =>
  route
    .split("?")[0]
    .split("/")
    .slice(0, route.startsWith("lab/") ? 2 : 1)
    .join("/");
const canonicalRoute = (route: string) =>
  route
    .replace(/^evaluation(?=\?|$)/, "lab/evaluation")
    .replace(/^settings\/data(?=\?|$)/, "lab/datasets")
    .replace(/^models\/vision(?=\?|$)/, "settings/vision");
type AppProps = {
  stationName?: string;
  role?: string;
  accountLogin?: boolean;
  remoteMode?: boolean;
  fleetMode?: boolean;
  logout?: () => Promise<void>;
};

export default function App(props: AppProps) {
  const access = useAccess();
  const labAllowed = access.capabilities?.lab === true;
  const normalize = (hash: string) => {
    const value = canonicalRoute(hash);
    return [...productionPages, ...(labAllowed ? labPages : [])].some(
      (p) => p.id === pageKey(value),
    )
      ? value
      : "monitor";
  };
  const [route, setRoute] = useState(() => normalize(location.hash.slice(1)));
  useEffect(() => {
    const sync = () => {
      const next = normalize(location.hash.slice(1));
      if (location.hash !== `#${next}`)
        history.replaceState(null, "", `#${next}`);
      setRoute(next);
      window.scrollTo({ top: 0, behavior: "instant" });
    };
    sync();
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, [labAllowed]);
  const navigate = (next: string) => {
    location.hash = normalize(next);
  };
  const isLab = labAllowed && route.startsWith("lab/");
  return (
    <ApiScope.Provider value={isLab ? "/lab" : ""}>
      <Workspace
        key={isLab ? "lab" : "production"}
        {...props}
        route={route}
        navigate={navigate}
        isLab={isLab}
        labAllowed={labAllowed}
      />
    </ApiScope.Provider>
  );
}

function Workspace({
  stationName,
  remoteMode = false,
  fleetMode = false,
  logout,
  role = "admin",
  accountLogin = false,
  route,
  navigate,
  isLab,
  labAllowed,
}: AppProps & {
  route: string;
  navigate: (route: string) => void;
  isLab: boolean;
  labAllowed: boolean;
}) {
  const { api } = useApi();
  const access = useAccess();
  const page = pageKey(route);
  const pages = isLab ? labPages : productionPages;
  const [state, setState] = useState<State | null>(null),
    [incidents, setIncidents] = useState<Incident[]>([]);
  const [offline, setOffline] = useState(""),
    [error, setError] = useState(""),
    [toast, setToast] = useState("");
  const [busy, setBusy] = useState(false),
    [menu, setMenu] = useState(false);
  const query = new URLSearchParams(route.split("?")[1]);
  const event = query.get("event");
  const requestedEvent =
    event && /^[1-9][0-9]*$/.test(event) && Number.isSafeInteger(Number(event))
      ? Number(event)
      : undefined;
  const session = query.get("session");
  const requestedSession =
    session && /^[a-zA-Z0-9]{1,100}$/.test(session) ? session : undefined;
  const [selectedEvent, setSelectedEvent] = useState(requestedEvent);
  const [selectedSession, setSelectedSession] = useState(requestedSession);
  useEffect(() => {
    if (requestedEvent !== undefined) {
      setSelectedEvent(requestedEvent);
      setSelectedSession(requestedSession);
    }
  }, [route]);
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

  useEffect(() => setMenu(false), [route]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 4500);
    return () => clearTimeout(timer);
  }, [toast]);
  const openReview = (id?: number) => {
    setSelectedEvent(id);
    setSelectedSession(undefined);
    navigate(`${isLab ? "lab/" : ""}review`);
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
  const title = pages.find((p) => p.id === page)?.name;
  const edgeModel = state?.model;
  const edgeModelShort = edgeModel?.name.includes("4b")
    ? "Spark-X2.5-4B"
    : edgeModel?.name.includes("1.7b")
      ? "Spark-X2.5-1.7B"
      : edgeModel?.name || "Spark-X2.5";
  const edgeLoaded =
    edgeModel?.loaded?.find((m) => m.name === edgeModel.name) ??
    edgeModel?.loaded?.[0];
  const edgeVramGiB =
    edgeLoaded?.size_vram && edgeLoaded.size_vram > 0
      ? `${(edgeLoaded.size_vram / 1024 ** 3).toFixed(1)} GiB`
      : edgeLoaded?.size && edgeLoaded.size > 0
        ? `${(edgeLoaded.size / 1024 ** 3).toFixed(1)} GiB`
        : "";
  const edgeModelStatus = edgeModel?.pending
    ? "端侧推理中"
    : edgeModel?.connected
      ? "端侧就绪"
      : "模型未启动";
  return (
    <AccessProvider
      value={
        isLab
          ? {
              ...access,
              profile: "lab",
              capabilities: state?.capabilities ?? {},
            }
          : access
      }
    >
      <div
        className={`app-shell ${isLab ? "lab-workspace" : ""} ${menu ? "menu-open" : ""}`}
      >
        <a
          className="skip-link"
          href="#main"
          onClick={(e) => {
            e.preventDefault();
            document.getElementById("main")?.focus();
          }}
        >
          跳到工作区
        </a>
        <aside className="sidebar">
          <a
            href="#monitor"
            className="brand"
            onClick={() => navigate("monitor")}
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
            <span>{isLab ? "LAB" : remoteMode ? "EDGE" : "LOCAL"}</span>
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
                  {isLab
                    ? "研发实验台 · 固定回放"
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
            {pages.map((p) => (
              <button
                key={p.id}
                aria-current={page === p.id ? "page" : undefined}
                onClick={() => navigate(p.id)}
              >
                <p.icon size={18} />
                <span>{p.name}</span>
                {p.id.endsWith("review") && pending > 0 && <b>{pending}</b>}
              </button>
            ))}
          </nav>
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
              {labAllowed ? (
                <div
                  className="workspace-switch"
                  role="group"
                  aria-label="工作区切换"
                >
                  <button
                    aria-pressed={!isLab}
                    onClick={() => navigate("monitor")}
                  >
                    产线监测
                  </button>
                  <button
                    aria-pressed={isLab}
                    onClick={() => navigate("lab/datasets")}
                  >
                    研发实验台
                  </button>
                </div>
              ) : (
                <strong>产线监测</strong>
              )}
            </div>
            <div className="topbar-right">
              {!isLab && edgeModel && (
                <button
                  type="button"
                  className={`edge-pill ${edgeModel.pending ? "busy" : edgeModel.connected ? "ready" : "idle"}`}
                  title={`本机端侧服务 ${edgeModel.endpoint}${edgeModel.details?.quantization_level ? ` · ${edgeModel.details.quantization_level}` : ""}${edgeLoaded?.context_length ? ` · ctx ${edgeLoaded.context_length}` : ""}`}
                  onClick={() => navigate("models")}
                >
                  <Cpu size={14} />
                  <span>{edgeModelShort}</span>
                  <span className="edge-pill-sep">·</span>
                  <span>{edgeModelStatus}</span>
                  {edgeVramGiB && (
                    <>
                      <span className="edge-pill-sep">·</span>
                      <span className="edge-pill-vram">{edgeVramGiB}</span>
                    </>
                  )}
                </button>
              )}
              <span className={`connection ${offline ? "text-error" : ""}`}>
                <span className={`status-dot ${offline ? "" : "live"}`} />
                {offline ? "服务离线" : !state ? "正在连接" : "已连接"}
              </span>
              <button
                className="icon-button"
                aria-label="查看待复核事件"
                onClick={() => openReview()}
              >
                <Bell size={18} />
                {pending > 0 && <i className="notification-dot" />}
              </button>
            </div>
          </header>
          <main id="main" tabIndex={-1} className={busy ? "is-busy" : ""}>
            {state?.maintenance_busy && (
              <div className="notice" role="status">
                存储维护进行中
              </div>
            )}
            {offline && (
              <div role="alert" className="notice danger">
                <AlertTriangle size={16} />
                无法连接工位服务，当前数据可能已过期。{offline}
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
                采集失败：{state.capture_error}
              </div>
            )}
            {state?.model.review_error && (
              <div role="alert" className="notice danger">
                模型复核未完成：{state.model.review_error}
              </div>
            )}
            {!state ? (
              <PageSkeleton
                variant={pageSkeletonVariant(page)}
                label="正在连接工作站…"
              />
            ) : (
              <Suspense
                fallback={
                  <PageSkeleton
                    variant={pageSkeletonVariant(page)}
                    label={`正在加载${title ?? "页面"}…`}
                  />
                }
              >
                {["lab/datasets", "lab/composition", "lab/study"].includes(
                  page,
                ) && (
                  <div className="page-heading">
                    <h1>{title}</h1>
                  </div>
                )}
                {page === "monitor" && (
                  <MonitorPage
                    state={state}
                    incidents={incidents}
                    act={act}
                    openReview={openReview}
                  />
                )}
                {(page === "review" || page === "lab/review") && (
                  <ReviewPage
                    state={state}
                    act={act}
                    initialId={selectedEvent}
                    initialSession={selectedSession}
                    onOpened={() => setSelectedEvent(undefined)}
                  />
                )}
                {(page === "baseline" || page === "lab/baseline") && (
                  <BaselinePage state={state} act={act} />
                )}
                {page === "lab/evaluation" && (
                  <EvaluationPage
                    state={state}
                    navigate={navigate}
                    requestedSection={route.split("/")[2]?.split("?")[0]}
                  />
                )}
                {page === "lab/datasets" && (
                  <DatasetPanel state={state} act={act} />
                )}
                {page === "lab/composition" && (
                  <CompositionPanel state={state} />
                )}
                {page === "lab/study" && <ReviewStudyPanel />}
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
              </Suspense>
            )}
          </main>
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
    </AccessProvider>
  );
}
