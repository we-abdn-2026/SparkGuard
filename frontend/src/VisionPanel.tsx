import { RotateCcw, ScanEye, ShieldCheck } from "lucide-react";
import { Suspense, lazy, useEffect, useRef, useState } from "react";
import { useAccess } from "./AccessContext";
import { useApi } from "./ApiScope";
import { Badge, Panel } from "./components";
import type { Act } from "./MonitorPage";
import { PathInput } from "./PathInput";
import { InlineSkeleton } from "./Skeleton";
import type { Bundle, Incident, State } from "./types";

const GeometricRoiEditor = lazy(() =>
  import("./GeometricRoiEditor").then((m) => ({
    default: m.GeometricRoiEditor,
  })),
);

interface AdaptationInfo {
  parent_model_id: string;
  session: string;
  incident_id: number;
  assessment_id: number;
  image_sha256: string;
  added_patches: number;
  bank_size_before: number;
  bank_size_after: number;
  score_before: number;
  score_after: number;
  actor: string;
  note: string;
}

interface VisualAsset {
  id: string;
  name: string;
  mode: string;
  method?: string;
  file_status: string;
  created: number;
  parent_model_id?: string | null;
  adaptation?: AdaptationInfo | null;
}

interface AdaptationPreview {
  parent_model_id: string;
  parent_name: string;
  mode: string;
  decision_threshold: number;
  session: string;
  incident_id: number;
  assessment_id: number;
  image_sha256: string;
  max_new_patches: number;
  added_patches: number;
  bank_size_before: number;
  bank_size_after: number;
  score_before: number;
  is_ng_before: boolean;
  score_after: number;
  is_ng_after: boolean;
  preview_token: string;
  immutable_guarantee: string;
}

const methodLabels: Record<string, string> = {
  "padim-resnet18-v1": "PaDiM ResNet18",
  "frozen-padim-v1": "封存 PaDiM",
  "dense-patch-memory-v1": "稠密记忆库 DensePatchMemory",
  "stratified-shrinkage-padim-v1": "分层收缩 PaDiM（几何裁剪／鲁棒分位）",
};
const visionModeLabels: Record<string, string> = {
  raw: "原图",
  aligned: "姿态对齐",
  roi_crop: "几何 ROI 裁剪",
  aligned_roi_crop: "姿态对齐 + 几何裁剪",
};
interface Selection {
  model_id: string;
  timeout_seconds: number;
  created: number;
}
interface Catalog {
  assets: VisualAsset[];
  selections: Selection[];
  error: string;
  retired?: {
    retirement_id: string;
    asset: VisualAsset;
    removed: number;
    files_present: boolean;
  }[];
}
const statusLabels = {
  disabled: "未连接",
  loading: "加载中",
  ready: "已就绪",
  processing: "推理中",
  failed: "服务不可用",
};
const fileLabels: Record<string, string> = {
  compatible: "登记时校验通过",
  changed: "文件变化，需恢复文件或更换版本",
  missing: "文件缺失",
  incompatible: "方法版本不兼容",
};

