import { workbenchCopy } from "../copy";

export default function HomePage() {
  return (
    <main className="home-placeholder">
      <section>
        <h1>{workbenchCopy.homeTitle}</h1>
        <p>{workbenchCopy.homeBody}</p>
      </section>
    </main>
  );
}
