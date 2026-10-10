import { useEffect, useState } from "react";
import { control } from "./FleetPage";

type User = {
  username: string;
  role: string;
  enabled: boolean;
  revision?: number;
};
type Audit = {
  id: number;
  created: number;
  actor: string;
  role: string;
  method: string;
  path: string;
  result: string;
  status: number | null;
};
const roles: Record<string, string> = {
  viewer: "查看",
  operator: "操作",
  admin: "管理",
};
function operation(path: string) {
  const route = path.split("/api/")[1] ?? path;
  const names: Record<string, string> = {
    "access/login": "登录工作空间",
    "access/logout": "退出登录",
    "access/users": "维护账号",
    capture: "控制采集",
    "line-control/stop": "人工停线",
    "line-control/reset": "人工复位",
    "line-control/policy": "修改停线规则",
    "fleet/preflight": "工位连接预检",
    "fleet/stations": "登记工位",
    scenario: "切换模拟场景",
    baseline: "维护基线",
  };
  return (
    names[route] ??
    (route.startsWith("fleet/stations/")
      ? "编辑工位"
      : route.startsWith("model/")
        ? "模型维护"
        : route.includes("/review")
          ? "提交复核"
          : route.includes("/assessment")
            ? "人工记录"
            : "工作空间操作")
  );
}
export function RemoteAdminPanel() {
  const [users, setUsers] = useState<User[]>([]);
  const [items, setItems] = useState<Audit[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [draft, setDraft] = useState<User | null>(null);
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const refresh = async () => {
    const [accounts, audit] = await Promise.all([
      control<{ users: User[] }>("access/users"),
      control<{ items: Audit[]; next_cursor: number | null }>(
        "access/audit?limit=10",
      ),
    ]);
    setUsers(accounts.users);
    setItems(audit.items);
    setCursor(audit.next_cursor);
  };
  useEffect(() => {
    void refresh().catch((e) => setError(e.message));
  }, []);
  return (
    <section className="panel fleet-editor remote-admin">
      <div className="panel-heading">
        <h2>账号与操作记录</h2>
        <button
          disabled={busy}
          onClick={() => void refresh().catch((e) => setError(e.message))}
        >
          刷新记录
        </button>
      </div>
      <div className="fleet-card-body">
        <p className="muted">
          查看账号仅浏览；操作账号可采集、复核与人工控制；管理账号维护部署、工位和账号。账号变更会撤销已有会话。
        </p>
        {error && (
          <p className="notice error" role="alert">
            {error}
          </p>
        )}
        <div className="remote-user-list">
          {users.map((user) => (
            <div key={user.username}>
              <span>
                <strong>{user.username}</strong> · {roles[user.role]} ·{" "}
                {user.enabled ? "已启用" : "已停用"}
              </span>
              <button
                disabled={busy}
                onClick={() => {
                  setDraft(user);
                  setPassword("");
                  setError("");
                }}
              >
                编辑账号 {user.username}
              </button>
            </div>
          ))}
        </div>
        <button
          disabled={busy}
          onClick={() => {
            setDraft({ username: "", role: "viewer", enabled: true });
            setPassword("");
            setError("");
          }}
        >
          新增账号
        </button>
        {draft && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setBusy(true);
              setError("");
              void control("access/users", {
                ...draft,
                password: password || null,
              })
                .then(async () => {
                  setDraft(null);
                  setPassword("");
                  await refresh();
                })
                .catch((e) => setError(e.message))
                .finally(() => setBusy(false));
            }}
          >
            <div className="fleet-form-grid">
              <label>
                账号名称
                <input
                  value={draft.username}
                  disabled={busy || !!draft.revision}
                  pattern="[a-z][a-z0-9_.-]{0,47}"
                  required
                  onChange={(e) =>
                    setDraft({ ...draft, username: e.target.value })
                  }
                />
              </label>
              <label>
                账号权限
                <select
                  value={draft.role}
                  disabled={busy}
                  onChange={(e) => setDraft({ ...draft, role: e.target.value })}
                >
                  {Object.entries(roles).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {draft.revision ? "新密码（留空保留）" : "登录密码"}
                <input
                  type="password"
                  autoComplete="new-password"
                  required={!draft.revision}
                  minLength={12}
                  maxLength={256}
                  value={password}
                  disabled={busy}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={!!draft.enabled}
                  disabled={busy}
                  onChange={(e) =>
                    setDraft({ ...draft, enabled: e.target.checked })
                  }
                />
                启用账号
              </label>
            </div>
            <div className="fleet-actions">
              <button className="primary" disabled={busy}>
                保存账号
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setDraft(null);
                  setPassword("");
                }}
              >
                取消
              </button>
            </div>
          </form>
        )}
        <h3>最近修改操作</h3>
        <p className="muted small">
          记录为接口响应；后台任务和设备执行结果需在对应工位核对。未收到确定响应保留为待核对。
        </p>
        <div className="remote-audit-list">
          {items.map((item) => (
            <article key={item.id}>
              <div>
                <strong>
                  {item.actor === "unauthenticated" ? "未登录访问" : item.actor}
                </strong>
                <time>{new Date(item.created * 1000).toLocaleString()}</time>
              </div>
              <strong>
                {operation(item.path)}
                {item.path.startsWith("/stations/")
                  ? ` · 工位 ${item.path.split("/")[2]}`
                  : ""}
              </strong>
              <details>
                <summary>请求详情</summary>
                <code>
                  {item.method} {item.path}
                </code>
                {item.status && <span> · HTTP {item.status}</span>}
              </details>
              <span>
                {{
                  http_accepted: "接口已接受",
                  http_rejected: "接口已拒绝",
                  denied: "权限拒绝",
                  denied_identity: "身份拒绝",
                  intent: "等待响应",
                  unknown: "结果待核对",
                  unknown_after_restart: "重启前结果待核对",
                }[item.result] ?? item.result}
              </span>
            </article>
          ))}
        </div>
        {!items.length && <p className="muted">暂无修改操作记录。</p>}
        {cursor && (
          <button
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void control<{ items: Audit[]; next_cursor: number | null }>(
                `access/audit?before=${cursor}&limit=10`,
              )
                .then((result) => {
                  setItems((old) => [...old, ...result.items]);
                  setCursor(result.next_cursor);
                })
                .catch((e) => setError(e.message))
                .finally(() => setBusy(false));
            }}
          >
            加载更早记录
          </button>
        )}
      </div>
    </section>
  );
}
