import { ArrowRight, Network } from "lucide-react";
import type { Station } from "./FleetPage";

export function FleetGuide({
  stations,
  stale,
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

      <div className="fleet-guide-steps">
        <article>
          <h3>{stale ? "连接状态待刷新" : `${online.length} 个工位已连接`}</h3>

          <button onClick={() => open("stations")}>
            查看工位 <ArrowRight size={16} />
          </button>
        </article>
        <article>
          <h3>在工位内完成采集准备</h3>

          {online[0] && !stale ? (
            <a className="button" href={`/stations/${online[0].id}/#monitor`}>
              进入首个工位 <ArrowRight size={16} />
            </a>
          ) : (
            <span className="muted">连接工位后可进入</span>
          )}
        </article>
        <article>
          <h3>核对异常，记录处理结果</h3>

          <button onClick={() => open("inbox")}>
            查看集中待办 <ArrowRight size={16} />
          </button>
        </article>
      </div>
    </section>
  );
}
