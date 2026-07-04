import { useRef, useState } from "react";
import { Archive, File as FileIcon, Image, Trash2, Upload, X } from "lucide-react";
import { statusLabel } from "../copy";
import type { MaterialItem } from "../types";

interface MaterialPanelProps {
  materials: MaterialItem[];
  selectedMaterialId: string;
  onSelectMaterial: (material: MaterialItem) => void;
  onUpload: (file: File) => Promise<void>;
  onDeselect: (materialId: string) => Promise<void>;
  onRemove: (materialId: string) => Promise<void>;
  isReadOnly: boolean;
  isUploading: boolean;
  readOnlyGuidance: string;
}

export default function MaterialPanel({
  materials,
  selectedMaterialId,
  onSelectMaterial,
  onUpload,
  onDeselect,
  onRemove,
  isReadOnly,
  isUploading,
  readOnlyGuidance,
}: MaterialPanelProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [queuedFile, setQueuedFile] = useState<string>("还没有选择文件");
  const uploadsDisabled = isReadOnly || isUploading;

  async function handleFiles(files: FileList | null) {
    if (uploadsDisabled) {
      return;
    }
    const file = files?.[0];
    if (!file) {
      return;
    }

    setQueuedFile(`${file.name} 正在上传`);
    try {
      await onUpload(file);
      setQueuedFile(`${file.name} 已加入材料区`);
    } catch {
      setQueuedFile(`${file.name} 上传失败`);
    }
  }

  return (
    <aside className="material-panel panel" aria-label="材料上传和列表">
      <div className="panel-heading">
        <div>
          <span className="eyebrow">参考材料</span>
          <h2>材料区</h2>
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
        <span>{uploadsDisabled ? "暂不能上传" : "拖入或选择文件"}</span>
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
          const controlsDisabled = isReadOnly || isUploading;
          return (
            <div
              className={`material-row ${material.id === selectedMaterialId ? "selected" : ""} status-${material.status}`}
              key={material.id}
            >
              <button type="button" className="material-row-main" onClick={() => onSelectMaterial(material)}>
                <Icon size={16} />
                <span>
                  <strong>{material.title}</strong>
                  <small>{material.fileName ?? "来源文件"}</small>
                </span>
                <em>{statusLabel(material.status)}</em>
              </button>
              <div className="material-row-actions" aria-label={`${material.title} 操作`}>
                <button
                  type="button"
                  title="取消选择"
                  disabled={controlsDisabled}
                  onClick={() => onDeselect(material.id)}
                >
                  <X size={14} />
                  <span>取消选择</span>
                </button>
                <button
                  type="button"
                  title="移除"
                  disabled={controlsDisabled}
                  onClick={() => onRemove(material.id)}
                >
                  <Trash2 size={14} />
                  <span>移除</span>
                </button>
              </div>
            </div>
          );
        })}
      </div>

      <div className="custody-note">
        <Archive size={16} />
        <p>材料只在当前创作期内临时保存。重要文件请在本地长期保管。</p>
      </div>
    </aside>
  );
}