export function VisionPanel({ state: s, act }: { state: State; act: Act }) {
  const { api } = useApi();

  const { can } = useAccess();
  const [catalog, setCatalog] = useState<Catalog>({
    assets: [],
    selections: [],
    error: "",
  });
  const [selected, setSelected] = useState("");
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [timeout, setTimeout] = useState(s.vision_runtime.timeout_seconds ?? 2);
  const initialized = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [repairPath, setRepairPath] = useState("");
  const [protocol, setProtocol] = useState("");
  const [weights, setWeights] = useState("");
  const [releaseName, setReleaseName] = useState("");
  const [message, setMessage] = useState("");
  const [removal, setRemoval] = useState<{
    model_id: string;
    name: string;
    bytes: number;
    historical_events: number;
    token: string;
    scope: string;
  }>();
  const [benignIncidents, setBenignIncidents] = useState<Incident[]>([]);
  const [benignNextBefore, setBenignNextBefore] = useState<number | null>(null);
  const [adaptIncidentId, setAdaptIncidentId] = useState("");
  const [adaptMaxPatches, setAdaptMaxPatches] = useState(32);
  const [adaptName, setAdaptName] = useState("");
  const [adaptNote, setAdaptNote] = useState("");
  const [adaptPreview, setAdaptPreview] = useState<AdaptationPreview | null>(
    null,
  );
  const runtime = s.vision_runtime;
  const refresh = async (signal?: AbortSignal) => {
    try {
      const next = await api<Catalog>(
        "/vision/models",
        "GET",
        undefined,
        signal,
      );
      if (signal?.aborted) return;
      setCatalog(next);
      const recent = next.selections.at(-1);
      if (!initialized.current) {
        setTimeout(runtime.timeout_seconds ?? recent?.timeout_seconds ?? 2);
        initialized.current = true;
      }
      setSelected(
        (value) =>
          (next.assets.some((item) => item.id === value) ? value : "") ||
          (next.assets.some((item) => item.id === runtime.model_id)
            ? runtime.model_id
            : "") ||
          recent?.model_id ||
          next.assets[0]?.id ||
          "",
      );
      setError("");
      setRemoval(undefined);
    } catch (reason) {
      if (!signal?.aborted) setError((reason as Error).message);
    }
  };
  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [runtime.model_id]);
  const asset = catalog.assets.find((item) => item.id === selected);
  useEffect(() => {
    setAdaptPreview(null);
    if (asset?.method !== "dense-patch-memory-v1") return;
    const controller = new AbortController();
    void api<{ items: Incident[]; next_before: number | null }>(
      `/sessions/${s.session}/incidents?page=true&limit=50&status=done`,
      "GET",
      undefined,
      controller.signal,
    )
      .then((res) => {
        if (controller.signal.aborted) return;
        const eligible = res.items.filter(
          (inc) =>
            inc.assessment?.outcome === "false_alarm" &&
            inc.assessment?.product_verdict === "ok",
        );
        setBenignIncidents(eligible);
        setBenignNextBefore(res.next_before);
        if (eligible.length > 0 && !adaptIncidentId) {
          setAdaptIncidentId(String(eligible[0].id));
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setBenignIncidents([]);
          setBenignNextBefore(null);
        }
      });
    return () => controller.abort();
  }, [selected, asset?.method, s.session, s.event_revision]);
  const blocked =
    busy ||
    s.running ||
    !!s.replay ||
    runtime.pending ||
    runtime.status === "loading" ||
    s.model.pending;
  const inactive =
    runtime.model_id !== selected || runtime.status === "disabled";
  const current = catalog.assets.find((item) => item.id === runtime.model_id);
  const rollbackSource = current?.parent_model_id
    ? current
    : asset?.parent_model_id
      ? asset
      : undefined;
  const rollbackParent = rollbackSource?.parent_model_id
    ? catalog.assets.find((item) => item.id === rollbackSource.parent_model_id)
    : undefined;
  const previous = [...catalog.selections]
    .reverse()
    .find(
      (item) =>
        item.model_id !== runtime.model_id ||
        item.timeout_seconds !== runtime.timeout_seconds,
    );
  const connect = async (model_id: string, timeout_seconds: number) => {
    if (
      await act(
        "/vision/connect",
        { model_id, timeout_seconds },
        "视觉模型已加载，请重新建立基线。",
      )
    )
      await refresh();
  };
  return (
    <Panel title="本地视觉检测" action={<ScanEye size={19} />}>
      <Badge tone={runtime.status === "failed" ? "orange" : "blue"}>
        {statusLabels[runtime.status]}
      </Badge>
      <p className="muted small">
        视觉模型读取图像，复核模型读取文本指标。加载、重载或停用视觉模型会清空当前基线，历史事件保留。
      </p>

      <p className="small">
        当前模型：
        {current?.name ||
          (runtime.model_id ? "从目录直接连接的模型" : "未加载")}
      </p>
      {runtime.timeout_seconds != null && (
        <p className="muted small">
          当前单帧时限：{runtime.timeout_seconds} 秒。下方设置用于下一次加载。
        </p>
      )}
      {catalog.assets.length ? (
        <>
          <label>
            已登记视觉模型
            <select
              aria-label="已登记视觉模型"
              value={selected}
              disabled={blocked}
              onChange={(event) => setSelected(event.target.value)}
            >
              <option value="" disabled>
                选择模型版本
              </option>
              {catalog.assets.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} ·{" "}
                  {item.method
                    ? (methodLabels[item.method] ?? item.method)
                    : "固定配方"}{" "}
                  · {visionModeLabels[item.mode] ?? item.mode}
                </option>
              ))}
            </select>
          </label>
          {asset && (
            <p className="muted small">
              {asset.method
                ? `${methodLabels[asset.method] ?? asset.method} · `
                : ""}
              {visionModeLabels[asset.mode] ?? asset.mode} ·{" "}
              {fileLabels[asset.file_status]} · 登记于{" "}
              {new Date(asset.created * 1000).toLocaleString("zh-CN")}
              。加载时重新核验文件与兼容性。
            </p>
          )}
          {asset?.parent_model_id && asset.adaptation && (
            <div className="notice">
              <strong>受控记忆库派生版本</strong> · 父版本{" "}
              {catalog.assets.find((x) => x.id === asset.parent_model_id)
                ?.name ?? asset.parent_model_id.slice(0, 12)}
              {" · "}源自事件 #{asset.adaptation.incident_id}（评估 #
              {asset.adaptation.assessment_id}） · 新增{" "}
              {asset.adaptation.added_patches} 块（
              {asset.adaptation.bank_size_before} →{" "}
              {asset.adaptation.bank_size_after}） · 异常分{" "}
              {asset.adaptation.score_before.toFixed(3)} →{" "}
              {asset.adaptation.score_after.toFixed(3)}
            </div>
          )}
          <label>
            单帧推理时限（秒）
            <input
              aria-label="单帧推理时限"
              type="number"
              min="0.1"
              max="10"
              step="0.1"
              disabled={!can("vision", "connect_vision") || blocked}
              value={timeout}
              onChange={(event) => setTimeout(Number(event.target.value))}
            />
          </label>
        </>
      ) : (
        <p className="muted small">
          还没有登记视觉模型。展开下方入口，导入已有的固定配方目录；登记不会启动推理或改变基线。
        </p>
      )}
      <div className="model-actions">
        <button disabled={busy} onClick={() => void refresh()}>
          刷新视觉资产
        </button>
        <button
          disabled={
            !can("vision", "connect_vision") ||
            blocked ||
            !asset ||
            asset.file_status !== "compatible"
          }
          onClick={() => void connect(selected, timeout)}
        >
          连接／重载视觉模型
        </button>
        <button
          disabled={
            !can("vision", "disconnect_vision") ||
            blocked ||
            runtime.status === "disabled"
          }
          className="secondary"
          onClick={() =>
            void act(
              "/vision",
              undefined,
              "已停用视觉模型，切回演示检测，请重新建立基线。",
              "DELETE",
            )
          }
        >
          停用视觉模型，切回演示检测
        </button>
        <button
          disabled={
            !can("vision", "connect_vision") ||
            blocked ||
            !previous ||
            catalog.assets.find((item) => item.id === previous.model_id)
              ?.file_status !== "compatible"
          }
          onClick={() => {
            if (previous) {
              setSelected(previous.model_id);
              setTimeout(previous.timeout_seconds);
              void connect(previous.model_id, previous.timeout_seconds);
            }
          }}
        >
          恢复最近保存的视觉配置
        </button>
        {rollbackSource && (
          <button
            type="button"
            disabled={
              !can("vision_adaptation", "rollback_model") ||
              blocked ||
              !rollbackParent ||
              rollbackParent.file_status !== "compatible"
            }
            onClick={async () => {
              setBusy(true);
              setError("");
              setMessage("");
              try {
                const res = await api<{
                  active_model_id: string;
                }>(`/vision/models/${rollbackSource.id}/rollback`, "POST", {
                  timeout_seconds: timeout,
                });
                setSelected(res.active_model_id);
                await refresh();
                setMessage(
                  "已一键回滚至适配前父视觉模型版本，请重新建立正常基线。",
                );
              } catch (reason) {
                setError((reason as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <RotateCcw size={15} />
            回滚至适配前父版本
          </button>
        )}
      </div>
      {blocked && (
        <p className="muted small">
          请先暂停监测、结束回放并等待当前加载／推理或复核完成，再维护视觉模型。
        </p>
      )}
      <details>
        <summary>登记视觉模型目录</summary>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            setBusy(true);
            setError("");
            void api<VisualAsset>("/vision/models/import", "POST", {
              path,
              name,
            })
              .then(async (item) => {
                setSelected(item.id);
                await refresh();
                setPath("");
                setName("");
              })
              .catch((reason) => setError((reason as Error).message))
              .finally(() => setBusy(false));
          }}
        >
          <label>
            显示名称
            <input
              aria-label="视觉模型显示名称"
              required
              maxLength={100}
              value={name}
              disabled={!can("vision", "import_visual_asset") || busy}
              onChange={(event) => setName(event.target.value)}
              placeholder="例如 PCB4 正常参考模型"
            />
          </label>
          <PathInput
            label="视觉模型目录"
            value={path}
            onChange={setPath}
            directory
            disabled={!can("vision", "import_visual_asset") || busy}
            placeholder="填写后端设备上的固定配方目录"
          />
          <button
            disabled={!can("vision", "import_visual_asset") || busy}
            type="submit"
          >
            {busy ? "正在登记…" : "校验并登记视觉模型"}
          </button>
        </form>
        <p className="muted small">
          完整校验后复制到工作台管理目录，原文件保持原样。支持导出的 PaDiM
          与稠密特征记忆库（DensePatchMemory）固定配方，不能导入任意未校验训练模型。
        </p>
      </details>
      {asset?.method === "dense-patch-memory-v1" && (
        <details>
          <summary>免重训误报消除（生成不可变新记忆库版本）</summary>
          <p className="muted small">
            仅针对人工复核明确判定为「误报（false_alarm）且产品
            OK」的冻结事件，提取高残差良性局部块生成全新候选版本；原父版本目录与模型身份保持只读不变，随时支持一键回滚。
          </p>
          {benignIncidents.length > 0 && (
            <label>
              快捷选择已复核良性误报事件
              <select
                aria-label="当前会话良性误报事件"
                disabled={!can("vision_adaptation", "adapt_preview") || blocked}
                value={
                  benignIncidents.some(
                    (inc) => String(inc.id) === adaptIncidentId,
                  )
                    ? adaptIncidentId
                    : ""
                }
                onChange={(e) => {
                  if (e.target.value) {
                    setAdaptIncidentId(e.target.value);
                    setAdaptPreview(null);
                  }
                }}
              >
                <option value="">手工指定其他事件编号…</option>
                {benignIncidents.map((inc) => (
                  <option key={inc.id} value={String(inc.id)}>
                    事件 #{inc.id} · 帧 {inc.frame}（B
                    {inc.baseline_generation}）
                  </option>
                ))}
              </select>
            </label>
          )}
          {benignNextBefore !== null && (
            <button
              type="button"
              className="text-button"
              disabled={busy}
              onClick={async () => {
                try {
                  const more = await api<{
                    items: Incident[];
                    next_before: number | null;
                  }>(
                    `/sessions/${s.session}/incidents?page=true&limit=50&status=done&before=${benignNextBefore}`,
                  );
                  const eligible = more.items.filter(
                    (inc) =>
                      inc.assessment?.outcome === "false_alarm" &&
                      inc.assessment?.product_verdict === "ok",
                  );
                  setBenignIncidents((prev) => {
                    const seen = new Set(prev.map((x) => x.id));
                    return [
                      ...prev,
                      ...eligible.filter((x) => !seen.has(x.id)),
                    ];
                  });
                  setBenignNextBefore(more.next_before);
                } catch (reason) {
                  setError((reason as Error).message);
                }
              }}
            >
              加载更早已复核事件
            </button>
          )}
          <div className="field-grid two-col">
            <label>
              良性误报事件编号
              <input
                aria-label="良性误报事件编号"
                type="number"
                min={1}
                disabled={!can("vision_adaptation", "adapt_preview") || blocked}
                value={adaptIncidentId}
                onChange={(e) => {
                  setAdaptIncidentId(e.target.value);
                  setAdaptPreview(null);
                }}
                placeholder="输入已判定为误报+产品OK的事件编号"
              />
            </label>
            <label>
              单次最多增量块数（1–128）
              <input
                aria-label="单次最多增量块数"
                type="number"
                min={1}
                max={128}
                disabled={!can("vision_adaptation", "adapt_preview") || blocked}
                value={adaptMaxPatches}
                onChange={(e) => {
                  setAdaptMaxPatches(Number(e.target.value));
                  setAdaptPreview(null);
                }}
              />
            </label>
          </div>
          <div className="actions">
            <button
              type="button"
              disabled={
                !can("vision_adaptation", "adapt_preview") ||
                blocked ||
                !adaptIncidentId
              }
              onClick={async () => {
                const incNum = Number(adaptIncidentId);
                if (!Number.isInteger(incNum) || incNum < 1) return;
                setBusy(true);
                setError("");
                setMessage("");
                setAdaptPreview(null);
                try {
                  const incBundle = await api<Bundle>(
                    `/sessions/${s.session}/incidents/${incNum}`,
                  );
                  const latestAss = incBundle.assessments.at(-1);
                  const imgSha = incBundle.current_image_sha256;
                  if (!latestAss || !imgSha) {
                    throw new Error(
                      "所选事件缺少最新结构化人工结论或冻结原图摘要",
                    );
                  }
                  const preview = await api<AdaptationPreview>(
                    `/vision/models/${asset.id}/adapt-preview`,
                    "POST",
                    {
                      session: s.session,
                      incident_id: incNum,
                      assessment_id: latestAss.id,
                      image_sha256: imgSha,
                      max_new_patches: adaptMaxPatches,
                    },
                  );
                  setAdaptPreview(preview);
                  if (!adaptName) {
                    setAdaptName(`${asset.name}-消误报#${incNum}`);
                  }
                } catch (reason) {
                  setError((reason as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              预览影响评估
            </button>
          </div>
          {adaptPreview && adaptPreview.parent_model_id === asset.id && (
            <div className="adapt-preview-card">
              <div className="adapt-preview-stats">
                <div>
                  <span>该事件异常分变化</span>
                  <strong>
                    {adaptPreview.score_before.toFixed(3)} →{" "}
                    {adaptPreview.score_after.toFixed(3)}（阈值{" "}
                    {adaptPreview.decision_threshold.toFixed(3)}）
                  </strong>
                </div>
                <div>
                  <span>记忆库块数（上限 4096）</span>
                  <strong>
                    {adaptPreview.bank_size_before} →{" "}
                    {adaptPreview.bank_size_after}（+
                    {adaptPreview.added_patches}）
                  </strong>
                </div>
              </div>
              <p className="muted small">{adaptPreview.immutable_guarantee}</p>
              <label>
                新候选视觉版本名称
                <input
                  aria-label="新候选视觉版本名称"
                  required
                  maxLength={100}
                  disabled={!can("vision_adaptation", "adapt_apply") || blocked}
                  value={adaptName}
                  onChange={(e) => setAdaptName(e.target.value)}
                />
              </label>
              <label>
                适配备注（可选）
                <input
                  aria-label="适配备注"
                  maxLength={500}
                  disabled={!can("vision_adaptation", "adapt_apply") || blocked}
                  value={adaptNote}
                  onChange={(e) => setAdaptNote(e.target.value)}
                  placeholder="例如：消除批次表面拉丝反光导致的边界误报"
                />
              </label>
              <button
                type="button"
                className="primary"
                disabled={
                  !can("vision_adaptation", "adapt_apply") ||
                  blocked ||
                  !adaptName.trim()
                }
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  setMessage("");
                  try {
                    const result = await api<{
                      asset: VisualAsset;
                    }>(`/vision/models/${asset.id}/adapt-apply`, "POST", {
                      name: adaptName.trim(),
                      session: adaptPreview.session,
                      incident_id: adaptPreview.incident_id,
                      assessment_id: adaptPreview.assessment_id,
                      image_sha256: adaptPreview.image_sha256,
                      preview_token: adaptPreview.preview_token,
                      max_new_patches: adaptPreview.max_new_patches,
                      note: adaptNote,
                    });
                    setAdaptPreview(null);
                    setSelected(result.asset.id);
                    await refresh();
                    setMessage(
                      `已生成不可变新记忆库版本「${result.asset.name}」，原父版本保留不变。可显式连接加载或随时一键回滚。`,
                    );
                  } catch (reason) {
                    setError((reason as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                <ShieldCheck size={15} />
                生成新记忆库候选版本
              </button>
            </div>
          )}
        </details>
      )}
      <details>
        <summary>从研发封存协议登记</summary>
        <p className="muted small">
          选择完整封存协议目录及官方 ResNet18
          权重。保留原阈值、ROI、统计和封存回执；不训练、不重新标定、不读取最终集。当前只支持封存
          PaDiM 系列，登记后仍需显式加载。
        </p>
        <form
          onSubmit={async (event) => {
            event.preventDefault();
            setBusy(true);
            setError("");
            setMessage("");
            try {
              const item = await api<VisualAsset>(
                "/vision/models/import-release",
                "POST",
                { protocol, weights, name: releaseName },
              );
              setSelected(item.id);
              await refresh();
              setMessage(
                "封存模型已登记，原协议与阈值保留。请显式加载并重新建立基线。",
              );
            } catch (reason) {
              setError((reason as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          <label>
            封存模型显示名称
            <input
              disabled={!can("vision", "import_visual_release")}
              aria-label="封存模型显示名称"
              required
              maxLength={100}
              value={releaseName}
              onChange={(e) => setReleaseName(e.target.value)}
            />
          </label>
          <PathInput
            label="研发封存协议目录"
            value={protocol}
            onChange={setProtocol}
            directory
            disabled={!can("vision", "import_visual_release") || busy}
          />
          <PathInput
            label="官方视觉权重文件"
            value={weights}
            onChange={setWeights}
            disabled={!can("vision", "import_visual_release") || busy}
          />
          <button disabled={!can("vision", "import_visual_release") || blocked}>
            校验封存协议并登记
          </button>
        </form>
      </details>
      {asset && (
        <details>
          <summary>修复与卸载所选视觉版本</summary>
          <p className="muted small">
            修复仅接收同一版本的完整部署配方，不能替换阈值或模型身份。原受损目录保留在修复备份区。卸载移至本机回收区，历史证据与原导入目录保留。
          </p>
          <PathInput
            label="同版本修复配方目录"
            value={repairPath}
            onChange={setRepairPath}
            directory
            disabled={!can("vision", "repair_visual_asset") || busy}
          />
          <div className="actions">
            <button
              disabled={
                !can("vision", "repair_visual_asset") ||
                blocked ||
                !inactive ||
                !repairPath
              }
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  await api(`/vision/models/${selected}/repair`, "POST", {
                    path: repairPath,
                  });
                  await refresh();
                  setMessage(
                    "视觉资产已按原身份修复，受损副本保留。请显式加载。",
                  );
                } catch (reason) {
                  setError((reason as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              校验并修复此版本
            </button>
            <button
              disabled={blocked || !inactive}
              onClick={async () => {
                setBusy(true);
                setError("");
                setRemoval(undefined);
                try {
                  setRemoval(
                    await api(`/vision/models/${selected}/removal-preview`),
                  );
                } catch (reason) {
                  setError((reason as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              预览卸载此版本
            </button>
          </div>
          {!inactive && (
            <p className="muted small">所选模型正在使用，请先停用或切换。</p>
          )}
          {removal && removal.model_id === selected && (
            <div className="notice">
              <p>
                {removal.name} · {(removal.bytes / 1024 ** 2).toFixed(1)} MiB ·
                当前证据库关联记录 {removal.historical_events} 条。
              </p>
              <p>{removal.scope}</p>
              <button
                disabled={
                  !can("vision", "remove_visual_asset") || blocked || !inactive
                }
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await api(`/vision/models/${selected}/remove`, "POST", {
                      token: removal.token,
                    });
                    setSelected("");
                    setRemoval(undefined);
                    await refresh();
                    setMessage(
                      "版本已移至本机回收区，历史证据保留。可在下方恢复。",
                    );
                  } catch (reason) {
                    setError((reason as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                确认移至回收区
              </button>
            </div>
          )}
        </details>
      )}
      {!!catalog.retired?.length && (
        <details>
          <summary>视觉版本回收区 · {catalog.retired.length}</summary>
          <p className="muted small">
            回收版本仍占本机空间，不自动删除。恢复会再次核验文件和版本，不自动加载。
          </p>
          {catalog.retired.map((item) => (
            <div key={item.retirement_id} className="operation-record">
              <p>
                {item.asset.name} ·{" "}
                {new Date(item.removed * 1000).toLocaleString("zh-CN")}
              </p>
              <button
                disabled={
                  !can("vision", "restore_visual_asset") ||
                  blocked ||
                  !item.files_present
                }
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    const restored = await api<VisualAsset>(
                      `/vision/models/retired/${item.retirement_id}/restore`,
                      "POST",
                    );
                    setSelected(restored.id);
                    await refresh();
                    setMessage("视觉版本已恢复到可选目录，尚未加载。");
                  } catch (reason) {
                    setError((reason as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                恢复此视觉版本
              </button>
            </div>
          ))}
        </details>
      )}
      {message && <p role="status">{message}</p>}
      {(error ||
        catalog.error ||
        s.vision_management_error ||
        runtime.error) && (
        <p className="notice danger" role="alert">
          {error || catalog.error || s.vision_management_error || runtime.error}
        </p>
      )}
      <details className="roi-editor-drawer">
        <summary>v4 几何 ROI 裁剪绘制工具（矩形 / 多边形）</summary>
        <Suspense
          fallback={<InlineSkeleton rows={4} label="正在加载 ROI 绘制画布…" />}
        >
          <GeometricRoiEditor
            frameCount={s.frame_count}
            hasBaseline={Boolean(s.baseline)}
          />
        </Suspense>
      </details>
      {catalog.selections.length > 0 && (
        <details>
          <summary>最近保存的视觉配置</summary>
          <p className="muted small">
            配置记录用于显式重新加载；重启工作台不会自动启用视觉模型。已保存配置不代表当前模型运行中。
          </p>
          {[...catalog.selections]
            .reverse()
            .slice(0, 5)
            .map((item) => (
              <p className="small" key={item.created}>
                {
                  catalog.assets.find((asset) => asset.id === item.model_id)
                    ?.name
                }{" "}
                · {item.timeout_seconds} 秒 ·{" "}
                {new Date(item.created * 1000).toLocaleString("zh-CN")}
              </p>
            ))}
        </details>
      )}
      {runtime.last_ms != null && (
        <p className="muted small">
          上次推理观测耗时 {runtime.last_ms.toFixed(1)} ms
        </p>
      )}
      <p className="muted small">
        当前公开数据配置仍有误报与漏检，判定供人工核验。
      </p>
    </Panel>
  );
}
