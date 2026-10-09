import { useState } from "react";
import { ScanEye } from "lucide-react";
import { Panel, Badge } from "./components";
import type { State } from "./types";
import type { Act } from "./MonitorPage";
import { api } from "./api";

const statusLabels = {
  disabled: "未连接",
  loading: "加载中",
  ready: "已就绪",
  processing: "推理中",
  failed: "进程不可用",
};

export function VisionPanel({ state: s, act }: { state: State; act: Act }) {
  const [path, setPath] = useState("");
  const [timeout, setTimeout] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const runtime = s.vision_runtime;
  const blocked =
    busy ||
    s.running ||
    !!s.replay ||
    runtime.pending ||
    runtime.status === "loading";
  return (
    <Panel
      title="本地视觉检测"
      eyebrow="VISUAL INFERENCE"
      action={<ScanEye size={19} />}
    >
      <Badge tone={runtime.status === "failed" ? "orange" : "blue"}>
        {statusLabels[runtime.status]}
      </Badge>
      <p className="muted small">
        使用固定正常模型检测当前采集帧。连接或重载后需重新建立工位基线；原图继续用于成像观测。
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          setBusy(true);
          setError("");
          void api("/vision/connect", "POST", {
            path,
            timeout_seconds: timeout,
          })
            .catch((reason: Error) => setError(reason.message))
            .finally(() => setBusy(false));
        }}
      >
        <label>
          视觉模型目录
          <input
            aria-label="视觉模型目录"
            required
            value={path}
            onChange={(event) => setPath(event.target.value)}
            placeholder="/path/to/verified-model"
          />
        </label>
        <label>
          单帧推理时限（秒）
          <input
            aria-label="单帧推理时限"
            type="number"
            min="0.1"
            max="10"
            step="0.1"
            value={timeout}
            onChange={(event) => setTimeout(Number(event.target.value))}
          />
        </label>
        <button disabled={blocked} type="submit">
          {busy ? "正在加载…" : "连接／重载视觉模型"}
        </button>
        <button
          disabled={blocked || runtime.status === "disabled"}
          type="button"
          className="secondary"
          onClick={() =>
            void act(
              "/vision",
              undefined,
              "已切回演示代理，请重新建立基线。",
              "DELETE",
            )
          }
        >
          切回演示代理
        </button>
      </form>
      {(error || runtime.error) && (
        <p className="notice danger" role="alert">
          {error || runtime.error}
        </p>
      )}
      {runtime.model_id && (
        <p className="muted small">
          模型版本 {runtime.model_id.slice(0, 12)} ·{" "}
          {runtime.mode === "aligned" ? "姿态对齐" : "原图检测"}
        </p>
      )}
      {runtime.last_ms != null && (
        <p className="muted small">
          上次推理观测耗时 {runtime.last_ms.toFixed(1)} ms（含进程通信与调度）
        </p>
      )}
      <p className="muted small">
        当前公开数据配置仍存在误报与漏检，判定供人工核验。视频连接成功不代表真实工位验证。
      </p>
    </Panel>
  );
}
