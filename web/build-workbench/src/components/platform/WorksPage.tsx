import { useEffect, useRef, useState, type FormEvent } from "react";
import { Archive, ArrowDown, Check, ClipboardCheck, Download, FileUp, Library, Plus, Rocket, Trash2 } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";

import {
  platformAuthor,
  type AuthorWorks,
  type EntityVersion,
  type EvolutionProposal,
  type ProductType,
  type PublishGrant,
  type PublishLevel,
  type SubjectKind,
  type WorkbenchTarget,
} from "../../api/platformAuthor";
import { PlatformAuthError } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import FormField from "../foundation/FormField.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";
import {
  buildWorkCreationRequest,
  creationSupportsOverlay,
  type WorkCreationKind,
} from "./workCreationModel.ts";
import { releaseConfirmationPath } from "./releaseConfirmationModel.ts";

type WorksPageProps = {
  onLoggedOut: () => void;
};

type GrantManagerProps = {
  subjectKind: SubjectKind;
  subjectId: string;
  grants: PublishGrant[];
  busy: boolean;
  onGrant: (kind: SubjectKind, id: string, type: "account" | "group", value: string) => Promise<boolean>;
  onRevoke: (kind: SubjectKind, id: string, grant: PublishGrant) => Promise<void>;
};

function GrantManager({
  subjectKind,
  subjectId,
  grants,
  busy,
  onGrant,
  onRevoke,
}: GrantManagerProps) {
  const copy = workbenchCopy.platform.works;
  const [type, setType] = useState<"account" | "group">("account");
  const [value, setValue] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalized = value.trim();
    if (!normalized) {
      return;
    }
    if (await onGrant(subjectKind, subjectId, type, normalized)) {
      setValue("");
    }
  }

  return (
    <div className="platform-grants">
      <h4>{copy.grantsTitle}</h4>
      {grants.length ? (
        <ul>
          {grants.map((grant) => (
            <li key={grant.id}>
              <span>{copy.grantLabel(grant.granteeType, grant.granteeId)}</span>
              <button
                className="platform-icon-button"
                disabled={busy}
                onClick={() => void onRevoke(subjectKind, subjectId, grant)}
                title={copy.revokeAction}
                type="button"
              >
                <Trash2 aria-hidden="true" size={16} />
                <span>{copy.revokeAction}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : <p>{copy.noGrants}</p>}
      <form className="platform-inline-form" onSubmit={submit}>
        <label className="platform-field">
          <span>{copy.grantType}</span>
          <select value={type} onChange={(event) => setType(event.target.value as "account" | "group")}>
            <option value="account">{copy.accountGrant}</option>
            <option value="group">{copy.groupGrant}</option>
          </select>
        </label>
        <label className="platform-field platform-field-grow">
          <span>{copy.grantId}</span>
          <input value={value} onChange={(event) => setValue(event.target.value)} required />
        </label>
        <button className="platform-secondary-button" disabled={busy} type="submit">
          <Plus aria-hidden="true" size={16} />
          {copy.grantAction}
        </button>
      </form>
    </div>
  );
}

function VersionList({
  versions,
  productType,
  entityId,
}: {
  versions: EntityVersion[];
  productType: ProductType;
  entityId: string;
}) {
  const copy = workbenchCopy.platform.works;
  if (!versions.length) {
    return <p>{copy.noVersions}</p>;
  }
  return (
    <div className="platform-versions">
      <h4>{copy.versionsTitle}</h4>
      <ul>
        {versions.map((version) => (
          <li key={version.id}>
            <div>
              <strong>{copy.versionLabel(version.version)}</strong>
              <span>{version.migrationNotes || copy.noMigrationNotes}</span>
              {productType === "scenario" ? (
                <>
                  <span>{workbenchCopy.platform.contentModeLabel(version.contentMode)}</span>
                  <span>{copy.versionPlayerRange(version.minPlayers ?? null, version.maxPlayers ?? null)}</span>
                </>
              ) : null}
              {version.versionSpectrum ? <div className="platform-version-spectrum" aria-label={copy.versionSpectrumAriaLabel}>
                <strong>{copy.scenarioVersionLabel(version.versionSpectrum.scenarioVersion.version)}</strong>
                {[...version.versionSpectrum.ruleStack, ...version.versionSpectrum.backgroundStack].map((entry) => <span key={entry.id}>{copy.packageVersionLabel(entry.name, entry.version, entry.majorUpgrade)}</span>)}
              </div> : null}
            </div>
            <div className="platform-version-actions">
              {!version.parametersLocked ? (
                <Link
                  className="platform-secondary-button"
                  to={releaseConfirmationPath(productType, entityId, version.id)}
                >
                  <ClipboardCheck aria-hidden="true" size={16} />
                  {copy.completeReleaseInformation}
                </Link>
              ) : null}
              <a
                className="platform-secondary-button"
                href={`/platform/api/author/artifacts/by-version/${encodeURIComponent(version.id)}/download`}
              >
                <Download aria-hidden="true" size={16} />
                {copy.downloadVersion}
              </a>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function WorksPage({ onLoggedOut }: WorksPageProps) {
  const copy = workbenchCopy.platform.works;
  const navigate = useNavigate();
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const [data, setData] = useState<AuthorWorks | null>(null);
  const [proposals, setProposals] = useState<EvolutionProposal[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importInputKey, setImportInputKey] = useState(0);
  const [imported, setImported] = useState(false);
  const [creationKind, setCreationKind] = useState<WorkCreationKind>("series");
  const [creationName, setCreationName] = useState("");
  const [creationSummary, setCreationSummary] = useState("");
  const [creationSeriesId, setCreationSeriesId] = useState("");
  const [creationOverlay, setCreationOverlay] = useState(false);
  const [creationValidation, setCreationValidation] = useState<
    "name_required" | "series_required" | null
  >(null);
  const loadGeneration = useRef(0);

  function sessionLost(cause: unknown): boolean {
    return cause instanceof PlatformAuthError && cause.status === 401;
  }

  function failureCopy(cause: unknown): string {
    if (cause instanceof PlatformAuthError) {
      if (cause.message === "upload_too_large") {
        return copy.importTooLarge;
      }
      if (
        cause.message === "unsupported_artifact_type"
        || cause.message === "unsupported_domain_type"
        || cause.message === "invalid_content_entry_mapping"
      ) {
        return copy.importInvalid;
      }
      if (cause.message === "proposal_already_decided") {
        return copy.proposalAlreadyDecided;
      }
      if (cause.message === "invalid_overlay") {
        return copy.invalidOverlay;
      }
      if (cause.message === "not_found") {
        return copy.seriesUnavailable;
      }
    }
    return copy.actionFailed;
  }

  async function load() {
    const generation = loadGeneration.current + 1;
    loadGeneration.current = generation;
    try {
      const [nextWorks, nextProposals] = await Promise.all([
        platformAuthor.works(),
        platformAuthor.evolutionProposals(),
      ]);
      if (generation !== loadGeneration.current) {
        return;
      }
      setData(nextWorks);
      setProposals(nextProposals);
      setError(null);
    } catch (cause) {
      if (generation !== loadGeneration.current) {
        return;
      }
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(copy.loadFailed);
    }
  }

  useEffect(() => {
    void load();
    return () => {
      loadGeneration.current += 1;
    };
  }, []);

  async function run(operation: () => Promise<void>): Promise<boolean> {
    if (busy) {
      return false;
    }
    setBusy(true);
    setError(null);
    setImported(false);
    try {
      await operation();
      await load();
      return true;
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return false;
      }
      setError(failureCopy(cause));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function setPublishLevel(kind: SubjectKind, id: string, level: PublishLevel) {
    await run(() => platformAuthor.setPublishLevel(kind, id, level));
  }

  async function grantSubject(
    kind: SubjectKind,
    id: string,
    type: "account" | "group",
    value: string,
  ): Promise<boolean> {
    return run(() => platformAuthor.grantSubject(kind, id, type, value));
  }

  async function runDestructive(actionLabel: string, operation: () => Promise<void>) {
    if (!await confirmAction({ actionLabel })) {
      return;
    }
    const succeeded = await run(operation);
    showToast({
      tone: succeeded ? "success" : "error",
      message: succeeded
        ? workbenchCopy.interactions.actionSucceeded(actionLabel)
        : workbenchCopy.interactions.actionFailed(actionLabel),
    });
  }

  async function revokeSubject(kind: SubjectKind, id: string, grant: PublishGrant) {
    const actionLabel = `${copy.revokeAction} ${copy.grantLabel(grant.granteeType, grant.granteeId)}`;
    await runDestructive(actionLabel, () => platformAuthor.revokeSubject(kind, id, grant));
  }

  async function archiveProposal(proposal: EvolutionProposal) {
    await runDestructive(copy.archiveProposal, () => platformAuthor.archiveEvolutionProposal(proposal.id));
  }

  async function openWorkbenchSession(target?: WorkbenchTarget) {
    setBusy(true);
    try {
      const opened = await platformAuthor.openWorkbenchSession(target);
      navigate(opened.workbenchUrl);
    } catch (cause) {
      if (sessionLost(cause)) {
        onLoggedOut();
        return;
      }
      setError(copy.actionFailed);
      setBusy(false);
    }
  }

  async function importPackage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!importFile) {
      return;
    }
    await run(async () => {
      await platformAuthor.importPackage(importFile);
      setImportFile(null);
      setImportInputKey((current) => current + 1);
      setImported(true);
    });
  }

  async function createWork(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const request = buildWorkCreationRequest({
      kind: creationKind,
      name: creationName,
      summary: creationSummary,
      seriesId: creationSeriesId,
      overlay: creationOverlay,
    });
    if (!request.ok) {
      setCreationValidation(request.reason);
      return;
    }
    setCreationValidation(null);
    const createdName = request.payload.name;
    const succeeded = await run(async () => {
      if (request.operation === "series") {
        await platformAuthor.createSeries(request.payload);
      } else if (request.operation === "scenario") {
        await platformAuthor.createScenario(request.payload);
      } else {
        await platformAuthor.createContentPackage(request.payload);
      }
    });
    if (!succeeded) {
      return;
    }
    setCreationName("");
    setCreationSummary("");
    setCreationOverlay(false);
    showToast({ tone: "success", message: copy.createSuccess(createdName) });
  }

  function changeCreationKind(kind: WorkCreationKind) {
    setCreationKind(kind);
    setCreationValidation(null);
    if (!creationSupportsOverlay(kind)) {
      setCreationOverlay(false);
    }
  }

  function target(productType: ProductType, entityId: string): WorkbenchTarget {
    return { productType, entityId };
  }

  if (!data && !error) {
    return <section className="platform-workspace"><p>{copy.loading}</p></section>;
  }
  if (!data) {
    return (
      <section className="platform-workspace">
        <p className="platform-error" role="alert">{error}</p>
      </section>
    );
  }

  return (
    <section className="platform-workspace" aria-labelledby="platform-works-title">
      <header className="platform-workspace-header">
        <span className="platform-icon" aria-hidden="true"><Library size={24} /></span>
        <div>
          <p>{workbenchCopy.platform.eyebrow}</p>
          <h1 id="platform-works-title">{copy.title}</h1>
          <span>{copy.body}</span>
        </div>
        <button
          className="platform-primary-button"
          disabled={busy}
          onClick={() => void openWorkbenchSession()}
          type="button"
        >
          <Rocket aria-hidden="true" size={17} />
          {copy.openWorkbench}
        </button>
      </header>
      {error ? <p className="platform-error" role="alert">{error}</p> : null}
      <section className="platform-create-section" aria-labelledby="platform-create-title">
        <header>
          <h2 id="platform-create-title">{copy.createTitle}</h2>
          <p>{copy.createBody}</p>
        </header>
        <form className="platform-create-form" onSubmit={createWork}>
          <FormField label={copy.createType} disabled={busy}>
            <select
              onChange={(event) => changeCreationKind(event.target.value as WorkCreationKind)}
              value={creationKind}
            >
              <option value="series">{copy.createSeries}</option>
              <option value="scenario">{copy.createScenario}</option>
              <option value="rule">{copy.createRulePackage}</option>
              <option value="background">{copy.createBackgroundPackage}</option>
            </select>
          </FormField>
          <FormField
            label={copy.createName}
            disabled={busy}
            error={creationValidation === "name_required" ? copy.nameRequired : undefined}
            required
          >
            <input
              maxLength={200}
              onChange={(event) => setCreationName(event.target.value)}
              value={creationName}
            />
          </FormField>
          <FormField label={copy.createSummary} className="platform-create-summary" disabled={busy}>
            <textarea
              onChange={(event) => setCreationSummary(event.target.value)}
              rows={3}
              value={creationSummary}
            />
          </FormField>
          {creationKind !== "series" ? (
            <FormField
              label={copy.createSeriesLink}
              disabled={busy}
              error={creationValidation === "series_required" ? copy.seriesRequired : undefined}
              required={creationKind === "scenario"}
            >
              <select
                onChange={(event) => setCreationSeriesId(event.target.value)}
                value={creationSeriesId}
              >
                <option value="">
                  {creationKind === "scenario" ? copy.createSelectSeries : copy.createNoSeries}
                </option>
                {data.series.map((series) => (
                  <option key={series.id} value={series.id}>{series.name}</option>
                ))}
              </select>
            </FormField>
          ) : null}
          {creationSupportsOverlay(creationKind) ? (
            <label className="platform-checkbox platform-create-overlay">
              <input
                checked={creationOverlay}
                disabled={busy}
                onChange={(event) => setCreationOverlay(event.target.checked)}
                type="checkbox"
              />
              <span>{copy.createOverlay}</span>
            </label>
          ) : null}
          <div className="platform-create-actions">
            <button className="platform-primary-button" disabled={busy} type="submit">
              <Plus aria-hidden="true" size={17} />
              {busy ? copy.creating : copy.createAction}
            </button>
          </div>
        </form>
      </section>
      <form className="platform-import-card" onSubmit={importPackage}>
        <div>
          <h2>{copy.importTitle}</h2>
          <p>{copy.importHint}</p>
        </div>
        <label className="platform-field platform-field-grow">
          <span>{copy.chooseFile}</span>
          <input
            accept=".zip,application/zip"
            key={importInputKey}
            onChange={(event) => setImportFile(event.target.files?.[0] ?? null)}
            type="file"
          />
        </label>
        <button className="platform-secondary-button" disabled={busy || !importFile} type="submit">
          <FileUp aria-hidden="true" size={17} />
          {busy ? copy.importing : copy.importAction}
        </button>
        {imported ? <p className="platform-success" role="status">{copy.importSuccess}</p> : null}
      </form>
      <section className="platform-proposal-section" aria-labelledby="evolution-proposals-title">
        <header>
          <h2 id="evolution-proposals-title">{copy.proposalsTitle}</h2>
          <p>{copy.proposalsBody}</p>
        </header>
        {proposals.length ? (
          <div className="platform-proposal-grid">
            {proposals.map((proposal) => (
              <article className="platform-work-card" key={proposal.id}>
                <header>
                  <span className="platform-status-badge">{copy.proposalChannel(proposal.channel)}</span>
                  <h3>{proposal.payload.title}</h3>
                  <p>{proposal.payload.summary}</p>
                  <small>{copy.proposalSource(proposal.tableId)}</small>
                </header>
                <p>{copy.proposalStatus(proposal.status)}</p>
                {proposal.status === "pending" ? (
                  <div className="platform-actions">
                    <button className="platform-primary-button" disabled={busy} onClick={() => void run(() => platformAuthor.adoptEvolutionProposal(proposal.id))} type="button">
                      <Check aria-hidden="true" size={16} />
                      {copy.adoptProposal}
                    </button>
                    {proposal.channel === "world" ? (
                      <button className="platform-secondary-button" disabled={busy} onClick={() => void run(() => platformAuthor.downgradeEvolutionProposal(proposal.id))} type="button">
                        <ArrowDown aria-hidden="true" size={16} />
                        {copy.downgradeProposal}
                      </button>
                    ) : null}
                    <button className="platform-secondary-button" disabled={busy} onClick={() => void archiveProposal(proposal)} type="button">
                      <Archive aria-hidden="true" size={16} />
                      {copy.archiveProposal}
                    </button>
                  </div>
                ) : null}
              </article>
            ))}
          </div>
        ) : <p>{copy.noProposals}</p>}
      </section>
      <div className="platform-work-groups">
        <section>
          <h2>{copy.seriesTitle}</h2>
          {data?.series.length ? data.series.map((series) => (
            <article className="platform-work-card" key={series.id}>
              <header><h3>{series.name}</h3><p>{series.summary || copy.noSummary}</p></header>
              <label className="platform-field">
                <span>{copy.publishLevel}</span>
                <select
                  disabled={busy}
                  onChange={(event) => void setPublishLevel("series", series.id, event.target.value as PublishLevel)}
                  value={series.publishLevel}
                >
                  <option value="private">{copy.privateLevel}</option>
                  <option value="targeted">{copy.targetedLevel}</option>
                  <option value="public">{copy.publicLevel}</option>
                </select>
              </label>
              <GrantManager
                subjectId={series.id}
                subjectKind="series"
                grants={series.grants}
                busy={busy}
                onGrant={grantSubject}
                onRevoke={revokeSubject}
              />
              <Link className="platform-secondary-button" to={`/platform/series/${encodeURIComponent(series.id)}`}>
                {workbenchCopy.platform.records.seriesHome}
              </Link>
              <Link className="platform-secondary-button" to={`/platform/series/${encodeURIComponent(series.id)}/manage`}>
                {copy.seriesDetails}
              </Link>
            </article>
          )) : <p>{copy.noSeries}</p>}
        </section>
        <section>
          <h2>{copy.scenariosTitle}</h2>
          {data?.scenarios.length ? data.scenarios.map((scenario) => (
            <article className="platform-work-card" key={scenario.id}>
              <header><h3>{scenario.name}</h3><p>{scenario.summary || copy.noSummary}</p><p>{copy.shareCode}: <code>{scenario.shareCode}</code></p></header>
              <label className="platform-field">
                <span>{copy.publishLevel}</span>
                <select
                  disabled={busy}
                  onChange={(event) => void setPublishLevel("scenarios", scenario.id, event.target.value as PublishLevel)}
                  value={scenario.publishLevel}
                >
                  <option value="private">{copy.privateLevel}</option>
                  <option value="targeted">{copy.targetedLevel}</option>
                  <option value="public">{copy.publicLevel}</option>
                </select>
              </label>
              <VersionList
                versions={scenario.versions}
                productType="scenario"
                entityId={scenario.id}
              />
              <GrantManager
                subjectId={scenario.id}
                subjectKind="scenarios"
                grants={scenario.grants}
                busy={busy}
                onGrant={grantSubject}
                onRevoke={revokeSubject}
              />
              <Link className="platform-secondary-button" to={`/platform/author/scenarios/${encodeURIComponent(scenario.id)}/records`}>
                {workbenchCopy.platform.records.authorRecords}
              </Link>
              <button
                className="platform-primary-button"
                disabled={busy}
                onClick={() => void openWorkbenchSession(target("scenario", scenario.id))}
                type="button"
              >
                <Rocket aria-hidden="true" size={17} />
                {copy.publishNew}
              </button>
            </article>
          )) : <p>{copy.noScenarios}</p>}
        </section>
        <section>
          <h2>{copy.packagesTitle}</h2>
          {data?.contentPackages.length ? data.contentPackages.map((item) => (
            <article className="platform-work-card" key={item.id}>
              <header>
                <h3>{item.name}</h3>
                <p>{copy.packageKind(item.kind, item.overlay)}</p>
                <p>{item.summary || copy.noSummary}</p>
              </header>
              <VersionList
                versions={item.versions}
                productType={item.kind === "rule" ? "rule-package" : "background-package"}
                entityId={item.id}
              />
              <button
                className="platform-primary-button"
                disabled={busy}
                onClick={() => void openWorkbenchSession(target(item.kind === "rule" ? "rule-package" : "background-package", item.id))}
                type="button"
              >
                <Rocket aria-hidden="true" size={17} />
                {copy.publishNew}
              </button>
            </article>
          )) : <p>{copy.noPackages}</p>}
        </section>
      </div>
    </section>
  );
}
