import { useRef, useState } from "react";
import { Archive, File as FileIcon, Image, Upload } from "lucide-react";
import type { MaterialItem } from "../types";

interface MaterialPanelProps {
  materials: MaterialItem[];
  selectedMaterialId: string;
  onSelectMaterial: (material: MaterialItem) => void;
  onUpload: (file: File) => Promise<void>;
  isReadOnly: boolean;
  isUploading: boolean;
  readOnlyGuidance: string;
}

export default function MaterialPanel({
  materials,
  selectedMaterialId,
  onSelectMaterial,
  onUpload,
  isReadOnly,
  isUploading,
  readOnlyGuidance,
}: MaterialPanelProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [queuedFile, setQueuedFile] = useState<string>("No local file queued");
  const uploadsDisabled = isReadOnly || isUploading;

  async function handleFiles(files: FileList | null) {
    if (uploadsDisabled) {
      return;
    }
    const file = files?.[0];
    if (!file) {
      return;
    }

    setQueuedFile(`${file.name} - uploading to ArtifactRegistry`);
    try {
      await onUpload(file);
      setQueuedFile(`${file.name} - imported`);
    } catch {
      setQueuedFile(`${file.name} - upload failed`);
    }
  }

  return (
    <aside className="material-panel panel" aria-label="Material upload and state">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">ArtifactRegistry</span>
          <h2>材料入机</h2>
        </div>
        <Upload size={18} />
      </div>

      <button
        className="dropzone"
        type="button"
        disabled={uploadsDisabled}
        onClick={() => {
          if (!uploadsDisabled) {
            inputRef.current?.click();
          }
        }}
        onDragOver={(event) => {
          event.preventDefault();
          if (uploadsDisabled) {
            event.dataTransfer.dropEffect = "none";
          }
        }}
        onDrop={(event) => {
          event.preventDefault();
          if (uploadsDisabled) {
            return;
          }
          handleFiles(event.dataTransfer.files);
        }}
      >
        <Upload size={20} />
        <span>{uploadsDisabled ? "Uploads disabled" : "Drop or select upload"}</span>
        <small>{queuedFile}</small>
      </button>
      {isReadOnly && <p className="terminal-guidance">{readOnlyGuidance}</p>}
      <input
        ref={inputRef}
        className="sr-only"
        type="file"
        disabled={uploadsDisabled}
        onChange={(event) => handleFiles(event.target.files)}
      />

      <div className="material-list">
        {materials.map((material) => {
          const Icon = material.mediaType?.startsWith("image") ? Image : FileIcon;
          return (
            <button
              type="button"
              className={`material-row ${material.id === selectedMaterialId ? "selected" : ""} status-${material.status}`}
              key={material.id}
              onClick={() => onSelectMaterial(material)}
            >
              <Icon size={16} />
              <span>
                <strong>{material.title}</strong>
                <small>{material.fileName ?? material.id}</small>
              </span>
              <em>{material.status}</em>
            </button>
          );
        })}
      </div>

      <div className="custody-note">
        <Archive size={16} />
        <p>Service cache expires with the stage. Author keeps long-term custody after download.</p>
      </div>
    </aside>
  );
}
