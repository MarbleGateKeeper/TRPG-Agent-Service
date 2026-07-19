import { Archive, File as FileIcon, Image, Link, Trash2, X } from "lucide-react";
import { useState } from "react";
import {
  materialKindLabel,
  materialLastRead,
  materialVerification,
  statusLabel,
  workbenchCopy,
} from "../../copy.ts";
import type { MaterialItem } from "../../types";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";

export interface MaterialsTabProps {
  materials: MaterialItem[];
  readOnly?: boolean;
  busy?: boolean;
  onAttach: (material: MaterialItem) => Promise<void> | void;
  onDeselect: (materialId: string) => Promise<void> | void;
  onRemove: (materialId: string) => Promise<void> | void;
}

export default function MaterialsTab({
  materials,
  readOnly = false,
  busy = false,
  onAttach,
  onDeselect,
  onRemove,
}: MaterialsTabProps) {
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const [actionError, setActionError] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const disabled = readOnly || busy || actionBusy;

  async function removeMaterial(material: MaterialItem) {
    if (actionBusy) {
      return;
    }
    setActionError("");
    const actionLabel = `${workbenchCopy.doc.removeMaterial}: ${material.title}`;
    if (!await confirmAction({ actionLabel })) {
      return;
    }
    setActionBusy(true);
    try {
      await onRemove(material.id);
      const successMessage = workbenchCopy.interactions.actionSucceeded(workbenchCopy.doc.removeMaterial);
      showToast({ tone: "success", message: successMessage });
    } catch {
      const failureMessage = workbenchCopy.interactions.actionFailed(workbenchCopy.doc.removeMaterial);
      setActionError(failureMessage);
      showToast({ tone: "error", message: failureMessage });
    } finally {
      setActionBusy(false);
    }
  }

  return (
    <section className="materials-tab" aria-label={workbenchCopy.doc.materialsTitle}>
      {actionError ? (
        <p className="document-error" role="alert">{actionError}</p>
      ) : null}

      <div className="material-list">
        {materials.length === 0 && <p className="empty-note">{workbenchCopy.doc.materialsEmpty}</p>}
        {materials.map((material) => (
          <MaterialRow
            key={material.id}
            material={material}
            disabled={disabled}
            onAttach={onAttach}
            onDeselect={onDeselect}
            onRemove={() => removeMaterial(material)}
          />
        ))}
      </div>

      <aside className="custody-note">
        <Archive aria-hidden="true" size={16} />
        <p>{workbenchCopy.doc.materialCustody}</p>
      </aside>
    </section>
  );
}

function MaterialRow({
  material,
  disabled,
  onAttach,
  onDeselect,
  onRemove,
}: {
  material: MaterialItem;
  disabled: boolean;
  onAttach: (material: MaterialItem) => Promise<void> | void;
  onDeselect: (materialId: string) => Promise<void> | void;
  onRemove: () => Promise<void> | void;
}) {
  const Icon = material.mediaType?.startsWith("image") ? Image : FileIcon;
  return (
    <article className={`material-row status-${material.status}${material.selected ? " is-selected" : ""}`}>
      <div className="material-row-main">
        <Icon aria-hidden="true" size={18} />
        <span>
          <strong>{material.title}</strong>
          <small>
            {materialKindLabel(material.kind)}
            {material.fileName ? ` · ${material.fileName}` : ` · ${workbenchCopy.doc.materialFileFallback}`}
          </small>
        </span>
        <em>{materialVerification(material.status)}</em>
      </div>
      <div className="material-row-meta">
        <span>{material.selected ? workbenchCopy.doc.materialSelected : workbenchCopy.doc.materialNotSelected}</span>
        <span>{statusLabel(material.status)}</span>
        <span>{material.sha256 ? workbenchCopy.doc.materialHash(material.sha256) : workbenchCopy.doc.materialHashPending}</span>
        {material.retentionExpiresAt && <span>{workbenchCopy.doc.materialRetention(material.retentionExpiresAt)}</span>}
        <span>{materialLastRead(material.lastRead)}</span>
      </div>
      <div className="material-row-actions">
        <button type="button" className="secondary-button" disabled={disabled || material.selected} onClick={() => void onAttach(material)}>
          <Link aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.attachMaterial}</span>
        </button>
        <button type="button" className="secondary-button" disabled={disabled || !material.selected} onClick={() => void onDeselect(material.id)}>
          <X aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.deselectMaterial}</span>
        </button>
        <button type="button" className="danger-button" disabled={disabled} onClick={() => void onRemove()}>
          <Trash2 aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.removeMaterial}</span>
        </button>
      </div>
    </article>
  );
}
