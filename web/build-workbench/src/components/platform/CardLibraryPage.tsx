import { useEffect, useState, type FormEvent } from "react";
import { GitFork, Library } from "lucide-react";

import {
  platformCards,
  type CharacterCard,
  type ScenarioDetail,
  type ScenarioVersion,
  type VisibleScenario,
} from "../../api/platformCards";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";


type CardLibraryPageProps = {
  onLoggedOut: () => void;
};


function parseSheet(value: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(value);
  if (parsed === null || Array.isArray(parsed) || typeof parsed !== "object") {
    throw new Error("invalid_sheet_object");
  }
  return parsed as Record<string, unknown>;
}


function latestVersion(detail: ScenarioDetail | null): ScenarioVersion | null {
  if (!detail || detail.versions.length === 0) {
    return null;
  }
  return detail.versions[detail.versions.length - 1];
}


function reconcileCards(cards: CharacterCard[], card: CharacterCard): CharacterCard[] {
  return [...cards.filter((candidate) => candidate.id !== card.id), card];
}


export default function CardLibraryPage({ onLoggedOut }: CardLibraryPageProps) {
  const copy = workbenchCopy.platform.cards;
  const [cards, setCards] = useState<CharacterCard[]>([]);
  const [scenarios, setScenarios] = useState<VisibleScenario[]>([]);
  const [scenarioDetail, setScenarioDetail] = useState<ScenarioDetail | null>(null);
  const [selectedSourceId, setSelectedSourceId] = useState("");
  const [targetScenarioId, setTargetScenarioId] = useState("");
  const [targetScenarioVersionId, setTargetScenarioVersionId] = useState("");
  const [targetRuleVersionRef, setTargetRuleVersionRef] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [sheetText, setSheetText] = useState("{}");
  const [loading, setLoading] = useState(true);
  const [targetLoading, setTargetLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [initialLoadFailed, setInitialLoadFailed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const selectedSource = cards.find((card) => card.id === selectedSourceId) ?? null;
  const selectedVersion = scenarioDetail?.versions.find((version) => version.id === targetScenarioVersionId) ?? null;
  const busy = loading || targetLoading || submitting;

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "card_fork_target_invalid") {
        return copy.errors.targetInvalid;
      }
      if (cause.message === "not_found" || cause.status === 404) {
        return copy.errors.notFound;
      }
    }
    return copy.errors.actionFailed;
  }

  function prefillSource(card: CharacterCard) {
    setName(card.name);
    setSheetText(JSON.stringify(card.sheet, null, 2));
  }

  async function load() {
    setLoading(true);
    setInitialLoadFailed(false);
    try {
      const [nextCards, nextScenarios] = await Promise.all([
        platformCards.list(),
        platformCards.visibleScenarios(),
      ]);
      setCards(nextCards.cards);
      setScenarios(nextScenarios.scenarios);
      const firstCard = nextCards.cards[0];
      if (firstCard) {
        setSelectedSourceId(firstCard.id);
        prefillSource(firstCard);
      }
      setTargetScenarioId(nextScenarios.scenarios[0]?.id ?? "");
      setError(null);
      setInitialLoadFailed(false);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setInitialLoadFailed(true);
      setError(copy.loadFailed);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  useEffect(() => {
    let cancelled = false;
    setScenarioDetail(null);
    setTargetScenarioVersionId("");
    setTargetRuleVersionRef(null);
    if (!targetScenarioId) {
      setTargetLoading(false);
      return () => {
        cancelled = true;
      };
    }
    setTargetLoading(true);
    platformCards.scenario(targetScenarioId).then(
      (detail) => {
        if (cancelled) {
          return;
        }
        setScenarioDetail(detail);
        const version = latestVersion(detail);
        setTargetScenarioVersionId(version?.id ?? "");
        setTargetRuleVersionRef(version?.ruleStack[0] ?? null);
        setError(null);
      },
      (cause: unknown) => {
        if (cancelled) {
          return;
        }
        if (sessionLost(cause)) {
          onLoggedOut();
          return;
        }
        setError(copy.loadFailed);
      },
    ).finally(() => {
      if (!cancelled) {
        setTargetLoading(false);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [targetScenarioId]);

  function selectSource(sourceId: string) {
    setSelectedSourceId(sourceId);
    const card = cards.find((candidate) => candidate.id === sourceId);
    if (card) {
      prefillSource(card);
    }
  }

  function selectVersion(versionId: string) {
    setTargetScenarioVersionId(versionId);
    const version = scenarioDetail?.versions.find((candidate) => candidate.id === versionId);
    setTargetRuleVersionRef(version?.ruleStack[0] ?? null);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) {
      return;
    }
    setSuccess(false);
    const sourceCardId = selectedSourceId;
    if (!sourceCardId || !targetScenarioVersionId) {
      setError(copy.errors.actionFailed);
      return;
    }
    let sheet: Record<string, unknown>;
    try {
      sheet = parseSheet(sheetText);
    } catch {
      setError(copy.invalidJson);
      return;
    }
    setSubmitting(true);
    setError(null);
    setSuccess(false);
    try {
      let createdCard: CharacterCard;
      try {
        const result = await platformCards.fork(sourceCardId, {
          targetScenarioVersionId,
          targetRuleVersionRef,
          name,
          sheet,
        });
        createdCard = result.card;
      } catch (cause) {
        if (sessionLost(cause)) {
          onLoggedOut();
          return;
        }
        setError(failureCopy(cause));
        return;
      }

      setCards((current) => reconcileCards(current, createdCard));
      setSuccess(true);
      try {
        const nextCards = await platformCards.list();
        setCards(reconcileCards(nextCards.cards, createdCard));
      } catch (cause) {
        if (sessionLost(cause)) {
          onLoggedOut();
          return;
        }
        setError(copy.errors.refreshFailed);
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section className="platform-workspace platform-card-library" aria-labelledby="platform-cards-title">
      <header className="platform-workspace-header">
        <span className="platform-icon" aria-hidden="true"><Library size={24} /></span>
        <div>
          <p>{workbenchCopy.platform.eyebrow}</p>
          <h1 id="platform-cards-title">{copy.title}</h1>
          <span>{copy.body}</span>
        </div>
        <GitFork aria-hidden="true" size={22} />
      </header>
      {error ? <p className="platform-error" role="alert">{error}</p> : null}
      {success ? <p className="platform-success" role="status">{copy.success}</p> : null}
      <div className="platform-table-grid">
        <section className="platform-table-card" aria-labelledby="platform-card-list-title">
          <h2 id="platform-card-list-title">{copy.listTitle}</h2>
          {loading ? <p role="status">{copy.loading}</p> : initialLoadFailed ? <button className="platform-secondary-button" disabled={busy} onClick={() => { setLoading(true); void load(); }} type="button">{copy.retryLoad}</button> : cards.length ? (
            <ul className="platform-table-list">
              {cards.map((card) => (
                <li key={card.id}>
                  <span className="platform-card-library-card-meta">
                    <strong>{card.name}</strong>
                    <small>{copy.cardId(card.id)}</small>
                    <small>{copy.forkedFrom(card.forkedFrom)}</small>
                  </span>
                  {card.retired ? <em className="platform-status-badge">{copy.retired}</em> : null}
                </li>
              ))}
            </ul>
          ) : <p>{copy.noCards}</p>}
        </section>
        <form className="platform-table-card" onSubmit={submit}>
          <h2>{copy.forkTitle}</h2>
          {targetLoading ? <p role="status">{copy.targetLoading}</p> : null}
          <label className="platform-field">
            <span>{copy.sourceCard}</span>
            <select className="platform-card-library-select" disabled={busy || cards.length === 0} onChange={(event) => selectSource(event.target.value)} value={selectedSourceId}>
              <option value="">{copy.chooseSource}</option>
              {cards.map((card) => <option key={card.id} value={card.id}>{card.name}</option>)}
            </select>
          </label>
          <label className="platform-field">
            <span>{copy.targetScenario}</span>
            <select className="platform-card-library-select" disabled={busy || scenarios.length === 0} onChange={(event) => setTargetScenarioId(event.target.value)} value={targetScenarioId}>
              <option value="">{copy.chooseScenario}</option>
              {scenarios.map((scenario) => <option key={scenario.id} value={scenario.id}>{scenario.name}</option>)}
            </select>
          </label>
          <label className="platform-field">
            <span>{copy.targetScenarioVersion}</span>
            <select className="platform-card-library-select" disabled={busy || !scenarioDetail} onChange={(event) => selectVersion(event.target.value)} value={targetScenarioVersionId}>
              <option value="">{copy.chooseScenarioVersion}</option>
              {scenarioDetail?.versions.map((version) => <option key={version.id} value={version.id}>{copy.versionLabel(version.version)}</option>)}
            </select>
          </label>
          <label className="platform-field">
            <span>{copy.targetRule}</span>
            <select className="platform-card-library-select" disabled={busy || !selectedVersion} onChange={(event) => setTargetRuleVersionRef(event.target.value || null)} value={targetRuleVersionRef ?? ""}>
              {selectedVersion?.ruleStack.length ? selectedVersion.ruleStack.map((ruleId) => {
                const packageVersion = selectedVersion.ruleStackPackages.find((entry) => entry.id === ruleId);
                return <option key={ruleId} value={ruleId}>{packageVersion ? copy.packageVersionLabel(packageVersion.name, packageVersion.version, packageVersion.majorUpgrade) : copy.ruleVersionUnavailable}</option>;
              }) : <option value="">{copy.noRule}</option>}
            </select>
          </label>
          <label className="platform-field">
            <span>{copy.name}</span>
            <input disabled={busy} onChange={(event) => setName(event.target.value)} value={name} />
          </label>
          <label className="platform-field">
            <span>{copy.sheet}</span>
            <textarea disabled={busy} onChange={(event) => setSheetText(event.target.value)} rows={10} value={sheetText} />
          </label>
          <button className="platform-primary-button" disabled={busy || !selectedSource || !selectedVersion} type="submit">
            {submitting ? copy.busy : copy.submit}
          </button>
        </form>
      </div>
    </section>
  );
}
