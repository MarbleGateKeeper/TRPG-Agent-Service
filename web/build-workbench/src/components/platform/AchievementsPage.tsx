import { useEffect, useState, type FormEvent } from "react";
import { Medal, Plus, Trash2 } from "lucide-react";

import {
  platformAuthor,
  type AchievementDefinition,
  type EvolutionProfile,
  type ScenarioWork,
} from "../../api/platformAuthor";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";

type AchievementsPageProps = { seriesId: string; onLoggedOut: () => void };
type ScopeOption = { scopeType: "series" | "scenario"; scopeId: string; label: string };

export default function AchievementsPage({ seriesId, onLoggedOut }: AchievementsPageProps) {
  const copy = workbenchCopy.platform.achievements;
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const [definitions, setDefinitions] = useState<AchievementDefinition[]>([]);
  const [scenarios, setScenarios] = useState<ScenarioWork[]>([]);
  const [scopes, setScopes] = useState<ScopeOption[]>([]);
  const [scopeKey, setScopeKey] = useState(`series:${seriesId}`);
  const [name, setName] = useState("");
  const [conditionText, setConditionText] = useState("");
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  async function load() {
    try {
      const works = await platformAuthor.works();
      const series = works.series.find((item) => item.id === seriesId);
      const matchingScenarios = works.scenarios.filter((item) => item.seriesId === seriesId);
      const nextScopes: ScopeOption[] = [
        { scopeType: "series", scopeId: seriesId, label: series?.name || copy.seriesFallback },
        ...matchingScenarios.map((scenario) => ({
          scopeType: "scenario" as const,
          scopeId: scenario.id,
          label: scenario.name,
        })),
      ];
      const grouped = await Promise.all(
        nextScopes.map((scope) => platformAuthor.achievements(scope.scopeType, scope.scopeId)),
      );
      setScopes(nextScopes);
      setScenarios(matchingScenarios);
      setDefinitions(grouped.flat());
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
    setScopeKey(`series:${seriesId}`);
    void load();
  }, [seriesId]);

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError(false);
    try {
      await operation();
      await load();
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  async function createAchievement(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const [scopeType, scopeId] = scopeKey.split(":", 2) as ["series" | "scenario", string];
    await run(async () => {
      await platformAuthor.createAchievement({ scopeType, scopeId, name, conditionText, hidden });
      setName("");
      setConditionText("");
      setHidden(false);
    });
  }

  async function deleteDefinition(definition: AchievementDefinition) {
    if (!await confirmAction({
      actionLabel: copy.deleteAction,
      title: workbenchCopy.interactions.confirmTitle(`${copy.deleteAction}: ${definition.name}`),
    })) {
      return;
    }
    await run(async () => {
      try {
        await platformAuthor.deleteAchievement(definition.id);
        showToast({
          tone: "success",
          message: workbenchCopy.interactions.actionSucceeded(copy.deleteAction),
        });
      } catch (cause) {
        showToast({
          tone: "error",
          message: workbenchCopy.interactions.actionFailed(copy.deleteAction),
        });
        throw cause;
      }
    });
  }

  return (
    <section className="platform-detail-card" aria-labelledby="achievements-title">
      <header className="platform-detail-header">
        <Medal aria-hidden="true" size={22} />
        <div><h1 id="achievements-title">{copy.title}</h1><p>{copy.body}</p></div>
      </header>
      {error ? <p className="platform-error" role="alert">{copy.loadFailed}</p> : null}
      <div className="platform-achievement-list">
        {definitions.length ? definitions.map((definition) => (
          <article key={definition.id}>
            <div>
              <strong>{definition.name}</strong>
              <span>{definition.conditionText}</span>
              {definition.hidden ? <small>{copy.hiddenBadge}</small> : null}
            </div>
            <button
              className="platform-icon-button"
              disabled={busy}
              onClick={() => void deleteDefinition(definition)}
              type="button"
            >
              <Trash2 aria-hidden="true" size={16} /><span>{copy.deleteAction}</span>
            </button>
          </article>
        )) : <p>{copy.empty}</p>}
      </div>
      <form className="platform-form" onSubmit={createAchievement}>
        <h2>{copy.createTitle}</h2>
        <label className="platform-field">
          <span>{copy.scope}</span>
          <select value={scopeKey} onChange={(event) => setScopeKey(event.target.value)}>
            {scopes.map((scope) => (
              <option key={`${scope.scopeType}:${scope.scopeId}`} value={`${scope.scopeType}:${scope.scopeId}`}>
                {scope.label}
              </option>
            ))}
          </select>
        </label>
        <label className="platform-field"><span>{copy.name}</span><input value={name} onChange={(event) => setName(event.target.value)} required /></label>
        <label className="platform-field"><span>{copy.condition}</span><input value={conditionText} onChange={(event) => setConditionText(event.target.value)} required /></label>
        <label className="platform-checkbox"><input checked={hidden} onChange={(event) => setHidden(event.target.checked)} type="checkbox" /><span>{copy.hidden}</span></label>
        <button className="platform-primary-button" disabled={busy} type="submit"><Plus aria-hidden="true" size={16} />{copy.createAction}</button>
      </form>
      <div className="platform-scenario-profiles">
        <h2>{copy.scenarioProfiles}</h2>
        {scenarios.map((scenario) => (
          <label className="platform-field" key={scenario.id}>
            <span>{scenario.name}</span>
            <select
              disabled={busy}
              onChange={(event) => void run(() => platformAuthor.setScenarioEvolutionProfile(scenario.id, event.target.value as EvolutionProfile))}
              value={scenario.evolutionProfile}
            >
              <option value="card">{copy.profileCard}</option>
              <option value="overlay">{copy.profileOverlay}</option>
              <option value="full">{copy.profileFull}</option>
            </select>
          </label>
        ))}
      </div>
    </section>
  );
}
