import { useEffect, useState } from "react";
import { Archive, FolderCheck } from "lucide-react";
import { control } from "./FleetPage";

export function FleetOperations() {
  const [destination, setDestination] = useState("");
  const [source, setSource] = useState("");
  const [restoreTarget, setRestoreTarget] = useState("");
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [accounts, setAccounts] = useState<boolean | null>(null);
  useEffect(() => {
    void control<{ accounts_configured: boolean }>("fleet/operations")
      .then((v) => setAccounts(v.accounts_configured))
      .catch((e) => setError(e.message));
  }, []);
  const run = async (action: string, body: unknown) => {
    setBusy(action);
    setError("");
    setMessage("");
    try {
      const result = await control<{
        message: string;
        path?: string;
        directory?: string;
      }>(`fleet/operations/${action}`, body);
      setMessage(`${result.message} ${result.path ?? result.directory ?? ""}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  return (
    <section className="panel">
      <div className="panel-heading">
        <h2>集中运维备份与恢复</h2>
        <Archive size={20} />
      </div>
      <p className="muted">
        备份工位登记、设备密钥和集中维护历史
        {accounts ? "，以及个人账号和审计" : "；尚未读取或未配置个人账号库"}
        。边缘证据、视觉配方、语言模型及网关服务密钥需独立保管。
      </p>
      <p className="notice">
        恢复只创建新目录：全部工位停用、未完成任务保留中断或未知。当前入口继续使用原配置，不自动连接设备或发送维护命令。
      </p>
      <label className="check-label fleet-credentials">
        <input
          type="checkbox"
          checked={ack}
          disabled={!!busy}
          onChange={(e) => setAck(e.target.checked)}
        />
        我会将含密钥和账号摘要的运维备份保存在受保护目录
      </label>
      <div className="fleet-operations-grid">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void run("backup", { destination, acknowledge_credentials: ack });
          }}
        >
          <h3>创建运维备份</h3>
          <label>
            备份文件路径
            <input
              required
              value={destination}
              disabled={!!busy}
              onChange={(e) => setDestination(e.target.value)}
              placeholder="集中入口电脑上的新 .zip 文件"
            />
          </label>
          <p className="muted small">
            各数据库分别在线快照，不代表跨库原子状态。已有目标文件不会覆盖。
          </p>
          <button
            disabled={!!busy || !ack || accounts === null}
            className="primary"
          >
            <Archive size={16} />
            {busy === "backup" ? "正在备份…" : "创建运维备份"}
          </button>
        </form>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void run("restore", {
              source,
              destination: restoreTarget,
              acknowledge_credentials: ack,
            });
          }}
        >
          <h3>恢复到新目录</h3>
          <label>
            运维备份路径
            <input
              required
              value={source}
              disabled={!!busy}
              onChange={(e) => setSource(e.target.value)}
              placeholder="集中入口电脑上的备份文件"
            />
          </label>
          <label>
            新的恢复目录
            <input
              required
              value={restoreTarget}
              disabled={!!busy}
              onChange={(e) => setRestoreTarget(e.target.value)}
              placeholder="不存在的目录"
            />
          </label>
          <p className="muted small">
            部署管理员另行准备网关密钥并核对配置，再逐工位启用；视觉配方重新登记。
          </p>
          <button disabled={!!busy || !ack || accounts === null}>
            <FolderCheck size={16} />
            {busy === "restore" ? "正在核验恢复…" : "核验并恢复到新目录"}
          </button>
        </form>
      </div>
      {error && (
        <p role="alert" className="notice error">
          {error}
        </p>
      )}
      {message && (
        <p role="status" className="notice">
          {message}
        </p>
      )}
    </section>
  );
}
