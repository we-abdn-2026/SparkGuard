import { useEffect, useState } from "react";
import { Cpu, Play, Square, RefreshCw, ShieldCheck } from "lucide-react";
import { Panel, Badge } from "./components";
import { api } from "./api";
import type { State } from "./types";
import type { Act } from "./MonitorPage";

const bytes = (value?: number | null) =>
  value == null ? "待测量" : `${(value / 1024 ** 3).toFixed(2)} GiB`;
const operations = {
  check: "正在校验部署文件",
  start: "正在校验、启动并导入模型",
  stop: "正在停止服务",
  connect: "正在核验连接",
};
export function ModelPage({ state, act }: { state: State; act: Act }) {
  const m = state.model;
  const [name, setName] = useState(m.name);
  const [endpoint, setEndpoint] = useState(m.endpoint);
  const [executable, setExecutable] = useState(m.executable);
  const [log, setLog] = useState({ text: "", path: "", error: "" });
  const [showLog, setShowLog] = useState(false);
  useEffect(() => {
    setName(m.name);
    setEndpoint(m.endpoint);
    setExecutable(m.executable);
  }, [m.name, m.endpoint, m.executable]);
  useEffect(() => {
    if (!showLog) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await api<{ text: string; path: string }>(
          "/model/logs",
          "GET",
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted) setLog({ ...next, error: "" });
      } catch (error) {
        if (!controller.signal.aborted)
          setLog((previous) => ({
            ...previous,
            error: (error as Error).message,
          }));
      }
      if (!controller.signal.aborted) timer = setTimeout(tick, 3000);
    };
    void tick();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [showLog]);
  const dirty =
    name !== m.name || endpoint !== m.endpoint || executable !== m.executable;
  const plan = m.runtime_plan;
  const busy = !!m.operation || m.pending;
  const status = m.operation
    ? operations[m.operation]
    : m.stale
      ? "健康状态已过期"
      : m.connected
        ? "官方模型已连接"
        : m.error
          ? "操作失败"
          : m.checked_at
            ? "服务未连接"
            : "尚未核验";
  return (
    <>
      <div className="page-heading">
        <div>
          <div className="eyebrow">LOCAL MODEL / DEPLOYMENT</div>
          <h1>本地模型</h1>
          <p>管理官方 Spark 模型与本机服务，查看当前部署和驻留状态。</p>
        </div>
        <Badge>
          <ShieldCheck size={13} />
          仅本机
        </Badge>
      </div>
      <div className="settings-grid model-grid">
        <Panel
          title="模型与服务"
          eyebrow="SPARK-X2.5"
          action={<Cpu size={19} />}
        >
          <div className="model-status">
            <Badge tone={m.connected ? "green" : ""}>{status}</Badge>
            <span className="muted small">
              {m.owned ? `本应用管理 · PID ${m.pid}` : "未持有服务进程"}
            </span>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void act(
                "/model/configure",
                { name, endpoint, executable },
                "模型选择已保存，重启应用后保留。",
              );
            }}
          >
            <label>
              模型名称
              <select
                aria-label="模型名称"
                value={name}
                onChange={(e) => setName(e.target.value)}
                disabled={busy || m.owned}
              >
                <option value="spark-drift:1.7b-q4">
                  Spark-X2.5 · 1.7B Q4 · 资源优先
                </option>
                <option value="spark-drift:4b-q4">
                  Spark-X2.5 · 4B Q4 · 需更多内存
                </option>
              </select>
            </label>
            <label>
              运行时可执行文件（可选）
              <input
                aria-label="运行时路径"
                value={executable}
                onChange={(e) => setExecutable(e.target.value)}
                disabled={busy || m.owned}
                placeholder="留空自动发现；或填写完整绝对路径"
              />
            </label>
            <p className="muted small">
              当前主机：{plan.label}。发现策略：
              {plan.source === "project_pinned"
                ? `项目固定 Ollama ${plan.pinned_version}`
                : plan.source === "explicit"
                  ? "指定可执行文件"
                  : "本机安装"}
              。
            </p>
            <label>
              本地服务
              <input
                required
                value={endpoint}
                onChange={(e) => setEndpoint(e.target.value)}
                disabled={busy || m.owned}
                placeholder="http://127.0.0.1:11435"
              />
            </label>
            <button type="submit" disabled={busy || !dirty || m.owned}>
              保存模型选择
            </button>
          </form>
          {dirty && (
            <p className="muted small">请先保存选择，再检查、启动或连接。</p>
          )}
          <div className="model-actions">
            <button
              disabled={busy || dirty}
              onClick={() =>
                void act(
                  "/model/check",
                  undefined,
                  "部署检查已开始。结果将在页面更新。",
                  "POST",
                )
              }
            >
              <ShieldCheck size={15} />
              检查部署条件
            </button>
            <button
              disabled={busy || dirty || m.owned || !plan.start_supported}
              onClick={() =>
                void act(
                  "/model/start",
                  undefined,
                  "模型服务正在后台启动。",
                  "POST",
                )
              }
            >
              <Play size={15} />
              启动本地服务
            </button>
            <button
              disabled={busy || !m.owned}
              onClick={() =>
                void act(
                  "/model/stop",
                  undefined,
                  "正在停止本应用的模型服务。",
                  "POST",
                )
              }
            >
              <Square size={15} />
              停止本地服务
            </button>
            <button
              disabled={busy || dirty}
              onClick={() =>
                void act(
                  "/model/connect",
                  { name, endpoint, executable },
                  "连接已重新核验。",
                  "POST",
                )
              }
            >
              <RefreshCw size={15} />
              核验连接
            </button>
          </div>
          {m.operation && (
            <p role="status" className="muted">
              {operations[m.operation]}；切换页面不取消操作。
            </p>
          )}
          {m.pending && (
            <p className="muted small">
              事件复核进行中，模型管理操作暂不可用。
            </p>
          )}
          {m.error && (
            <div role="alert" className="notice danger">
              {m.error}
            </div>
          )}
          {m.health_error && (
            <div className="notice danger">{m.health_error}</div>
          )}
          <p className="muted small">
            每 {m.health_interval_seconds} 秒后台核验；最近核验：
            {m.checked_at
              ? new Date(m.checked_at * 1000).toLocaleString("zh-CN")
              : "尚未执行"}
            。外部启动的服务可连接，页面不能停止它。
          </p>
          <p className="muted small">
            选择保存在本机，不自动启动服务。关闭应用会停止其创建的模型服务；关闭浏览器不会停止。
          </p>
        </Panel>
        <Panel title="部署条件" eyebrow="VERIFIED FILES">
          {!m.deployment ? (
            <p className="muted">
              点击“检查部署条件”校验运行时与所选 GGUF
              文件。首次启动也会重新校验。
            </p>
          ) : (
            <>
              <Badge tone={m.deployment.ready ? "green" : ""}>
                {m.deployment.ready ? "最近检查通过" : "部署条件不足"}
              </Badge>
              <dl className="fact-list">
                <div>
                  <dt>官方权重</dt>
                  <dd>
                    {m.deployment.weight_verified
                      ? "大小与 SHA-256 已核验"
                      : "缺失或校验失败"}
                  </dd>
                </div>
                <div>
                  <dt>运行时</dt>
                  <dd>
                    {m.deployment.runtime_cli
                      ? m.deployment.runtime_plan.integrity + "已检查"
                      : "不可用"}
                  </dd>
                </div>
                <div>
                  <dt>检查时间</dt>
                  <dd>
                    {new Date(m.deployment.checked_at * 1000).toLocaleString(
                      "zh-CN",
                    )}
                  </dd>
                </div>
              </dl>
              <p className="muted small model-path">
                {m.deployment.weight_path}
              </p>
              {m.deployment.runtime_error && (
                <p className="text-error small">{m.deployment.runtime_error}</p>
              )}
            </>
          )}
          <p className="muted small">{plan.guidance}</p>
          {plan.candidate && (
            <p className="muted small model-path">
              运行时候选：{plan.candidate}（候选路径不等于校验通过）
            </p>
          )}
          {plan.install_url && plan.source !== "project_pinned" && (
            <p>
              <a href={plan.install_url} target="_blank" rel="noreferrer">
                官方 {plan.system === "Darwin" ? "macOS" : plan.system} 安装说明
              </a>
            </p>
          )}
          <p className="muted small">缺少文件时在项目终端准备：</p>
          <pre className="model-log">
            {[
              ...plan.install_commands,
              `python scripts/download_model.py --size ${name === "spark-drift:4b-q4" ? "4b" : "1.7b"}`,
            ].join("\n")}
          </pre>
          <p className="muted small">
            Ollama 至少 {plan.minimum_version}，实际启动仍核验 Spark
            架构与官方权重。检查通过只证明当时文件可部署，不证明内存充足或推理成功。4B
            原权重与导入副本需预留至少约 6GB 磁盘。
          </p>
        </Panel>
        <Panel title="运行与资源" eyebrow="LIVE HEALTH">
          <dl className="fact-list">
            <div>
              <dt>服务元数据</dt>
              <dd>
                {m.connected
                  ? `Ollama ${m.details.runtime_version}`
                  : "尚未核验在线服务"}
              </dd>
            </div>
            <div>
              <dt>架构与量化</dt>
              <dd>
                {m.connected
                  ? `${m.details.family} · ${m.details.parameter_size} · ${m.details.quantization_level}`
                  : "—"}
              </dd>
            </div>
            <div>
              <dt>模型驻留</dt>
              <dd>
                {m.connected && m.resident_checked_at && !m.health_error
                  ? m.loaded.length
                    ? "所选模型已驻留"
                    : "所选模型未驻留"
                  : "状态未知"}
              </dd>
            </div>
            {m.connected &&
              m.loaded.map((loaded) => (
                <div key={loaded.name}>
                  <dt>驻留 / 上下文</dt>
                  <dd>
                    {bytes(loaded.size)} / {loaded.context_length ?? "未知"}{" "}
                    tokens
                  </dd>
                </div>
              ))}
            <div>
              <dt>整机可用内存</dt>
              <dd>{bytes(m.resources.memory_available_bytes)}</dd>
            </div>
            <div>
              <dt>整机内存总量</dt>
              <dd>{bytes(m.resources.memory_total_bytes)}</dd>
            </div>
            <div>
              <dt>整机 Swap 已用</dt>
              <dd>{bytes(m.resources.swap_used_bytes)}</dd>
            </div>
            <div>
              <dt>项目磁盘可用</dt>
              <dd>{bytes(m.resources.disk_free_bytes)}</dd>
            </div>
          </dl>
          <p className="muted small">
            整机内存与 Swap 包含其他应用；驻留数来自
            Ollama，不能当作进程峰值或模型独占内存。启动服务不会主动加载权重，实际复核时按需加载。
          </p>
          <p className="muted small">
            在线、驻留、推理成功与回答正确分别判断；模型只提出假设，需人工核验。
          </p>
        </Panel>
        <Panel title="服务日志" eyebrow="OWNED PROCESS LOG">
          <button onClick={() => setShowLog(!showLog)} aria-expanded={showLog}>
            {showLog ? "收起服务日志" : "查看服务日志"}
          </button>
          {showLog && (
            <>
              <p className="muted small model-path">
                {log.path || "尚无本应用日志"}
              </p>
              {log.error && (
                <div role="alert" className="notice danger">
                  {log.error}
                </div>
              )}
              <pre className="model-log" aria-label="服务日志">
                {log.text || "等待本应用服务日志；不读取外部服务日志。"}
              </pre>
              <p className="muted small">
                每 3 秒刷新最近 16 KiB。日志保留在本机，文件轮转尚未实现。
              </p>
            </>
          )}
        </Panel>
      </div>
    </>
  );
}
