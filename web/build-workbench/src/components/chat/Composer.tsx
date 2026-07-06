import { Paperclip, Send, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { workbenchCopy } from "../../copy";
import type { WorkbenchSendContext } from "../../state/useWorkbench";
import type { MaterialItem } from "../../types";

export type ComposerContext =
  | { kind: "section"; title: string }
  | { kind: "material"; id: string; title: string }
  | { kind: "review"; id: string; title: string };

export interface ComposerProps {
  initialText?: string;
  contexts: ComposerContext[];
  onContextsChange: (contexts: ComposerContext[]) => void;
  disabled?: boolean;
  readOnly?: boolean;
  onSubmit: (text: string, ctx: WorkbenchSendContext) => Promise<void> | void;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
}

export default function Composer({
  initialText = "",
  contexts,
  onContextsChange,
  disabled = false,
  readOnly = false,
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

  async function handleUpload(file: File | undefined) {
    if (!file || readOnly) {
      return;
    }
    setUploading(true);
    setUploadError("");
    try {
      const material = await onUploadMaterial(file);
      onContextsChange([...contexts, { kind: "material", id: material.id, title: material.title }]);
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
    <form className="composer" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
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
        className="file-input"
        onChange={(event) => void handleUpload(event.target.files?.[0])}
      />
      {uploadError && <p className="composer-error">{uploadError}</p>}
    </form>
  );
}

function composePayload(text: string, contexts: ComposerContext[]): { messageText: string; context: WorkbenchSendContext } {
  const sectionLines = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "section" }> => context.kind === "section")
    .map((context) => workbenchCopy.chat.sectionPrefix(context.title));
  const materialIds = contexts
    .filter((context): context is Extract<ComposerContext, { kind: "material" }> => context.kind === "material")
    .map((context) => context.id);
  const review = contexts.find(
    (context): context is Extract<ComposerContext, { kind: "review" }> => context.kind === "review",
  );

  return {
    messageText: [...sectionLines, text].join(sectionLines.length ? "\n" : ""),
    context: {
      selectedMaterialIds: materialIds.length ? materialIds : undefined,
      selectedReviewBlockId: review?.id,
    },
  };
}

function contextLabel(context: ComposerContext): string {
  if (context.kind === "section") {
    return workbenchCopy.chat.contextSection(context.title);
  }
  if (context.kind === "material") {
    return workbenchCopy.chat.contextMaterial(context.title);
  }
  return workbenchCopy.chat.contextReview(context.title);
}

function maxComposerHeight(): number {
  const styles = getComputedStyle(document.documentElement);
  const line = Number.parseFloat(styles.getPropertyValue("--fs-doc")) || 16;
  return line * 6;
}
