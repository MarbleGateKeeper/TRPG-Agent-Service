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
    title: "从 QQ 群开始",
    text: "在群里发送 /create world 或 /build world。机器人会在群里确认入口，并把作者专属链接发到你的私聊。",
  },
  {
    icon: Upload,
    title: "整理参考材料",
    text: "你可以上传设定、地图、笔记或已有资料。创世织机会把它们作为创作参考，而不是让群聊继续承担创作过程。",
  },
  {
    icon: FileText,
    title: "确认重要内容",
    text: "创作过程中需要你确认世界基调、角色势力、地点线索和修改建议。没有确认前，最终成果不会封包。",
  },
  {
    icon: Download,
    title: "下载最终成果",
    text: "封包后请下载并自行保管长期文件。服务只负责当前创作期内的临时保存和交付。",
  },
];

export default function HomePage() {
  return (
    <main className="home-page">
      <nav className="home-nav" aria-label="公开导航">
        <a className="brand-lockup" href="/">
          <span className="loom-sigil" aria-hidden="true" />
          <span>
            <strong>创世织机</strong>
            <small>跑团世界创作工作台</small>
          </span>
        </a>
        <a className="nav-action" href="/workbench">
          进入工作台
          <ArrowRight size={16} />
        </a>
      </nav>

      <section className="home-hero">
        <div className="hero-copy">
          <h1>创世织机</h1>
          <p>
            把 QQ 群里的世界创意、参考材料、内容确认和最终封包整理成一条清晰的创作流程。
            作者在这里完成创作和确认，玩家只接收适合跑团阅读的通知与成果。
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
        <div className="hero-loom" aria-label="创世织机流程预览">
          <div className="loom-thread thread-a" />
          <div className="loom-thread thread-b" />
          <div className="loom-thread thread-c" />
          <div className="loom-node node-gold">创意</div>
          <div className="loom-node node-cyan">材料</div>
          <div className="loom-node node-rose">确认</div>
          <div className="loom-node node-green">成果</div>
          <div className="loom-panel-preview">
            <span>当前创作</span>
            <strong>作者工作台</strong>
            <small>私聊链接进入 - 群聊只做入口和通知</small>
          </div>
        </div>
      </section>

      <section className="public-flow" aria-label="创作流程">
        {flow.map((item) => (
          <article className="flow-item" key={item.title}>
            <item.icon size={22} />
            <h2>{item.title}</h2>
            <p>{item.text}</p>
          </article>
        ))}
      </section>

      <section className="custody-band" aria-label="文件和权限说明">
        <div>
          <Package size={22} />
          <h2>服务只临时保存文件</h2>
          <p>
            上传材料和封包成果用于本次创作、检查和下载交付。长期保存由作者自己负责。
          </p>
        </div>
        <div>
          <Lock size={22} />
          <h2>只有发起者能操作</h2>
          <p>
            创作页面通过私聊链接打开。不要把链接转发给别人；QQ 群里不会暴露作者链接。
          </p>
        </div>
        <div>
          <Archive size={22} />
          <h2>确认完成后才能封包</h2>
          <p>
            重要内容、修改建议和材料检查都处理完后，创世织机才会生成可下载的最终成果。
          </p>
        </div>
      </section>
    </main>
  );
}
