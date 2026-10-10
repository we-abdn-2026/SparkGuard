import { useEffect, useState } from "react";
import { Panel } from "./components";
import { api, downloadBackup } from "./api";

interface StorageInfo {
  database_bytes: number;
  wal_bytes: number;
  events: number;
  sessions: number;
  scope: string;
}
export function MaintenancePanel() {
  const [info, setInfo] = useState<StorageInfo>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const refresh = async (signal?: AbortSignal) => {
    try {
      setInfo(
        await api<StorageInfo>(
          "/maintenance/storage",
          "GET",
          undefined,
          signal,
        ),
      );
      setError("");
    } catch (reason) {
      if (!signal?.aborted) setError((reason as Error).message);
    }
  };
  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, []);
  return (
    <Panel title="证据存储与备份">
      {info ? (
        <dl className="fact-list">
          <div>
            <dt>会话证据占用</dt>
            <dd>
              {((info.database_bytes + info.wal_bytes) / 1024 ** 2).toFixed(1)}{" "}
              MiB
            </dd>
          </div>
          <div>
            <dt>会话 / 记录</dt>
            <dd>
              {info.sessions} / {info.events}
            </dd>
          </div>
        </dl>
      ) : (
        <p className="muted small">正在读取存储概况…</p>
      )}
      <p className="muted small">
        {info?.scope || "备份会话证据数据库。"}。不会自动删除历史证据。
      </p>
      <div className="model-actions">
        <button disabled={busy} onClick={() => void refresh()}>
          刷新存储概况
        </button>
        <button
          disabled={busy}
          onClick={() => {
            setBusy(true);
            setMessage("");
            setError("");
            void downloadBackup()
              .then(() =>
                setMessage("备份已准备并交给浏览器下载，请确认文件已保存。"),
              )
              .catch((reason) => setError((reason as Error).message))
              .finally(() => setBusy(false));
          }}
        >
          {busy ? "正在生成备份…" : "下载会话证据备份"}
        </button>
      </div>
      {message && <p role="status">{message}</p>}
      {error && (
        <p role="alert" className="notice danger">
          {error}
        </p>
      )}
      <details>
        <summary>如何恢复备份</summary>
        <p className="muted small">
          恢复为新的数据库，保留现有工作台。退出需要切换的工作台后，在终端执行；新工作台可查看历史事件，当前基线须重新建立。
        </p>
        <pre className="model-log">
          {
            "python scripts/restore_evidence.py --source <备份文件> --destination <新数据库>\npython run.py --database <新数据库>"
          }
        </pre>
        <p className="muted small">
          模型部署配置与外部数据目录需另外保留。此备份不是整个项目或设备备份。
        </p>
      </details>
    </Panel>
  );
}
