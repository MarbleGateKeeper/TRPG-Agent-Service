import {
  Archive,
  ArrowRight,
  Download,
  FileText,
  Lock,
  Package,
  Send,
  Upload,
} from "lucide-react";

const flow = [
  {
    icon: Send,
    title: "QQ 发起",
    text: "在群里发送 /create world 或 /build world。相同 group+owner 的活跃阶段会被复用，新的创意文本进入 pendingLaunchIntent。",
  },
  {
    icon: Upload,
    title: "材料入机",
    text: "上传设定、地图和笔记。ArtifactRegistry 负责短期缓存、导入、校验与 prepare/run 恢复契约。",
  },
  {
    icon: FileText,
    title: "审阅织层",
    text: "在 web workbench 里处理世界层、内容块、ReviewBlock 和 PatchProposal；阻断项关闭前不能封存。",
  },
  {
    icon: Download,
    title: "封存下载",
    text: "作者保管长期文件。服务只提供短期下载、运行契约和校验后的缓存，不提供独立 summary Markdown 导出界面。",
  },
];

export default function HomePage() {
  return (
    <main className="home-page">
      <nav className="home-nav" aria-label="Public navigation">
        <a className="brand-lockup" href="/">
          <span className="loom-sigil" aria-hidden="true" />
          <span>
            <strong>创世织机</strong>
            <small>TRPG Service</small>
          </span>
        </a>
        <a className="nav-action" href="/workbench">
          Open workbench
          <ArrowRight size={16} />
        </a>
      </nav>

      <section className="home-hero">
        <div className="hero-copy">
          <h1>创世织机</h1>
          <p>
            把 QQ 群里的世界创意、上传材料、审阅阻断和运行契约织成一个可封存、可下载、可进入跑团准备流程的世界。
          </p>
          <div className="hero-actions">
            <a className="primary-action" href="/workbench">
              进入工作台
              <ArrowRight size={17} />
            </a>
            <code>/create world 诸神失声后的北境长团</code>
            <code>/build world 继续修补金梭教团</code>
          </div>
        </div>
        <div className="hero-loom" aria-label="World loom workflow preview">
          <div className="loom-thread thread-a" />
          <div className="loom-thread thread-b" />
          <div className="loom-thread thread-c" />
          <div className="loom-node node-gold">Intent</div>
          <div className="loom-node node-cyan">Materials</div>
          <div className="loom-node node-rose">Review</div>
          <div className="loom-node node-green">Artifacts</div>
          <div className="loom-panel-preview">
            <span>stageSessionId</span>
            <strong>stage_bw_7b61</strong>
            <small>single owner token · no OAuth · no multiplayer</small>
          </div>
        </div>
      </section>

      <section className="public-flow" aria-label="Build world flow">
        {flow.map((item) => (
          <article className="flow-item" key={item.title}>
            <item.icon size={22} />
            <h2>{item.title}</h2>
            <p>{item.text}</p>
          </article>
        ))}
      </section>

      <section className="custody-band" aria-label="Custody model">
        <div>
          <Package size={22} />
          <h2>Service 是短期织机，不是长期仓库</h2>
          <p>
            上传物用于导入、校验、运行恢复和下载交付。长期文件由作者自行保管；过期阶段归档或替换，已封存阶段默认新开。
          </p>
        </div>
        <div>
          <Lock size={22} />
          <h2>单 owner token</h2>
          <p>
            build-world 没有协作者、观察者、多人编辑、OAuth 或账号系统。QQ/NapCat 只负责入口和通知，真正的创作在 web workbench 完成。
          </p>
        </div>
        <div>
          <Archive size={22} />
          <h2>Review gates block seal</h2>
          <p>
            ReviewBlock 和 PatchProposal 是封存闸门。阻断项未处理时，系统只能生成预览包与运行契约，不能把世界标记为可封存。
          </p>
        </div>
      </section>
    </main>
  );
}
