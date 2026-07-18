import { useEffect, useState, type FormEvent } from "react";
import { GitBranch, GitCommitHorizontal, Plus, Trash2 } from "lucide-react";

import {
  platformAuthor,
  type CanonNode,
  type CanonTree,
  type EvolutionProfile,
  type SeriesWork,
} from "../../api/platformAuthor";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";

type CanonTreePageProps = {
  seriesId: string;
  onLoggedOut: () => void;
};

type TreeRow = { node: CanonNode; depth: number };

function flattenTree(nodes: CanonNode[]): TreeRow[] {
  const children = new Map<string | null, CanonNode[]>();
  for (const node of nodes) {
    const siblings = children.get(node.parentId) ?? [];
    siblings.push(node);
    children.set(node.parentId, siblings);
  }
  const rows: TreeRow[] = [];
  const visit = (parentId: string | null, depth: number) => {
    for (const node of children.get(parentId) ?? []) {
      rows.push({ node, depth });
      visit(node.id, depth + 1);
    }
  };
  visit(null, 0);
  return rows;
}

export default function CanonTreePage({ seriesId, onLoggedOut }: CanonTreePageProps) {
  const copy = workbenchCopy.platform.canon;
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const [tree, setTree] = useState<CanonTree | null>(null);
  const [series, setSeries] = useState<SeriesWork | null>(null);
  const [parentId, setParentId] = useState("");
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [conflict, setConflict] = useState(false);

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  async function load() {
    try {
      const [nextTree, nextWorks] = await Promise.all([
        platformAuthor.canonTree(seriesId),
        platformAuthor.works(),
      ]);
      setTree(nextTree);
      setSeries(nextWorks.series.find((item) => item.id === seriesId) ?? null);
      setError(false);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(true);
    }
  }

  useEffect(() => {
    void load();
  }, [seriesId]);

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError(false);
    setConflict(false);
    try {
      await operation();
      await load();
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      if (cause instanceof PlatformAuthError && cause.status === 409) {
        setConflict(true);
      } else {
        setError(true);
      }
    } finally {
      setBusy(false);
    }
  }

  async function createNode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await run(async () => {
      await platformAuthor.createCanonNode(seriesId, {
        parentId: parentId || null,
        title,
        summary: summary.trim() || null,
      });
      setTitle("");
      setSummary("");
    });
  }

  async function deleteNode(node: CanonNode) {
    if (!await confirmAction({
      actionLabel: copy.deleteNode,
      title: workbenchCopy.interactions.confirmTitle(`${copy.deleteNode}: ${node.title}`),
    })) {
      return;
    }
    await run(async () => {
      try {
        await platformAuthor.deleteCanonNode(node.id);
        showToast({
          tone: "success",
          message: workbenchCopy.interactions.actionSucceeded(copy.deleteNode),
        });
      } catch (cause) {
        showToast({
          tone: "error",
          message: workbenchCopy.interactions.actionFailed(copy.deleteNode),
        });
        throw cause;
      }
    });
  }

  const rows = flattenTree(tree?.nodes ?? []);
  return (
    <section className="platform-detail-card" aria-labelledby="canon-tree-title">
      <header className="platform-detail-header">
        <GitBranch aria-hidden="true" size={22} />
        <div><h1 id="canon-tree-title">{copy.title}</h1><p>{series?.name || copy.seriesFallback}</p></div>
      </header>
      {error ? <p className="platform-error" role="alert">{copy.loadFailed}</p> : null}
      {conflict ? <p className="platform-error" role="alert">{copy.conflict}</p> : null}
      <label className="platform-field">
        <span>{copy.evolutionProfile}</span>
        <select
          disabled={busy || !series}
          onChange={(event) => void run(() => platformAuthor.setSeriesEvolutionProfile(seriesId, event.target.value as EvolutionProfile))}
          value={series?.defaultEvolutionProfile ?? "full"}
        >
          <option value="card">{copy.profileCard}</option>
          <option value="overlay">{copy.profileOverlay}</option>
          <option value="full">{copy.profileFull}</option>
        </select>
      </label>
      <div className="platform-canon-tree">
        {rows.length ? rows.map(({ node, depth }) => (
          <article key={node.id} style={{ paddingInlineStart: `${depth * 1.5}rem` }}>
            <div>
              <strong>{node.title}</strong>
              <span>{node.summary || copy.noSummary}</span>
            </div>
            <div className="platform-actions">
              <label className="platform-checkbox">
                <input
                  checked={node.openable}
                  disabled={busy}
                  onChange={(event) => void run(() => platformAuthor.setCanonOpenable(node.id, event.target.checked))}
                  type="checkbox"
                />
                <span>{copy.openable}</span>
              </label>
              <button
                className="platform-secondary-button"
                disabled={busy || tree?.mainlineNodeId === node.id}
                onClick={() => void run(() => platformAuthor.setMainline(seriesId, node.id))}
                type="button"
              >
                <GitCommitHorizontal aria-hidden="true" size={16} />
                {tree?.mainlineNodeId === node.id ? copy.currentMainline : copy.advanceMainline}
              </button>
              <button
                className="platform-icon-button"
                disabled={busy}
                onClick={() => void deleteNode(node)}
                type="button"
              >
                <Trash2 aria-hidden="true" size={16} />
                <span>{copy.deleteNode}</span>
              </button>
            </div>
          </article>
        )) : <p>{copy.empty}</p>}
      </div>
      <form className="platform-form" onSubmit={createNode}>
        <h2>{copy.createNode}</h2>
        <label className="platform-field">
          <span>{copy.parentNode}</span>
          <select value={parentId} onChange={(event) => setParentId(event.target.value)}>
            <option value="">{copy.rootNode}</option>
            {tree?.nodes.map((node) => <option key={node.id} value={node.id}>{node.title}</option>)}
          </select>
        </label>
        <label className="platform-field"><span>{copy.nodeTitle}</span><input value={title} onChange={(event) => setTitle(event.target.value)} required /></label>
        <label className="platform-field"><span>{copy.nodeSummary}</span><input value={summary} onChange={(event) => setSummary(event.target.value)} /></label>
        <button className="platform-primary-button" disabled={busy} type="submit">
          <Plus aria-hidden="true" size={16} />{copy.createAction}
        </button>
      </form>
    </section>
  );
}
