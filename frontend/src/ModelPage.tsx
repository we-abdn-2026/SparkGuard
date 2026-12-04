import { Cpu, Play, RefreshCw, ShieldCheck, Square } from "lucide-react";
import { useEffect, useState } from "react";
import { useApi } from "./ApiScope";
import { Badge, Panel, StatusFact } from "./components";

import { useAccess } from "./AccessContext";
import type { Act } from "./MonitorPage";
import { SectionTabs } from "./SectionTabs";
import type { ModelPolicy, State } from "./types";
import { useSessionValue } from "./useSessionValue";

const bytes = (value?: number | null) =>
  value == null ? "待测量" : `${(value / 1024 ** 3).toFixed(2)} GiB`;
const operations: Record<string, string> = {
  check: "正在检查部署条件",
  start: "正在启动模型",
  stop: "正在停止服务",
  restart: "正在重启服务",
  connect: "正在核验连接",
  prepare: "正在准备部署文件",
  validate: "正在推理自检",
  switch: "正在验证候选模型",
  rollback: "正在恢复上一版本",
};
export function ModelPage({
  state,
  act,
  navigate,
  requestedSection,
}: {
  state: State;
  act: Act;
  navigate: (route: string) => void;
  requestedSection?: string;
}) {
  const { api } = useApi();

  const m = state.model;
  const { can } = useAccess();
  const [section, setSection] = useSessionValue("models:section", "runtime");
  const sections = [
    { id: "runtime", title: "日常运行" },
    { id: "deployment", title: "模型部署" },
    { id: "maintenance", title: "维护诊断" },
  ];
  const requested = sections.some((item) => item.id === requestedSection)
    ? requestedSection
    : undefined;
  const selectSection = (value: string) => {
    setSection(value);
    navigate(`models/${value}`);
  };
  const activeSection =
    requested ??
    (sections.some((item) => item.id === section) ? section : "runtime");
  useEffect(() => {
    if (requested) setSection(requested);
    else if (requestedSection) navigate(`models/${activeSection}`);
  }, [requested, requestedSection, activeSection]);
  const [policy, setPolicy] = useState<ModelPolicy>(m.policy);
  const savedPolicy = JSON.stringify(m.policy);
  useEffect(
    () => setPolicy(JSON.parse(savedPolicy) as ModelPolicy),
    [savedPolicy],
  );
  const [name, setName] = useState(m.name);
  const [endpoint, setEndpoint] = useState(m.endpoint);
  const [executable, setExecutable] = useState(m.executable);
  const [log, setLog] = useState({ text: "", error: "" });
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
        const next = await api<{ text: string }>(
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
  const selectionChanged = name !== m.name;
  const busy = !!m.operation || m.pending;
  const resourcesStale =
    !m.resources_checked_at || Date.now() / 1000 - m.resources_checked_at > 15;
  const activeAsset = m.catalog.find((asset) => asset.selected);
  const filesReady =
    m.deployment?.ready && activeAsset?.file_status === "checked";
  const run = (action: string) =>
    void act(
      `/model/${action}`,
      undefined,
      "操作已提交，状态将在页面更新。",
      "POST",
    );
  const suggestedAction = m.stale
    ? "connect"
    : m.connected
      ? m.validation
        ? null
        : "validate"
      : filesReady
        ? "start"
        : "check";
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>本地模型</h1>
        </div>
      </div>
      <div className="model-overview" aria-label="模型状态概览">
        <StatusFact
          title="部署文件"
          value={
            m.deployment
              ? m.deployment.ready
                ? "上次检查通过"
                : "尚未准备完成"
              : "尚未检查"
          }
          source="最近文件检查"
          observedAt={m.deployment?.checked_at}
        />
        <StatusFact
          title="服务连接"
          value={
            m.stale
              ? "等待重新核验"
              : m.connected
                ? "已连接"
                : m.checked_at
                  ? "未连接"
                  : "尚未核验"
          }
          source="周期连接探测"
          observedAt={m.checked_at}
          stale={m.stale}
          tone={m.connected && !m.stale ? "green" : ""}
        />
        <StatusFact
          title="模型驻留"
          value={
            m.connected && m.resident_checked_at && !m.health_error
              ? m.loaded.length
                ? "已加载到内存"
                : "当前未驻留"
              : "未知"
          }
          source="运行时查询"
          observedAt={m.resident_checked_at}
          stale={m.stale}
        />
        <StatusFact
          title="推理自检"
          value={m.validation ? "最近自检通过" : "尚未执行"}
          source="最近一次真实调用"
          observedAt={m.validation?.created}
        />
      </div>
      <div className="actions model-guidance">
        {suggestedAction && (
          <button
            disabled={
              !can(
                "llm",
                suggestedAction === "connect" ? "connect" : suggestedAction,
              ) ||
              busy ||
              dirty ||
              (suggestedAction === "start" && !m.runtime_plan.start_supported)
            }
            onClick={() => run(suggestedAction)}
          >
            {
              {
                connect: "重新核验连接",
                validate: "执行推理自检",
                start: "启动已准备的服务",
                check: "检查当前部署",
              }[suggestedAction]
            }
          </button>
        )}
      </div>
      <div className="model-task-status">
        {" "}
        {m.progress && m.operation && (
          <p role="status">
            {m.progress.phase}
            {m.progress.total_bytes
              ? ` · ${Math.round(((m.progress.completed_bytes || 0) / m.progress.total_bytes) * 100)}%`
              : ""}
          </p>
        )}{" "}
        {m.operation && (
          <p role="status">{operations[m.operation]}；切换页面不取消操作。</p>
        )}
        {m.operation &&
          [
            "check",
            "start",
            "restart",
            "prepare",
            "validate",
            "switch",
            "rollback",
          ].includes(m.operation) && (
            <button
              disabled={!can("llm", "cancel_model")}
              onClick={() => run("cancel")}
            >
              取消操作
            </button>
          )}
        {m.fault ? (
          <div role="alert" className="notice danger">
            <strong>{m.fault.message}</strong>
            <p>{m.fault.remedy}</p>
            <p className="small">{m.fault.impact}</p>
          </div>
        ) : (
          m.error && (
            <div role="alert" className="notice danger">
              {m.error}
            </div>
          )
        )}
        {m.log_error && (
          <div role="alert" className="notice danger">
            服务日志未能保存，请检查磁盘空间与目录权限。模型运行状态请以连接检查为准。
          </div>
        )}
        {m.health_error && (
          <div className="notice danger">
            模型状态未能更新，请核验连接或查看维护详情。
          </div>
        )}
      </div>
      <SectionTabs
        id="models"
        label="模型管理分区"
        items={sections}
        value={activeSection}
        onChange={selectSection}
      />
      <div className="model-layout">
        <div className="model-content">
          <section
            role="tabpanel"
            id="models-panel-runtime"
            aria-labelledby="models-tab-runtime"
            hidden={activeSection !== "runtime"}
          >
            <Panel title="复核模型" action={<Cpu size={19} />}>
              <div className="model-status">
                <Badge tone={m.connected && !m.stale ? "green" : ""}>
                  {m.operation
                    ? operations[m.operation]
                    : m.stale
                      ? "状态待更新"
                      : m.connected
                        ? "服务可用"
                        : "服务未连接"}
                </Badge>
                <span className="muted small">
                  {m.owned
                    ? "由工作台管理"
                    : m.connected
                      ? "外部服务"
                      : "尚未启动"}
                </span>
              </div>
              <label>
                模型名称
                <select
                  aria-label="模型名称"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  disabled={!can("llm", "configure_model") || busy}
                >
                  <option value="spark-drift:1.7b-q4">
                    Spark-X2.5 · 1.7B · 资源优先
                  </option>
                  <option value="spark-drift:4b-q4">
                    Spark-X2.5 · 4B · 需更多内存
                  </option>
                </select>
              </label>
              <details>
                <summary>连接与运行时设置</summary>
                <label>
                  本地服务
                  <input
                    value={endpoint}
                    onChange={(e) => setEndpoint(e.target.value)}
                    disabled={!can("llm", "configure_model") || busy || m.owned}
                  />
                </label>
                <label>
                  运行时路径
                  <input
                    aria-label="运行时路径"
                    value={executable}
                    onChange={(e) => setExecutable(e.target.value)}
                    disabled={!can("llm", "configure_model") || busy || m.owned}
                    placeholder="留空自动发现；或填写完整绝对路径"
                  />
                </label>

                <pre className="model-log">
                  {m.runtime_plan.install_commands
                    .concat(
                      `python scripts/download_model.py --size ${name.includes("4b") ? "4b" : "1.7b"}`,
                    )
                    .join("\n")}
                </pre>
              </details>

              <button
                className="primary"
                disabled={
                  !can("llm", "configure_model") ||
                  busy ||
                  !dirty ||
                  m.owned ||
                  (selectionChanged && !!m.validation)
                }
                onClick={() =>
                  void act(
                    "/model/configure",
                    { name, endpoint, executable },
                    "模型选择已保存。",
                  )
                }
              >
                保存模型选择
              </button>
              <p className="muted small">
                当前模型：{m.name.includes("4b") ? "4B" : "1.7B"} ·{" "}
                {m.validation
                  ? `最近推理自检通过（${new Date(m.validation.created * 1000).toLocaleString("zh-CN")}）`
                  : "尚未执行推理自检"}
              </p>
              <h3 className="control-group-title">推理与版本</h3>
              <div className="model-actions">
                <button
                  disabled={
                    !can("llm", "validate") ||
                    busy ||
                    !m.connected ||
                    selectionChanged
                  }
                  onClick={() => run("validate")}
                >
                  推理自检
                </button>
                <button
                  disabled={
                    !can("llm", "switch") ||
                    busy ||
                    !m.connected ||
                    !selectionChanged ||
                    endpoint !== m.endpoint ||
                    executable !== m.executable
                  }
                  onClick={() =>
                    void act(
                      "/model/switch",
                      { name },
                      "正在验证候选模型，通过后才切换。",
                      "POST",
                    )
                  }
                >
                  验证并切换候选
                </button>
                <button
                  disabled={
                    !can("llm", "rollback") ||
                    busy ||
                    !m.connected ||
                    !m.previous_name
                  }
                  onClick={() => run("rollback")}
                >
                  恢复上一版本
                </button>
              </div>

              <h3 className="control-group-title">服务管理</h3>
              <div className="model-actions">
                <button
                  disabled={!can("llm", "check") || busy || dirty}
                  onClick={() => run("check")}
                >
                  <ShieldCheck size={15} />
                  检查部署条件
                </button>
                <button
                  disabled={
                    !can("llm", "start") ||
                    busy ||
                    dirty ||
                    m.owned ||
                    !m.runtime_plan.start_supported
                  }
                  onClick={() => run("start")}
                >
                  <Play size={15} />
                  启动本地服务
                </button>
                <button
                  disabled={!can("llm", "model_operation") || busy || !m.owned}
                  onClick={() => run("restart")}
                >
                  <RefreshCw size={15} />
                  重启服务
                </button>
                <button
                  disabled={!can("llm", "stop") || busy || !m.owned}
                  onClick={() => run("stop")}
                >
                  <Square size={15} />
                  停止本地服务
                </button>
                <button
                  disabled={!can("llm", "connect") || busy || dirty}
                  onClick={() =>
                    void act(
                      "/model/connect",
                      { name, endpoint, executable },
                      "连接已核验。",
                      "POST",
                    )
                  }
                >
                  核验连接
                </button>
              </div>
              {m.pending && (
                <p className="muted">复核进行中，请等待完成再维护模型。</p>
              )}
              {dirty && (
                <p className="muted small">
                  当前有未保存的选择或连接设置；检查、启动与核验连接须先保存。已通过自检的模型请使用验证切换。
                </p>
              )}
            </Panel>
            <details className="settings-disclosure">
              <summary>
                运行策略与自动恢复 <span>驻留、等待时限与后台运行</span>
              </summary>
              <Panel title="运行策略">
                <label>
                  运行方案
                  <select
                    aria-label="运行方案"
                    value={policy.profile}
                    disabled={!can("llm", "model_policy") || busy}
                    onChange={(e) =>
                      setPolicy({
                        ...policy,
                        profile: e.target.value,
                        ...m.policy_presets[e.target.value],
                      })
                    }
                  >
                    <option value="resource">资源优先</option>
                    <option value="balanced">均衡</option>
                    <option value="responsive">频繁复核</option>
                    <option value="custom">自定义</option>
                  </select>
                </label>

                <label>
                  空闲驻留（分钟）
                  <input
                    aria-label="空闲驻留"
                    type="number"
                    min="0"
                    max="60"
                    disabled={!can("llm", "model_policy") || busy}
                    value={policy.keep_alive_minutes}
                    onChange={(e) =>
                      setPolicy({
                        ...policy,
                        profile: "custom",
                        keep_alive_minutes: Number(e.target.value),
                      })
                    }
                  />
                </label>
                <label>
                  推理等待时限（秒）
                  <input
                    aria-label="推理等待时限"
                    type="number"
                    min="30"
                    max="600"
                    disabled={!can("llm", "model_policy") || busy}
                    value={policy.timeout_seconds}
                    onChange={(e) =>
                      setPolicy({
                        ...policy,
                        profile: "custom",
                        timeout_seconds: Number(e.target.value),
                      })
                    }
                  />
                </label>
                <label className="check-label">
                  <input
                    type="checkbox"
                    disabled={!can("llm", "model_policy") || busy}
                    checked={policy.autostart}
                    onChange={(e) =>
                      setPolicy({ ...policy, autostart: e.target.checked })
                    }
                  />
                  随工作台启动模型服务
                </label>
                <label className="check-label">
                  <input
                    type="checkbox"
                    disabled={!can("llm", "model_policy") || busy}
                    checked={policy.auto_restart}
                    onChange={(e) =>
                      setPolicy({ ...policy, auto_restart: e.target.checked })
                    }
                  />
                  服务故障后自动恢复
                </label>
                <button
                  disabled={
                    !can("llm", "model_policy") ||
                    busy ||
                    JSON.stringify(policy) === savedPolicy
                  }
                  onClick={() =>
                    void act(
                      "/model/policy",
                      policy,
                      "运行策略已保存；推理设置用于下一次请求，自动启动在下次工作台启动时生效。",
                      "POST",
                    )
                  }
                >
                  保存运行策略
                </button>

                {m.recovery.message && (
                  <p role="status">{m.recovery.message}</p>
                )}
              </Panel>
            </details>
          </section>
          <section
            role="tabpanel"
            id="models-panel-deployment"
            aria-labelledby="models-tab-deployment"
            hidden={activeSection !== "deployment"}
          >
            <Panel title="复核模型部署">
              <button
                disabled={
                  !can("llm", "prepare") ||
                  busy ||
                  !m.runtime_plan.prepare_supported
                }
                onClick={() =>
                  void act(
                    "/model/prepare",
                    { name },
                    "正在准备所选模型。",
                    "POST",
                  )
                }
              >
                下载并准备模型
              </button>

              <div className="model-assets" aria-label="复核模型资产">
                {m.catalog.map((asset) => (
                  <article
                    className={`model-asset ${name === asset.name ? "is-selected" : ""}`}
                    key={asset.name}
                  >
                    <div className="model-asset-heading">
                      <h3>{asset.title}</h3>
                      <Badge tone={asset.selected ? "blue" : ""}>
                        {asset.selected ? "当前配置" : "可选模型"}
                      </Badge>
                    </div>
                    <p className="model-asset-meta">
                      {asset.purpose} · {asset.quantization} ·{" "}
                      {bytes(asset.size_bytes)}
                    </p>
                    <p className="model-asset-status">
                      文件：
                      {
                        (
                          {
                            missing: "尚未下载",
                            incomplete: "文件大小不符",
                            changed: "文件发生变化，需重新检查",
                            checked: "最近完整性检查通过",
                            unchecked: "文件存在，待完整性检查",
                            invalid: "最近完整性检查未通过",
                          } as Record<string, string>
                        )[asset.file_status]
                      }
                    </p>
                    {asset.checked_at && (
                      <p className="model-asset-checked muted small">
                        最近检查：
                        {new Date(asset.checked_at * 1000).toLocaleString(
                          "zh-CN",
                        )}
                      </p>
                    )}
                    <button
                      aria-pressed={name === asset.name}
                      disabled={!can("llm", "configure_model") || busy}
                      onClick={() => setName(asset.name)}
                    >
                      {name === asset.name ? "已选为准备对象" : "选择此模型"}
                    </button>
                    <details>
                      <summary>来源与版本</summary>
                      <p className="model-path small">
                        {asset.source} · {asset.license} · {asset.revision}
                      </p>
                    </details>
                  </article>
                ))}
              </div>
            </Panel>
            <button
              className="primary"
              onClick={() => selectSection("runtime")}
            >
              前往日常运行 · 保存与启动
            </button>
          </section>
          <section
            role="tabpanel"
            id="models-panel-maintenance"
            aria-labelledby="models-tab-maintenance"
            hidden={activeSection !== "maintenance"}
          >
            <Panel title="维护详情">
              {m.task_error && (
                <p role="alert" className="notice danger">
                  {m.task_error}
                </p>
              )}
              <details>
                <summary>最近操作记录</summary>
                {m.tasks.length ? (
                  m.tasks.map((task) => (
                    <div className="operation-record" key={task.id}>
                      <strong>
                        {(
                          {
                            check: "部署检查",
                            start: "启动服务",
                            stop: "停止服务",
                            restart: "重启服务",
                            connect: "核验连接",
                            prepare: "准备文件",
                            validate: "推理自检",
                            switch: "模型切换",
                            rollback: "模型回滚",
                          } as Record<string, string>
                        )[task.action] || task.action}
                      </strong>
                      <Badge
                        tone={
                          task.status === "failed" ||
                          task.status === "interrupted"
                            ? "orange"
                            : task.status === "succeeded"
                              ? "green"
                              : ""
                        }
                      >
                        {(
                          {
                            running: "进行中",
                            cancelling: "正在取消",
                            succeeded: "已完成",
                            failed: "失败",
                            cancelled: "已取消",
                            interrupted: "重启中断",
                          } as Record<string, string>
                        )[task.status] || task.status}
                      </Badge>
                      <p className="small">
                        {task.target.includes("4b") ? "4B" : "1.7B"} ·{" "}
                        {new Date(task.created * 1000).toLocaleString("zh-CN")}{" "}
                        · {task.stage}
                      </p>
                      {task.error && (
                        <p className="small text-error">{task.error}</p>
                      )}
                    </div>
                  ))
                ) : (
                  <p className="muted small">暂无维护操作。</p>
                )}
              </details>
              <details>
                <summary>检查记录与故障原因</summary>
                <p>
                  最近核验：
                  {m.checked_at
                    ? new Date(m.checked_at * 1000).toLocaleString("zh-CN")
                    : "尚未执行"}
                </p>
                <p className="model-path">
                  {m.fault?.detail || m.error || m.health_error || "暂无故障"}
                </p>
                <dl className="fact-list">
                  <div>
                    <dt>服务版本</dt>
                    <dd>{m.details.runtime_version || "尚未核验"}</dd>
                  </div>
                  <div>
                    <dt>模型规模</dt>
                    <dd>{m.details.parameter_size || "尚未核验"}</dd>
                  </div>
                  <div>
                    <dt>文件完整性</dt>
                    <dd>
                      {m.deployment?.weight_verified
                        ? "最近校验通过"
                        : "尚未通过校验"}
                    </dd>
                  </div>
                </dl>
              </details>
              <button
                onClick={() => setShowLog(!showLog)}
                aria-expanded={showLog}
              >
                {showLog ? "收起服务日志" : "查看服务日志"}
              </button>
              {showLog && (
                <>
                  <p className="text-error">{log.error}</p>
                  <pre className="model-log" aria-label="服务日志">
                    {log.text || "暂无本工作台服务日志。"}
                  </pre>
                </>
              )}
              <p>
                <a href="#settings/maintenance">
                  前往证据与维护 · 整机诊断与备份
                </a>
              </p>
            </Panel>
          </section>
        </div>
        <aside className="model-device">
          <Panel title="本机设备概览" action={<Cpu size={18} />}>
            <dl className="fact-list">
              <div>
                <dt>工作台所在设备</dt>
                <dd>{m.runtime_plan.label}</dd>
              </div>
              <div>
                <dt>部署文件</dt>
                <dd>
                  {m.deployment
                    ? m.deployment.ready
                      ? "最近检查通过"
                      : "尚未准备完成"
                    : "待检查"}
                </dd>
              </div>
              <div>
                <dt>模型驻留</dt>
                <dd>
                  {m.connected && m.resident_checked_at && !m.health_error
                    ? m.loaded.length
                      ? "已加载到内存"
                      : "等待下次复核加载"
                    : "未知"}
                </dd>
              </div>
              {m.connected &&
                !m.stale &&
                !m.health_error &&
                m.loaded.map((model) => (
                  <div key={model.name}>
                    <dt>当前模型 / 加速内存</dt>
                    <dd>
                      {bytes(model.size)} / {bytes(model.size_vram)}
                    </dd>
                  </div>
                ))}
              <div>
                <dt>整机可用内存</dt>
                <dd>
                  {resourcesStale
                    ? "待更新"
                    : bytes(m.resources.memory_available_bytes)}
                </dd>
              </div>
              <div>
                <dt>磁盘可用空间</dt>
                <dd>
                  {resourcesStale
                    ? "待更新"
                    : bytes(m.resources.disk_free_bytes)}
                </dd>
              </div>
            </dl>
            <p className="muted small">
              设备资源采样：
              {m.resources_checked_at
                ? new Date(m.resources_checked_at * 1000).toLocaleTimeString(
                    "zh-CN",
                  )
                : "等待首次探测"}
              {resourcesStale ? " · 已过期" : ""}
            </p>
          </Panel>
        </aside>
      </div>
    </>
  );
}
