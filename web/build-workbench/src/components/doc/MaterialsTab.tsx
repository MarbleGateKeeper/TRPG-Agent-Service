import { Archive, File as FileIcon, Image, Link, Trash2, Upload, X } from "lucide-react";
import { useRef, useState } from "react";
import { statusLabel, workbenchCopy } from "../../copy.ts";
import type { MaterialItem } from "../../types";

export interface MaterialsTabProps {
  materials: MaterialItem[];
  readOnly?: boolean;
  busy?: boolean;
  onUpload: (file: File) => Promise<MaterialItem>;
  onAttach: (material: MaterialItem) => Promise<void> | void;
  onDeselect: (materialId: string) => Promise<void> | void;
  onRemove: (materialId: string) => Promise<void> | void;
}

export default function MaterialsTab({
  materials,
  readOnly = false,
  busy = false,
  onUpload,
  onAttach,
  onDeselect,
  onRemove,
}: MaterialsTabProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [message, setMessage] = useState(workbenchCopy.doc.materialsNoFile);
  const disabled = readOnly || busy;

  async function handleFiles(files: FileList | null) {
    const file = files?.[0];
    if (!file || disabled) {
      return;
    }
    setMessage(workbenchCopy.doc.materialUploadProgress(file.name));
    try {
      await onUpload(file);
      setMessage(workbenchCopy.doc.materialUploadDone(file.name));
    } catch {
      setMessage(workbenchCopy.doc.materialUploadFailed(file.name));
    } finally {
      if (inputRef.current) {
        inputRef.current.value = "";
      }
    }
  }

  return (
    <section className="materials-tab" aria-label={workbenchCopy.doc.materialsTitle}>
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
      </button>
      <input
        ref={inputRef}
        type="file"
        className="file-input"
        disabled={disabled}
        onChange={(event) => void handleFiles(event.target.files)}
      />

      <div className="material-list">
        {materials.length === 0 && <p className="empty-note">{workbenchCopy.doc.materialsEmpty}</p>}
        {materials.map((material) => (
          <MaterialRow
            key={material.id}
            material={material}
            disabled={disabled}
            onAttach={onAttach}
            onDeselect={onDeselect}
            onRemove={onRemove}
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
  onRemove: (materialId: string) => Promise<void> | void;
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
        <button type="button" className="danger-button" disabled={disabled} onClick={() => void onRemove(material.id)}>
          <Trash2 aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.removeMaterial}</span>
        </button>
      </div>
    </article>
  );
}
