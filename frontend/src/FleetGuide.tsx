import { ArrowRight, CheckCircle2, Network } from "lucide-react";
import type { Station } from "./FleetPage";

export function FleetGuide({
  stations,
  stale,
  accountLogin,
  open,
}: {
  stations: Station[];
  stale: boolean;
  accountLogin: boolean;
  open: (tab: string) => void;
}) {
  const online = stations.filter((s) => s.enabled && s.status === "online");
  return (
    <section className="panel fleet-guide">
      <div className="panel-heading">
        <h2>多工位使用引导</h2>
        <Network size={20} />
      </div>
      <p className="muted">
        集中入口负责查看与协调。采集、模型推理和证据保存在各工位电脑，离开页面不会停止采集。
      </p>
      <div className="fleet-guide-steps">
        <article>
          <span className="eyebrow">01 · 连接工位</span>
          <h3>{stale ? "连接状态待刷新" : `${online.length} 个工位已连接`}</h3>
          <p>登记工位后核对地址、身份与连接。设备和模型读数来自对应工位。</p>
          <button onClick={() => open("stations")}>
            查看工位 <ArrowRight size={16} />
          </button>
        </article>
        <article>
          <span className="eyebrow">02 · 准备与监测</span>
          <h3>在工位内完成采集准备</h3>
          <p>
            选择数据源、取景检查、建立基线，再开始监测。合成演示可跳过模型部署。
          </p>
          {online[0] && !stale ? (
            <a className="button" href={`/stations/${online[0].id}/#monitor`}>
              进入首个工位 <ArrowRight size={16} />
            </a>
          ) : (
            <span className="muted">连接工位后可进入</span>
          )}
        </article>
        <article>
          <span className="eyebrow">03 · 处理与留证</span>
          <h3>核对异常，记录处理结果</h3>
          <p>
            模型解释是原因假设；人工记录和模拟控制反馈独立留存。反馈未知时先核对，避免重复发送。
          </p>
          <button onClick={() => open("stations")}>
            返回总览 <ArrowRight size={16} />
          </button>
        </article>
      </div>
      <p className="notice small">
        <CheckCircle2 size={16} />{" "}
        {accountLogin
          ? "已启用个人账号，操作按角色授权并保留审计。"
          : "当前使用共享密钥。正式运行建议由部署管理员启用个人账号。"}{" "}
        本入口不接管远端进程，模拟停线不代表真实设备控制。
      </p>
      <details>
        <summary>单机、边缘和集中入口如何选择</summary>
        <dl className="fact-list">
          <div>
            <dt>单机工作台</dt>
            <dd>一台电脑采集、推理与留证，本机浏览器直接访问。</dd>
          </div>
          <div>
            <dt>边缘工位</dt>
            <dd>独立电脑运行工作台，显式认证后供集中入口连接。</dd>
          </div>
          <div>
            <dt>集中入口</dt>
            <dd>浏览多个工位、进入原工位处理事件，并协调模型维护。</dd>
          </div>
        </dl>
        <p className="muted small">
          部署管理员可按项目操作手册准备本机双工位演示或多台设备；启动前检查独立端口、数据目录、账号和工位身份。
        </p>
      </details>
    </section>
  );
}
