import { ArrowLeft, Check, LockKeyhole, PackageCheck } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { platformAuthor, type ProductType } from "../../api/platformAuthor.ts";
import { PlatformAuthError } from "../../api/platformAuth.ts";
import { workbenchCopy } from "../../copy.ts";
import { createLatestRequestGate } from "../doc/sealModel.ts";
import DetailView from "../foundation/DetailView.tsx";
import FormField from "../foundation/FormField.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";
import {
  buildReleaseParameters,
  findReleaseTarget,
  type ReleaseTarget,
} from "./releaseConfirmationModel.ts";

interface ReleaseConfirmationPageProps {
  productType: ProductType;
  entityId: string;
  versionId: string;
  onLoggedOut: () => void;
}

type LoadStatus = "loading" | "ready" | "missing" | "error";

export default function ReleaseConfirmationPage({
  productType,
  entityId,
  versionId,
  onLoggedOut,
}: ReleaseConfirmationPageProps) {
  const copy = workbenchCopy.platform.releaseConfirmation;
  const { showToast } = useToast();
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [target, setTarget] = useState<ReleaseTarget | null>(null);
  const [migrationNotes, setMigrationNotes] = useState("");
  const [minPlayers, setMinPlayers] = useState("");
  const [maxPlayers, setMaxPlayers] = useState("");
  const [majorUpgrade, setMajorUpgrade] = useState(false);
  const [preservePrevious, setPreservePrevious] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const loadGate = useRef(createLatestRequestGate());
  const saveGate = useRef(createLatestRequestGate());

  useEffect(() => {
    const requestId = loadGate.current.begin();
    setStatus("loading");
    setTarget(null);
    void platformAuthor.works().then(
      (works) => {
        if (!loadGate.current.isCurrent(requestId)) {
          return;
        }
        const nextTarget = findReleaseTarget(works, productType, entityId, versionId);
        if (!nextTarget) {
          setStatus("missing");
          return;
        }
        setTarget(nextTarget);
        setMigrationNotes(nextTarget.version.migrationNotes ?? "");
        setMinPlayers(nextTarget.version.minPlayers?.toString() ?? "");
        setMaxPlayers(nextTarget.version.maxPlayers?.toString() ?? "");
        setMajorUpgrade(nextTarget.version.majorUpgrade);
        setPreservePrevious(nextTarget.version.preservePrevious);
        setStatus("ready");
      },
      (cause) => {
        if (!loadGate.current.isCurrent(requestId)) {
          return;
        }
        if (cause instanceof PlatformAuthError && cause.status === 401) {
          onLoggedOut();
          return;
        }
        setStatus("error");
      },
    );
    return () => {
      loadGate.current.begin();
      saveGate.current.begin();
    };
  }, [entityId, onLoggedOut, productType, versionId]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!target || target.version.parametersLocked || saving) {
      return;
    }
    const built = buildReleaseParameters(productType, {
      migrationNotes,
      minPlayers,
      maxPlayers,
      majorUpgrade,
      preservePrevious,
    });
    if (!built.ok) {
      setValidationError(copy.invalidPlayerRange);
      return;
    }

    const requestId = saveGate.current.begin();
    setSaving(true);
    setValidationError(null);
    try {
      const nextVersion = productType === "scenario"
        ? await platformAuthor.updateScenarioVersionParameters(entityId, versionId, built.payload)
        : await platformAuthor.updateContentPackageVersionParameters(entityId, versionId, built.payload);
      if (!saveGate.current.isCurrent(requestId)) {
        return;
      }
      setTarget((current) => current ? { ...current, version: nextVersion } : current);
      showToast({ tone: "success", message: copy.saveSuccess });
    } catch (cause) {
      if (!saveGate.current.isCurrent(requestId)) {
        return;
      }
      if (cause instanceof PlatformAuthError && cause.status === 401) {
        onLoggedOut();
        return;
      }
      if (cause instanceof PlatformAuthError && cause.message === "version_params_locked") {
        setTarget((current) => current
          ? { ...current, version: { ...current.version, parametersLocked: true } }
          : current);
        showToast({ tone: "error", message: copy.locked });
        return;
      }
      showToast({ tone: "error", message: copy.saveFailed });
    } finally {
      if (saveGate.current.isCurrent(requestId)) {
        setSaving(false);
      }
    }
  }

  if (status === "loading") {
    return <main className="platform-release-page" role="status"><p>{copy.loading}</p></main>;
  }
  if (status === "missing" || target === null) {
    return <ReleaseGuard message={status === "error" ? copy.loadFailed : copy.notFound} />;
  }

  const locked = target.version.parametersLocked;
  return (
    <main className="platform-release-page">
      <header className="platform-release-header">
        <PackageCheck aria-hidden="true" size={28} />
        <div>
          <span>{copy.title}</span>
          <h1>{target.entityName}</h1>
          <p>{copy.versionSummary(target.version.version, target.version.id)}</p>
        </div>
        <Link className="platform-secondary-button" to="/platform/works">
          <ArrowLeft aria-hidden="true" size={16} />
          {copy.backToWorks}
        </Link>
      </header>

      {productType === "scenario" ? (
        <section className="platform-release-stacks" aria-label={copy.stacksTitle}>
          <div>
            <h2>{copy.ruleStack}</h2>
            <DetailView label={copy.ruleStack} value={target.version.ruleStackPackages ?? []} />
          </div>
          <div>
            <h2>{copy.backgroundStack}</h2>
            <DetailView label={copy.backgroundStack} value={target.version.backgroundStackPackages ?? []} />
          </div>
        </section>
      ) : null}

      {locked ? (
        <p className="platform-release-lock" role="status">
          <LockKeyhole aria-hidden="true" size={18} />
          <span>{copy.locked}</span>
        </p>
      ) : null}

      <form className="platform-release-form" onSubmit={submit}>
        <FormField label={copy.migrationNotes} hint={copy.migrationNotesHint} disabled={locked || saving}>
          <textarea
            rows={5}
            value={migrationNotes}
            onChange={(event) => setMigrationNotes(event.target.value)}
          />
        </FormField>
        {productType === "scenario" ? (
          <div className="platform-release-player-range">
            <FormField label={copy.minPlayers} error={validationError} disabled={locked || saving}>
              <input
                min={1}
                step={1}
                type="number"
                value={minPlayers}
                onChange={(event) => setMinPlayers(event.target.value)}
              />
            </FormField>
            <FormField label={copy.maxPlayers} disabled={locked || saving}>
              <input
                min={1}
                step={1}
                type="number"
                value={maxPlayers}
                onChange={(event) => setMaxPlayers(event.target.value)}
              />
            </FormField>
          </div>
        ) : null}
        <div className="platform-release-switches">
          <FormField label={copy.majorUpgrade} hint={copy.majorUpgradeHint} disabled={locked || saving}>
            <input
              checked={majorUpgrade}
              type="checkbox"
              onChange={(event) => setMajorUpgrade(event.target.checked)}
            />
          </FormField>
          <FormField label={copy.preservePrevious} hint={copy.preservePreviousHint} disabled={locked || saving}>
            <input
              checked={preservePrevious}
              type="checkbox"
              onChange={(event) => setPreservePrevious(event.target.checked)}
            />
          </FormField>
        </div>
        <div className="platform-release-actions">
          <button className="platform-primary-button" disabled={locked || saving} type="submit">
            <Check aria-hidden="true" size={16} />
            {saving ? copy.saving : copy.saveAction}
          </button>
        </div>
      </form>
    </main>
  );
}

function ReleaseGuard({ message }: { message: string }) {
  const copy = workbenchCopy.platform.releaseConfirmation;
  return (
    <main className="platform-release-page">
      <p className="platform-notice" role="alert">{message}</p>
      <Link className="platform-secondary-button" to="/platform/works">
        <ArrowLeft aria-hidden="true" size={16} />
        {copy.backToWorks}
      </Link>
    </main>
  );
}
