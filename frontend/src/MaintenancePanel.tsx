import { useEffect, useState } from "react";
import { useAccess } from "./AccessContext";
import { downloadBackup } from "./api";
import { useApi } from "./ApiScope";
import { Panel } from "./components";

interface StorageInfo {
  database_bytes: number;
  wal_bytes: number;
  events: number;
  sessions: number;
  scope: string;
}
export function MaintenancePanel() {
  const { api, apiUrl } = useApi();

  const { can } = useAccess();
  const [info, setInfo] = useState<StorageInfo>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [before, setBefore] = useState(
    new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10),
  );
  const [keep, setKeep] = useState(5);
  const [preview, setPreview] = useState<{
    token: string;
    events: number;
    payload_bytes: number;
    sessions: { session: string; count: number }[];
  }>();
  const [archives, setArchives] = useState<
    {
      id: string;
      created?: number;
      events?: number;
      bytes?: number;
      error?: string;
    }[]
  >([]);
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
      setArchives(
        await api<typeof archives>(
          "/maintenance/archives",
          "GET",
          undefined,
          signal,
        ),
      );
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
        工作空间备份含受管样本、留存、结果、视觉资产及配置。会话备份仅包含当前会话证据数据库。
      </p>
      <div className="model-actions">
        <button
          disabled={!can("maintenance", "workspace_backup") || busy}
          onClick={() => {
            setBusy(true);
            setError("");
            setMessage("");
            void downloadBackup(true)
              .then(() =>
                setMessage("工作空间备份已交给浏览器下载，请确认文件已保存。"),
              )
              .catch((reason) => setError(reason.message))
              .finally(() => setBusy(false));
          }}
        >
          {busy ? "维护处理中…" : "下载工作空间备份"}
        </button>
        <button disabled={busy} onClick={() => void refresh()}>
          刷新存储概况
        </button>
        <button
          disabled={!can("maintenance", "backup") || busy}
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

      <details>
        <summary>旧会话归档与空间管理</summary>
        <p className="muted small">
          当前会话始终保留，旧会话先完整归档并核验，再从活动数据库释放。图像、人工记录和失败证据一同保留。
        </p>
        <label>
          仅归档此日期前结束的会话
          <input
            disabled={!can("maintenance", "retention")}
            aria-label="归档截止日期"
            type="date"
            value={before}
            onChange={(e) => {
              setBefore(e.target.value);
              setPreview(undefined);
            }}
          />
        </label>
        <label>
          至少保留最近会话数
          <input
            disabled={!can("maintenance", "retention")}
            aria-label="保留会话数"
            type="number"
            min="1"
            max="10000"
            value={keep}
            onChange={(e) => {
              setKeep(Number(e.target.value));
              setPreview(undefined);
            }}
          />
        </label>
        <button
          disabled={
            !can("maintenance", "retention") || busy || !before || keep < 1
          }
          onClick={async () => {
            setBusy(true);
            setError("");
            setPreview(undefined);
            try {
              setPreview(
                await api("/maintenance/retention-preview", "POST", {
                  before: new Date(before).getTime() / 1000,
                  keep_latest: keep,
                }),
              );
            } catch (reason) {
              setError((reason as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          预览保留范围
        </button>
        {preview && (
          <div className="notice">
            <p>
              将归档 {preview.sessions.length} 个会话 / {preview.events}{" "}
              条记录（载荷约 {(preview.payload_bytes / 1024 ** 2).toFixed(1)}{" "}
              MiB）。当前会话与最近 {keep} 个会话保留。
            </p>
            <ul>
              {preview.sessions.map((item) => (
                <li key={item.session}>
                  {item.session.slice(0, 12)} · {item.count} 条记录
                </li>
              ))}
            </ul>
            <button
              disabled={
                !can("maintenance", "archive") ||
                busy ||
                !preview.sessions.length
              }
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  const result = await api<{ scope: string }>(
                    "/maintenance/archive",
                    "POST",
                    {
                      before: new Date(before).getTime() / 1000,
                      keep_latest: keep,
                      token: preview.token,
                    },
                  );
                  setMessage(result.scope);
                  setPreview(undefined);
                  await refresh();
                } catch (reason) {
                  setError((reason as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              确认归档并释放旧会话
            </button>
          </div>
        )}
        <button
          disabled={!can("maintenance", "compact") || busy}
          onClick={async () => {
            setBusy(true);
            setError("");
            try {
              await api("/maintenance/compact", "POST");
              setMessage("活动数据库未使用空间已回收，原记录保留。");
              await refresh();
            } catch (reason) {
              setError((reason as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          回收数据库未使用空间
        </button>

        {archives.map((item) => (
          <p key={item.id}>
            {item.error ? (
              <span role="alert">{item.error}</span>
            ) : (
              <a href={apiUrl(`/api/maintenance/archives/${item.id}`)}>
                下载归档 ·{" "}
                {item.created
                  ? new Date(item.created * 1000).toLocaleString("zh-CN")
                  : ""}{" "}
                · {item.events} 条
              </a>
            )}
          </p>
        ))}
      </details>
      {message && <p role="status">{message}</p>}
      {error && (
        <p role="alert" className="notice danger">
          {error}
        </p>
      )}
    </Panel>
  );
}
