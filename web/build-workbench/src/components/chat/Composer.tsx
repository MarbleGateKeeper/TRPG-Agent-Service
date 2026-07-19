import { Paperclip, Send, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { productTypeLabel, workbenchCopy } from "../../copy";
import type { WorkbenchSendContext } from "../../state/useWorkbench";
import type { MaterialItem } from "../../types";
import { composePayload, type ComposerContext } from "./composerModel";

export type { ComposerContext } from "./composerModel";

export interface ComposerProps {
  initialText?: string;
  contexts: ComposerContext[];
  onContextsChange: (contexts: ComposerContext[]) => void;
  disabled?: boolean;
  readOnly?: boolean;
  focusSignal?: number;
  onSubmit: (text: string, ctx: WorkbenchSendContext) => Promise<void> | void;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
}

export default function Composer({
  initialText = "",
  contexts,
  onContextsChange,
  disabled = false,
  readOnly = false,
  focusSignal = 0,
  onSubmit,
  onUploadMaterial,
}: ComposerProps) {
  const [text, setText] = useState(initialText);
  const [uploadError, setUploadError] = useState("");
  const [uploading, setUploading] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (initialText && !text) {
      setText(initialText);
    }
  }, [initialText, text]);

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) {
      return;
    }
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, maxComposerHeight())}px`;
  }, [text]);

  useEffect(() => {
    if (focusSignal > 0 && !readOnly) {
      textareaRef.current?.focus();
    }
  }, [focusSignal, readOnly]);

  async function submit() {
    const trimmed = text.trim();
    if (!trimmed || readOnly || disabled) {
      return;
    }
    const { messageText, context } = composePayload(trimmed, contexts);
    await onSubmit(messageText, context);
    setText("");
    onContextsChange([]);
  }

  async function handleUpload(files: FileList | null) {
    const selectedFiles = Array.from(files ?? []);
    if (selectedFiles.length === 0 || readOnly || disabled) {
      return;
    }
    setUploading(true);
    setUploadError("");
    const nextContexts = [...contexts];
    try {
      for (const file of selectedFiles) {
        const material = await onUploadMaterial(file);
        nextContexts.push({
          kind: "material",
          id: material.id,
          title: material.title || material.fileName || material.id,
        });
      }
      onContextsChange(nextContexts);
    } catch {
      setUploadError(workbenchCopy.chat.uploadFailed);
    } finally {
      setUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  }

  return (
    <form
      className="composer"
      onDragOver={(event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = readOnly || disabled ? "none" : "copy";
      }}
      onDrop={(event) => {
        event.preventDefault();
        void handleUpload(event.dataTransfer.files);
      }}
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      {contexts.length > 0 && (
        <div className="context-chips">
          {contexts.map((context, index) => (
            <span key={`${context.kind}-${context.title}-${index}`} className="context-chip">
              {contextLabel(context)}
              <button
                type="button"
                aria-label={workbenchCopy.chat.removeContext}
                title={workbenchCopy.chat.removeContext}
                onClick={() => onContextsChange(contexts.filter((_, itemIndex) => itemIndex !== index))}
              >
                <X aria-hidden="true" size={14} />
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="composer-row">
        <button
          type="button"
          className="icon-button"
          disabled={readOnly || uploading}
          title={workbenchCopy.chat.upload}
          aria-label={workbenchCopy.chat.upload}
          onClick={() => fileInputRef.current?.click()}
        >
          <Paperclip aria-hidden="true" size={16} />
        </button>
        <textarea
          ref={textareaRef}
          value={text}
          disabled={readOnly}
          placeholder={disabled ? workbenchCopy.chat.composerBusyPlaceholder : workbenchCopy.chat.composerPlaceholder}
          rows={1}
          onChange={(event) => setText(event.target.value)}
          onPaste={(event) => {
            const files = event.clipboardData.files;
            if (files.length === 0) {
              return;
            }
            event.preventDefault();
            void handleUpload(files);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void submit();
            }
          }}
        />
        <button
          type="submit"
          className="primary-button icon-text-button"
          disabled={readOnly || disabled || !text.trim()}
          title={workbenchCopy.chat.send}
        >
          <Send aria-hidden="true" size={16} />
          <span>{workbenchCopy.chat.send}</span>
        </button>
      </div>
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="file-input"
        onChange={(event) => void handleUpload(event.target.files)}
      />
      {text.length > 2048 && <p className="composer-notice">{workbenchCopy.chat.longPasteNotice}</p>}
      {uploadError && <p className="composer-error">{uploadError}</p>}
    </form>
  );
}

function contextLabel(context: ComposerContext): string {
  if (context.kind === "material") {
    return workbenchCopy.chat.contextMaterial(context.title);
  }
  return `${productTypeLabel(context.anchor.productType)} · ${context.title}`;
}

function maxComposerHeight(): number {
  const styles = getComputedStyle(document.documentElement);
  const line = Number.parseFloat(styles.getPropertyValue("--fs-doc")) || 16;
  return line * 6;
}
