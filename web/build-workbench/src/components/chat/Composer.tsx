import { Paperclip, Send, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { workbenchCopy } from "../../copy";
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
  autoContinueEnabled?: boolean;
  onAutoContinueEnabledChange?: (enabled: boolean) => void;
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
  autoContinueEnabled = true,
  onAutoContinueEnabledChange,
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
    if (selectedFiles.length === 0 || readOnly) {
      return;
    }
    setUploading(true);
    setUploadError("");
    const nextContexts = [...contexts];
    try {
      for (const file of selectedFiles) {
        const material = await onUploadMaterial(file);
        nextContexts.push({ kind: "material", id: material.id, title: material.title });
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
      {onAutoContinueEnabledChange && (
        <div className="composer-toolbar">
          <label className="composer-toggle" title={workbenchCopy.chat.autoContinueSwitchTitle}>
            <input
              type="checkbox"
              checked={autoContinueEnabled}
              disabled={readOnly}
              onChange={(event) => onAutoContinueEnabledChange(event.currentTarget.checked)}
            />
            <span className="composer-toggle-switch" aria-hidden="true" />
            <span>{workbenchCopy.chat.autoContinueSwitch}</span>
          </label>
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
  if (context.kind === "section") {
    return workbenchCopy.chat.contextSection(context.title);
  }
  if (context.kind === "material") {
    return workbenchCopy.chat.contextMaterial(context.title);
  }
  if (context.kind === "agenda") {
    return workbenchCopy.chat.contextAgenda(context.title);
  }
  return workbenchCopy.chat.contextReview(context.title);
}

function maxComposerHeight(): number {
  const styles = getComputedStyle(document.documentElement);
  const line = Number.parseFloat(styles.getPropertyValue("--fs-doc")) || 16;
  return line * 6;
}
