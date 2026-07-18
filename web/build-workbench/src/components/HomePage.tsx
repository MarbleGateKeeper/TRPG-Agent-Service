import { Archive, Download, FileText, Lock, MessageSquareText, PackageCheck, Send, Upload } from "lucide-react";
import { Link } from "react-router-dom";
import { workbenchCopy } from "../copy";

const botIcons = [Send, Lock, Download];
const flowIcons = [MessageSquareText, FileText, PackageCheck];

export default function HomePage() {
  const home = workbenchCopy.home;

  return (
    <main className="home-page">
      <section className="home-hero" aria-labelledby="home-title">
        <nav className="home-nav" aria-label={home.publicNavigation}>
          <Link className="home-brand" to="/">
            <FileText aria-hidden="true" size={18} />
            <span>{home.title}</span>
          </Link>
          <span className="home-entry-lock">
            <Lock aria-hidden="true" size={16} />
            {home.entryTitle}
          </span>
        </nav>
        <div className="home-hero-copy">
          <h1 id="home-title">{home.title}</h1>
          <p>{home.hero}</p>
          <div className="home-command-strip" aria-label={home.commandExamplesLabel}>
            {home.commandExamples.map((command) => (
              <code key={command}>{command}</code>
            ))}
          </div>
        </div>
      </section>

      <section className="home-section" aria-labelledby="home-bot-entry">
        <h2 id="home-bot-entry">{home.entryTitle}</h2>
        <div className="home-card-grid">
          {home.botSteps.map((step, index) => {
            const Icon = botIcons[index] ?? FileText;
            return (
              <article className="home-index-card" key={step.title}>
                <span className="home-step-number">{String(index + 1).padStart(2, "0")}</span>
                <Icon aria-hidden="true" size={20} />
                <h3>{step.title}</h3>
                <p>{step.text}</p>
              </article>
            );
          })}
        </div>
      </section>

      <section className="home-section" aria-labelledby="home-flow">
        <h2 id="home-flow">{home.flowTitle}</h2>
        <div className="home-flow-list">
          {home.flowSteps.map((step, index) => {
            const Icon = flowIcons[index] ?? FileText;
            return (
              <article className="home-flow-item" key={step.title}>
                <Icon aria-hidden="true" size={20} />
                <div>
                  <h3>{step.title}</h3>
                  <p>{step.text}</p>
                </div>
              </article>
            );
          })}
        </div>
      </section>

      <section className="home-section" aria-labelledby="home-player-guide">
        <h2 id="home-player-guide">{home.playerGuideTitle}</h2>
        <div className="home-flow-list">
          {home.playerGuideSteps.map((step, index) => {
            const Icon = flowIcons[index % flowIcons.length] ?? FileText;
            return (
              <article className="home-flow-item" key={step.title}>
                <Icon aria-hidden="true" size={20} />
                <div>
                  <h3>{step.title}</h3>
                  <p>{step.text}</p>
                </div>
              </article>
            );
          })}
        </div>
      </section>

      <section className="home-custody" aria-labelledby="home-custody">
        <Archive aria-hidden="true" size={22} />
        <div>
          <h2 id="home-custody">{home.custodyTitle}</h2>
          <p>{home.custody}</p>
        </div>
        <Upload aria-hidden="true" size={18} />
      </section>
    </main>
  );
}
