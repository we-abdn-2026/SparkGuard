import { useApi } from "./ApiScope";
import { DiagnosticsPanel } from "./DiagnosticsPanel";
import { RemoteAdminPanel } from "./RemoteAdminPanel";
import { VisionPanel } from "./VisionPanel";

import { Camera, Cpu, Download, FlaskConical } from "lucide-react";
import { useEffect, useState } from "react";
import { useAccess } from "./AccessContext";
import { AcquisitionPanel } from "./AcquisitionPanel";
import { Badge, Panel } from "./components";
import { MaintenancePanel } from "./MaintenancePanel";
import type { Act } from "./MonitorPage";
import { PathInput } from "./PathInput";
import { SectionTabs } from "./SectionTabs";
import type { LiveStreamState, State } from "./types";
import { scenarios } from "./types";
import { useSessionValue } from "./useSessionValue";
import { WorkflowGuide } from "./WorkflowGuide";

export function SettingsPage({
  state: s,
  act,
  navigate,
  requestedSection,
  showRemoteAdmin = false,
}: {
  state: State;
  act: Act;
  navigate: (page: string) => void;
  requestedSection?: string;
  showRemoteAdmin?: boolean;
}) {
  const { apiUrl } = useApi();

  const { profile = "workstation", can } = useAccess();
  const sections = [
    { id: "guide", title: "操作引导" },
    { id: "capture", title: "采集准备" },
    { id: "vision", title: "视觉检测" },
    { id: "maintenance", title: "证据与维护" },
  ];
  const [section, setSection] = useSessionValue("settings:section", "guide");
  const requested = sections.some((item) => item.id === requestedSection)
    ? requestedSection
    : undefined;
  const activeSection =
    requested ??
    (sections.some((item) => item.id === section) ? section : sections[0].id);
  useEffect(() => {
    if (requested) setSection(requested);
    else if (requestedSection) navigate(`settings/${activeSection}`);
  }, [requested, requestedSection, activeSection]);
  const selectSection = (value: string) => {
    setSection(value);
    navigate(`settings/${value}`);
  };
  const [mode, setMode] = useState(s.source),
    [device, setDevice] = useState(0),
    [video, setVideo] = useState("");
  const [scenario, setScenario] = useState(s.scenario),
    [intensity, setIntensity] = useState(s.intensity);
  useEffect(() => setMode(s.source), [s.source]);
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>采集与维护</h1>
        </div>
      </div>
      <SectionTabs
        id="settings"
        label="工作空间分区"
        items={sections}
        value={activeSection}
        onChange={selectSection}
      />

      <section
        role="tabpanel"
        id="settings-panel-guide"
        aria-labelledby="settings-tab-guide"
        hidden={activeSection !== "guide"}
      >
        {profile !== "lab" && <WorkflowGuide state={s} navigate={navigate} />}
      </section>
      <section
        role="tabpanel"
        id="settings-panel-capture"
        aria-labelledby="settings-tab-capture"
        hidden={activeSection !== "capture"}
      >
        {profile !== "lab" && (
          <div className="capture-layout">
            <div className="capture-preview">
              <AcquisitionPanel state={s} act={act} />
            </div>
            <aside className="capture-controls">
              <Panel title="采集源" action={<Camera size={19} />}>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void act(
                      "/source",
                      { mode, device, video },
                      "采集源已连接，请先预检取景，再建立正常基线。",
                    );
                  }}
                >
                  <label>
                    采集源
                    <select
                      disabled={!can("monitoring", "source")}
                      aria-label="采集源"
                      value={mode}
                      onChange={(e) => setMode(e.target.value)}
                    >
                      {mode === "dataset" && (
                        <option value="dataset" disabled>
                          数据集回放（由样本管理建立）
                        </option>
                      )}
                      <option value="synthetic">合成演示 · PCB</option>
                      <option value="camera">本地摄像头</option>
                      <option value="video">本地视频</option>
                    </select>
                  </label>
                  {mode === "camera" && (
                    <label>
                      摄像头编号
                      <input
                        disabled={!can("monitoring", "source")}
                        type="number"
                        min={0}
                        max={16}
                        value={device}
                        onChange={(e) => setDevice(Number(e.target.value))}
                      />
                    </label>
                  )}
                  {mode === "video" && (
                    <PathInput
                      disabled={!can("monitoring", "source")}
                      label="本地视频路径"
                      value={video}
                      onChange={setVideo}
                      placeholder="/path/to/inspection.mp4"
                    />
                  )}
                  <button
                    type="submit"
                    disabled={
                      !can("monitoring", "source") || mode === "dataset"
                    }
                  >
                    <Camera size={15} />
                    连接采集源
                  </button>
                </form>
              </Panel>
              <details
                className="settings-disclosure demo-drawer"
                open={s.scenario !== "none"}
              >
                <summary>
                  软件扰动演示
                  <span>
                    {s.scenario === "none"
                      ? "未应用扰动"
                      : `已应用：${scenarios[s.scenario]}`}
                  </span>
                </summary>
                <Panel title="扰动演示" action={<FlaskConical size={19} />}>
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      void act(
                        "/scenario",
                        { scenario, intensity },
                        "演示场景已应用，下一帧开始生效。",
                      );
                    }}
                  >
                    <label>
                      演示场景
                      <select
                        disabled={!can("monitoring", "scenario")}
                        aria-label="演示场景"
                        value={scenario}
                        onChange={(e) => setScenario(e.target.value)}
                      >
                        {Object.entries(scenarios).map(([key, value]) => (
                          <option key={key} value={key}>
                            {value}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      扰动强度{" "}
                      <span className="range-value">
                        {Math.round(intensity * 100)}%
                      </span>
                      <input
                        disabled={!can("monitoring", "scenario")}
                        type="range"
                        min="0"
                        max="1"
                        step=".1"
                        value={intensity}
                        onChange={(e) => setIntensity(Number(e.target.value))}
                      />
                    </label>
                    {s.replay && (
                      <p className="muted small">
                        固定回放期间禁止叠加扰动，请先切换采集源。
                      </p>
                    )}
                    <button
                      type="submit"
                      disabled={
                        !can("monitoring", "scenario") ||
                        !!s.replay ||
                        s.inspection_source.kind === "local_visual"
                      }
                    >
                      <FlaskConical size={15} />
                      应用演示场景
                    </button>
                  </form>
                </Panel>
              </details>

              <button onClick={() => navigate("baseline")}>
                前往基线与漂移
              </button>
            </aside>
          </div>
        )}
      </section>
      <section
        role="tabpanel"
        id="settings-panel-vision"
        aria-labelledby="settings-tab-vision"
        hidden={activeSection !== "vision"}
      >
        {profile !== "lab" && (
          <div className="vision-workspace">
            <Panel title="视觉接入与基线" className="vision-status-strip">
              <div className="vision-status-strip-body">
                <dl className="vision-status-facts">
                  <div>
                    <dt>当前检测源类型</dt>
                    <dd>
                      {
                        {
                          reference_residual_demo: "参考残差演示代理",
                          external_results: "外部质检结果",
                          local_visual: "本地视觉模型",
                          external_live_stream: "外部实时检测流",
                        }[s.inspection_source.kind]
                      }
                    </dd>
                  </div>
                  <div>
                    <dt>当前参考基线</dt>
                    <dd>
                      {s.baseline
                        ? `B${s.baseline.generation} · ${s.baseline.sample_count} 帧`
                        : "未建立基线"}
                    </dd>
                  </div>
                </dl>
                <button onClick={() => navigate("baseline")}>
                  前往基线与漂移
                </button>
              </div>
            </Panel>
            <div className="vision-dual-grid">
              <div className="vision-col">
                <VisionPanel state={s} act={act} />
              </div>
              {s.inspection_stream && (
                <div className="vision-col">
                  <LiveStreamPanel
                    stream={s.inspection_stream}
                    running={s.running}
                    replay={!!s.replay}
                    busy={
                      s.vision_runtime.pending ||
                      s.vision_runtime.status === "loading" ||
                      s.inspection_stream.status === "processing"
                    }
                    can={can}
                    act={act}
                  />
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      <section
        role="tabpanel"
        id="settings-panel-maintenance"
        aria-labelledby="settings-tab-maintenance"
        hidden={activeSection !== "maintenance"}
      >
        {profile !== "lab" && (
          <div className="maintenance-layout">
            <div>
              <MaintenancePanel session={s.session} />
              {showRemoteAdmin && <RemoteAdminPanel />}
            </div>
            <aside className="maintenance-context">
              <Panel title="会话证据" action={<Download size={19} />}>
                <div className="actions">
                  <a className="button" href={apiUrl("/api/export")} download>
                    <Download size={15} />
                    导出会话证据
                  </a>
                  <a
                    className="button"
                    href={apiUrl(`/api/sessions/${s.session}/audit-package`)}
                    download
                  >
                    <Download size={15} />
                    下载合规审计包（ZIP）
                  </a>
                </div>
              </Panel>
              <DiagnosticsPanel />
              <Panel title="本地模型" action={<Cpu size={19} />}>
                <a className="button" href="#models">
                  <Cpu size={15} />
                  管理本地模型
                </a>
              </Panel>
            </aside>
          </div>
        )}
      </section>
    </>
  );
}

function LiveStreamPanel({
  stream,
  running,
  replay,
  busy,
  can,
  act,
}: {
  stream: LiveStreamState;
  running: boolean;
  replay: boolean;
  busy: boolean;
  can: (module: string, action: string) => boolean;
  act: Act;
}) {
  const savedSig = JSON.stringify({
    stream_id: stream.stream_id,
    producer: stream.producer,
    config: stream.config,
  });
  const [open, setOpen] = useState(!stream.config);
  const [streamId, setStreamId] = useState(stream.stream_id ?? "");
  const [producerName, setProducerName] = useState(stream.producer?.name ?? "");
  const [producerVersion, setProducerVersion] = useState(
    stream.producer?.version ?? "1.0.0",
  );
  const [provenance, setProvenance] = useState<
    "upstream" | "synthetic_fixture"
  >(stream.producer?.provenance ?? "upstream");
  const [scoreSemantics, setScoreSemantics] = useState<
    "decision_confidence" | "anomaly_score"
  >(stream.producer?.score_semantics ?? "decision_confidence");
  const [decisionThreshold, setDecisionThreshold] = useState(
    stream.producer?.decision_threshold != null
      ? String(stream.producer.decision_threshold)
      : "0.5",
  );
  const [queueCapacity, setQueueCapacity] = useState(
    String(stream.config?.queue_capacity ?? 256),
  );
  const [resultTtl, setResultTtl] = useState(
    String(stream.config?.result_ttl_seconds ?? 5),
  );
  const [frameWait, setFrameWait] = useState(
    String(stream.config?.frame_wait_seconds ?? 1),
  );
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    setStreamId(stream.stream_id ?? "");
    setProducerName(stream.producer?.name ?? "");
    setProducerVersion(stream.producer?.version ?? "1.0.0");
    setProvenance(stream.producer?.provenance ?? "upstream");
    setScoreSemantics(
      stream.producer?.score_semantics ?? "decision_confidence",
    );
    setDecisionThreshold(
      stream.producer?.decision_threshold != null
        ? String(stream.producer.decision_threshold)
        : "0.5",
    );
    setQueueCapacity(String(stream.config?.queue_capacity ?? 256));
    setResultTtl(String(stream.config?.result_ttl_seconds ?? 5));
    setFrameWait(String(stream.config?.frame_wait_seconds ?? 1));
    setLocalError("");
  }, [savedSig]);

  const canConfigure = can("inspection_stream", "configure_inspection_stream");
  const formDisabled = !canConfigure || running || busy;

  return (
    <Panel
      title="外部实时质检流"
      action={
        <Badge
          tone={
            stream.connected
              ? "blue"
              : stream.status === "configured_pending_connect"
                ? "orange"
                : ""
          }
        >
          {stream.connected
            ? "已连接"
            : stream.status === "configured_pending_connect"
              ? "待显式连接"
              : "未配置"}
        </Badge>
      }
    >
      <dl className="fact-list">
        <div>
          <dt>协议版本</dt>
          <dd>{stream.contract}</dd>
        </div>
        <div>
          <dt>流标识 / Epoch</dt>
          <dd>
            {stream.stream_id ?? "—"} · E{stream.stream_epoch}
          </dd>
        </div>
        {stream.producer && (
          <div>
            <dt>上游产生器</dt>
            <dd>
              {stream.producer.name} · v{stream.producer.version} ·{" "}
              {stream.producer.score_semantics === "anomaly_score"
                ? `异常分数 > ${stream.producer.decision_threshold}`
                : "判定置信度"}
            </dd>
          </div>
        )}
        {stream.config && (
          <div>
            <dt>结果有效期 / 单帧等待</dt>
            <dd>
              {stream.config.result_ttl_seconds}s /{" "}
              {stream.config.frame_wait_seconds}s
            </dd>
          </div>
        )}
        <div>
          <dt>有界队列占用</dt>
          <dd>
            {stream.queue_size}/{stream.queue_capacity}
          </dd>
        </div>
        <div>
          <dt>累计对齐 / 超时 / 冲突</dt>
          <dd>
            {stream.counters.matched} / {stream.counters.timeout} /{" "}
            {stream.counters.conflict}
          </dd>
        </div>
      </dl>
      <div className="actions">
        <button
          disabled={
            !can("inspection_stream", "connect_inspection_stream") ||
            running ||
            replay ||
            busy ||
            !stream.config ||
            stream.connected
          }
          onClick={() =>
            act(
              "/inspection-stream/connect",
              {},
              "实时检测流已连接，原基线已清空，请建立匹配基线或激活工况。",
            )
          }
        >
          连接实时流
        </button>
        <button
          disabled={
            !can("inspection_stream", "disconnect_inspection_stream") ||
            running ||
            busy ||
            !stream.connected
          }
          onClick={() =>
            act(
              "/inspection-stream/disconnect",
              {},
              "已断开实时检测流并切回参考残差代理。",
            )
          }
        >
          断开实时流
        </button>
      </div>
      <details
        className="stream-config-disclosure"
        open={open}
        onToggle={(e) => setOpen(e.currentTarget.open)}
      >
        <summary>
          {stream.config ? "修改实时流参数与产生器" : "配置实时流参数与产生器"}
        </summary>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setLocalError("");
            const trimmedId = streamId.trim();
            if (!/^[A-Za-z0-9._-]{1,100}$/.test(trimmedId)) {
              setLocalError(
                "流标识须为 1–100 位字母、数字或 ._-（例如 line-a-aoi-01）。",
              );
              return;
            }
            const trimmedName = producerName.trim();
            const trimmedVersion = producerVersion.trim();
            if (!trimmedName || !trimmedVersion) {
              setLocalError("请填写上游产生器名称与版本号。");
              return;
            }
            const capNum = Number(queueCapacity);
            if (!Number.isInteger(capNum) || capNum < 16 || capNum > 1024) {
              setLocalError("有界队列容量须为 16–1024 的整数。");
              return;
            }
            const ttlNum = Number(resultTtl);
            if (!Number.isFinite(ttlNum) || ttlNum < 0.1 || ttlNum > 30) {
              setLocalError("结果有效期 TTL 须位于 0.1–30 秒。");
              return;
            }
            const waitNum = Number(frameWait);
            if (!Number.isFinite(waitNum) || waitNum < 0.05 || waitNum > 5) {
              setLocalError("单帧等待时限须位于 0.05–5 秒。");
              return;
            }
            const thresholdNum = Number(decisionThreshold);
            if (
              scoreSemantics === "anomaly_score" &&
              (decisionThreshold.trim() === "" ||
                !Number.isFinite(thresholdNum) ||
                thresholdNum < 0)
            ) {
              setLocalError("异常分数模式须填写非负异常判定阈值。");
              return;
            }
            const hadConfig = Boolean(stream.config);
            void act(
              "/inspection-stream/configure",
              {
                stream_id: trimmedId,
                producer: {
                  name: trimmedName,
                  version: trimmedVersion,
                  provenance,
                  score_semantics: scoreSemantics,
                  decision_threshold:
                    scoreSemantics === "anomaly_score" ? thresholdNum : null,
                },
                queue_capacity: capNum,
                result_ttl_seconds: ttlNum,
                frame_wait_seconds: waitNum,
              },
              stream.connected
                ? "实时流配置已更新并推进 Epoch，原基线已清空。"
                : "实时流配置已保存，请点击“连接实时流”启用。",
            ).then((ok) => {
              if (!hadConfig && ok) setOpen(false);
            });
          }}
        >
          {localError && (
            <div className="notice danger" role="alert">
              {localError}
            </div>
          )}
          <label>
            流标识（stream_id）
            <input
              aria-label="实时流标识"
              required
              maxLength={100}
              disabled={formDisabled}
              value={streamId}
              onChange={(e) => setStreamId(e.target.value)}
              placeholder="例如 line-a-aoi-01"
            />
          </label>
          <div className="field-grid two-col">
            <label>
              产生器名称
              <input
                aria-label="实时流产生器名称"
                required
                maxLength={200}
                disabled={formDisabled}
                value={producerName}
                onChange={(e) => setProducerName(e.target.value)}
                placeholder="例如 AOI-Upstream"
              />
            </label>
            <label>
              产生器版本
              <input
                aria-label="实时流产生器版本"
                required
                maxLength={200}
                disabled={formDisabled}
                value={producerVersion}
                onChange={(e) => setProducerVersion(e.target.value)}
                placeholder="例如 1.0.0"
              />
            </label>
          </div>
          <div className="field-grid two-col">
            <label>
              证据来源
              <select
                aria-label="实时流证据来源"
                disabled={formDisabled}
                value={provenance}
                onChange={(e) =>
                  setProvenance(
                    e.target.value as "upstream" | "synthetic_fixture",
                  )
                }
              >
                <option value="upstream">真实上游质检 (upstream)</option>
                <option value="synthetic_fixture">
                  合成演练夹具 (synthetic_fixture)
                </option>
              </select>
            </label>
            <label>
              分数语义
              <select
                aria-label="实时流分数语义"
                disabled={formDisabled}
                value={scoreSemantics}
                onChange={(e) =>
                  setScoreSemantics(
                    e.target.value as "decision_confidence" | "anomaly_score",
                  )
                }
              >
                <option value="decision_confidence">判定置信度 (0–1)</option>
                <option value="anomaly_score">异常分数 (&gt; 阈值判 NG)</option>
              </select>
            </label>
          </div>
          {scoreSemantics === "anomaly_score" && (
            <label>
              异常判定阈值
              <input
                aria-label="实时流异常判定阈值"
                type="number"
                min={0}
                step="any"
                required
                disabled={formDisabled}
                value={decisionThreshold}
                onChange={(e) => setDecisionThreshold(e.target.value)}
                placeholder="例如 0.5"
              />
            </label>
          )}
          <div className="field-grid two-col">
            <label>
              有界队列容量（16–1024）
              <input
                aria-label="实时流队列容量"
                type="number"
                min={16}
                max={1024}
                step={1}
                required
                disabled={formDisabled}
                value={queueCapacity}
                onChange={(e) => setQueueCapacity(e.target.value)}
              />
            </label>
            <label>
              结果有效期 TTL（秒，0.1–30）
              <input
                aria-label="实时流结果有效期"
                type="number"
                min={0.1}
                max={30}
                step={0.1}
                required
                disabled={formDisabled}
                value={resultTtl}
                onChange={(e) => setResultTtl(e.target.value)}
              />
            </label>
          </div>
          <label>
            单帧等待时限（秒，0.05–5）
            <input
              aria-label="实时流单帧等待时限"
              type="number"
              min={0.05}
              max={5}
              step={0.05}
              required
              disabled={formDisabled}
              value={frameWait}
              onChange={(e) => setFrameWait(e.target.value)}
            />
          </label>
          {running && (
            <p className="muted small">
              请先暂停监测，再保存或切换外部实时质检流配置。
            </p>
          )}
          <button type="submit" disabled={formDisabled}>
            保存实时流配置
          </button>
        </form>
      </details>
    </Panel>
  );
}
