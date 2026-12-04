import { VisionPanel } from "./VisionPanel";
import { DiagnosticsPanel } from "./DiagnosticsPanel";
import { RemoteAdminPanel } from "./RemoteAdminPanel";
import { RuntimeBoundary } from "./RuntimeBoundary";
import { apiUrl } from "./api";
import { useEffect, useState } from "react";
import { PathInput } from "./PathInput";
import { Camera, FlaskConical, Cpu, Download, ShieldCheck } from "lucide-react";
import { Panel, Badge } from "./components";
import type { State } from "./types";
import { scenarios } from "./types";
import type { Act } from "./MonitorPage";
import { DatasetPanel } from "./DatasetPanel";
import { AcquisitionPanel } from "./AcquisitionPanel";
import { CompositionPanel } from "./CompositionPanel";
import { MaintenancePanel } from "./MaintenancePanel";
import { WorkflowGuide } from "./WorkflowGuide";
import { SectionTabs } from "./SectionTabs";
import { useSessionValue } from "./useSessionValue";
import { useAccess } from "./AccessContext";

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
  const { profile = "workstation", can } = useAccess();
  const sections = [
    { id: "guide", title: "操作引导" },
    { id: "capture", title: "采集准备" },
    { id: "vision", title: "视觉检测" },
    { id: "data", title: "样本与回放" },
    { id: "maintenance", title: "证据与维护" },
  ].filter((item) => profile !== "lab" || item.id === "data");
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
  const descriptions: Record<string, { title: string; detail: string }> = {
    guide: {
      title: "从数据准备到证据归档",
      detail: "按当前工作台状态衔接下一步，模型复核可选。",
    },
    capture: {
      title: "连接输入，确认取景，再留存样本",
      detail: "先连接数据源，再预览与留存；软件变化仅用于演示。",
    },
    vision: {
      title: "接入视觉检测，重新确认参考基线",
      detail: "视觉检测源属于采集与基线链路，与 Spark 文本复核引擎独立。",
    },
    data: {
      title: "导入固定数据，建立可重复回放",
      detail: "管理现有样本；需要跨批次组合时再展开编排。",
    },
    maintenance: {
      title: "保存证据，维护本机工作空间",
      detail: "先查看备份与保留范围，再执行维护。恢复只创建新副本。",
    },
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
          <p>
            {profile === "lab"
              ? "管理固定数据与离线回放；实时采集在边缘工位完成。"
              : "管理数据输入、样本回放与证据存储。模型部署在本地模型页完成。"}
          </p>
        </div>
        <Badge>
          <ShieldCheck size={13} />
          {profile === "lab" ? "离线实验台" : "本地工作站"}
        </Badge>
      </div>
      <SectionTabs
        id="settings"
        label="工作空间分区"
        items={sections}
        value={activeSection}
        onChange={selectSection}
      />
      <div className="section-context">
        <h2>{descriptions[activeSection].title}</h2>
        <p>{descriptions[activeSection].detail}</p>
      </div>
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
                <p className="muted small">
                  连接后先在预检区检查取景，再建立正常基线。未连接摄像头时可使用合成样本。
                </p>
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
                  软件扰动演示 <Badge tone="orange">演示</Badge>
                  <span>
                    {s.scenario === "none"
                      ? "未应用扰动，按需展开"
                      : `已应用：${scenarios[s.scenario]}`}
                  </span>
                </summary>
                <Panel title="扰动演示" action={<FlaskConical size={19} />}>
                  <p className="muted small">
                    软件扰动不改变设备参数。场景标签保留在证据中，不传给模型作为原因提示。
                  </p>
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
              <div className="notice small">
                预览不计入监测。确认取景后前往基线页采集正常参考，再开始监测。
              </div>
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
                <p className="muted small">
                  切换／重载视觉模型会清空当前基线并暂停监测，但保留历史事件。请确认检测源与取景后重新建立参考基线。
                </p>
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
        id="settings-panel-data"
        aria-labelledby="settings-tab-data"
        hidden={activeSection !== "data"}
      >
        <div className="data-workspace">
          <DatasetPanel state={s} act={act} />
          {profile !== "edge" && (
            <details className="settings-disclosure">
              <summary>
                跨批次数据集编排 <span>组合已留存样本，发布新的固定数据集</span>
              </summary>
              <CompositionPanel state={s} />
            </details>
          )}
        </div>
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
              <Panel title="证据与运行边界" action={<ShieldCheck size={19} />}>
                <dl className="fact-list">
                  <div>
                    <dt>数据存储</dt>
                    <dd>当前工作台设备</dd>
                  </div>
                  <div>
                    <dt>证据内容</dt>
                    <dd>图像指标、事件与人工记录</dd>
                  </div>
                  <div>
                    <dt>模型输入</dt>
                    <dd>结构化文本指标</dd>
                  </div>
                  <div>
                    <dt>执行权限</dt>
                    <dd>仅人工核验</dd>
                  </div>
                </dl>
                <p className="muted">
                  导出当前会话的完整测量、事件和核验记录，文件内保留数据来源与失败记录。
                </p>
                <a className="button" href={apiUrl("/api/export")} download>
                  <Download size={15} />
                  导出会话证据
                </a>
              </Panel>
              <Panel title="本地模型" action={<Cpu size={19} />}>
                <p className="muted">
                  在本地模型页准备、运行和维护 Spark 复核推理引擎。
                </p>
                <a className="button" href="#models">
                  <Cpu size={15} />
                  管理本地模型
                </a>
              </Panel>
            </aside>
          </div>
        )}
      </section>
      {profile !== "lab" && <RuntimeBoundary state={s} />}
    </>
  );
}
