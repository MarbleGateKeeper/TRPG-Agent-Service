import { Archive, File as FileIcon, Image, Link, Trash2, Upload, X } from "lucide-react";
import { useRef, useState } from "react";
import { statusLabel, workbenchCopy } from "../../copy.ts";
import type { MaterialItem } from "../../types";
import { useConfirmation } from "../foundation/ConfirmationProvider.tsx";
import { useToast } from "../foundation/ToastProvider.tsx";

export interface MaterialsTabProps {
  materials: MaterialItem[];
  readOnly?: boolean;
  busy?: boolean;
  onUpload: (file: File) => Promise<MaterialItem>;
  onRegisterUrl: (url: string) => Promise<MaterialItem>;
  onAttach: (material: MaterialItem) => Promise<void> | void;
  onDeselect: (materialId: string) => Promise<void> | void;
  onRemove: (materialId: string) => Promise<void> | void;
}

export default function MaterialsTab({
  materials,
  readOnly = false,
  busy = false,
  onUpload,
  onRegisterUrl,
  onAttach,
  onDeselect,
  onRemove,
}: MaterialsTabProps) {
  const { confirmAction } = useConfirmation();
  const { showToast } = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [message, setMessage] = useState(workbenchCopy.doc.materialsNoFile);
  const [actionError, setActionError] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [urlInput, setUrlInput] = useState("");
  const disabled = readOnly || busy || actionBusy;

  async function handleFiles(files: FileList | null) {
    const selectedFiles = Array.from(files ?? []);
    if (selectedFiles.length === 0 || disabled) {
      return;
    }
    for (const file of selectedFiles) {
      setMessage(workbenchCopy.doc.materialUploadProgress(file.name));
      try {
        await onUpload(file);
        setMessage(workbenchCopy.doc.materialUploadDone(file.name));
      } catch (error) {
        setMessage(materialUploadFailureMessage(file.name, error));
      }
    }
    if (inputRef.current) {
      inputRef.current.value = "";
    }
  }

  async function handleRegisterUrl() {
    if (disabled) {
      return;
    }
    const url = urlInput.trim();
    if (!url) {
      setMessage(workbenchCopy.doc.materialUrlInvalid);
      return;
    }
    try {
      await onRegisterUrl(url);
      setUrlInput("");
      setMessage(workbenchCopy.doc.materialUrlAdded);
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error ?? "");
      setMessage(text.includes("invalid_material_url") || text.includes("invalid_url")
        ? workbenchCopy.doc.materialUrlInvalid
        : workbenchCopy.doc.materialUrlFailed);
    }
  }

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
      <form
        className="material-url-form"
        onSubmit={(event) => {
          event.preventDefault();
          void handleRegisterUrl();
        }}
      >
        <label>
          <span>{workbenchCopy.doc.materialUrlLabel}</span>
          <input
            type="text"
            value={urlInput}
            disabled={disabled}
            placeholder={workbenchCopy.doc.materialUrlPlaceholder}
            onChange={(event) => setUrlInput(event.target.value)}
          />
        </label>
        <button type="submit" className="secondary-button" disabled={disabled || !urlInput.trim()}>
          <Link aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.materialUrlSubmit}</span>
        </button>
      </form>

      <button
        type="button"
        className="material-dropzone"
        disabled={disabled}
        onClick={() => inputRef.current?.click()}
        onDragOver={(event) => {
          event.preventDefault();
          event.dataTransfer.dropEffect = disabled ? "none" : "copy";
        }}
        onDrop={(event) => {
          event.preventDefault();
          void handleFiles(event.dataTransfer.files);
        }}
      >
        <Upload aria-hidden="true" size={20} />
        <strong>{disabled ? workbenchCopy.doc.materialUploadDisabled : workbenchCopy.doc.materialUploadAction}</strong>
        <span>{message}</span>
        <small>{workbenchCopy.doc.materialUploadHint}</small>
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        className="file-input"
        disabled={disabled}
        onChange={(event) => void handleFiles(event.target.files)}
      />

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

function materialUploadFailureMessage(fileName: string, error: unknown): string {
  const text = error instanceof Error ? error.message : String(error ?? "");
  if (text.includes("413") || text.includes("upload_too_large")) {
    return workbenchCopy.doc.materialUploadTooLarge(fileName);
  }
  if (text.includes("unsupported_media_type")) {
    return workbenchCopy.doc.materialUploadUnsupported(fileName);
  }
  return workbenchCopy.doc.materialUploadFailed(fileName);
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
    <article className={`material-row status-${material.status}`}>
      <div className="material-row-main">
        <Icon aria-hidden="true" size={18} />
        <span>
          <strong>{material.title}</strong>
          <small>{material.fileName ?? workbenchCopy.doc.materialFileFallback}</small>
        </span>
        <em>{statusLabel(material.status)}</em>
      </div>
      <div className="material-row-meta">
        <span>{material.sha256 ? workbenchCopy.doc.materialHash(material.sha256) : workbenchCopy.doc.materialHashPending}</span>
        {material.retentionExpiresAt && <span>{workbenchCopy.doc.materialRetention(material.retentionExpiresAt)}</span>}
      </div>
      <div className="material-row-actions">
        <button type="button" className="secondary-button" disabled={disabled} onClick={() => void onAttach(material)}>
          <Link aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.attachMaterial}</span>
        </button>
        <button type="button" className="secondary-button" disabled={disabled} onClick={() => void onDeselect(material.id)}>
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
