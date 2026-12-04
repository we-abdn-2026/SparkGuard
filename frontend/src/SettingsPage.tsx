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
import type { State } from "./types";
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
          <div className="vision-layout">
            <div>
              <VisionPanel state={s} act={act} />
              {s.inspection_stream && (
                <Panel
                  title="外部实时质检流"
                  action={
                    <Badge
                      tone={
                        s.inspection_stream.connected
                          ? "blue"
                          : s.inspection_stream.status ===
                              "configured_pending_connect"
                            ? "orange"
                            : ""
                      }
                    >
                      {s.inspection_stream.connected
                        ? "已连接"
                        : s.inspection_stream.status ===
                            "configured_pending_connect"
                          ? "待显式连接"
                          : "未配置"}
                    </Badge>
                  }
                >
                  <dl className="fact-list">
                    <div>
                      <dt>协议版本</dt>
                      <dd>{s.inspection_stream.contract}</dd>
                    </div>
                    <div>
                      <dt>流标识 / Epoch</dt>
                      <dd>
                        {s.inspection_stream.stream_id ?? "—"} · E
                        {s.inspection_stream.stream_epoch}
                      </dd>
                    </div>
                    <div>
                      <dt>有界队列占用</dt>
                      <dd>
                        {s.inspection_stream.queue_size}/
                        {s.inspection_stream.queue_capacity}
                      </dd>
                    </div>
                    <div>
                      <dt>累计对齐 / 超时 / 冲突</dt>
                      <dd>
                        {s.inspection_stream.counters.matched} /{" "}
                        {s.inspection_stream.counters.timeout} /{" "}
                        {s.inspection_stream.counters.conflict}
                      </dd>
                    </div>
                  </dl>
                  <div className="actions">
                    <button
                      disabled={
                        !can(
                          "inspection_stream",
                          "connect_inspection_stream",
                        ) ||
                        s.running ||
                        !!s.replay ||
                        !s.inspection_stream.config ||
                        s.inspection_stream.connected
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
                        !can(
                          "inspection_stream",
                          "disconnect_inspection_stream",
                        ) ||
                        s.running ||
                        !s.inspection_stream.connected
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
                </Panel>
              )}
            </div>
            <aside className="vision-context">
              <Panel title="视觉接入与基线">
                <dl className="fact-list">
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
              </Panel>
            </aside>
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
              <MaintenancePanel />
              <DiagnosticsPanel />
              {showRemoteAdmin && <RemoteAdminPanel />}
            </div>
            <aside className="maintenance-context">
              <Panel title="会话证据" action={<Download size={19} />}>
                <a className="button" href={apiUrl("/api/export")} download>
                  <Download size={15} />
                  导出会话证据
                </a>
              </Panel>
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
