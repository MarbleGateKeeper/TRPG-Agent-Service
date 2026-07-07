import { FormEvent, useState } from "react";
import { workbenchCopy } from "../../copy.ts";
import type { ContentBlock, ReviewBlock } from "../../types";
import { stringifySectionContent } from "./documentModel.ts";

export interface SectionEditBoxProps {
  block: ContentBlock;
  editableReview?: ReviewBlock;
  busy?: boolean;
  readOnly?: boolean;
  onCancel: () => void;
  onSubmit: (reviewBlockId: string, authorEditedMarkdown: string) => Promise<void> | void;
  onSubmitConversational: (text: string) => Promise<void> | void;
}

export default function SectionEditBox({
  block,
  editableReview,
  busy = false,
  readOnly = false,
  onCancel,
  onSubmit,
  onSubmitConversational,
}: SectionEditBoxProps) {
  const [text, setText] = useState(() => stringifySectionContent(block.content));
  const [message, setMessage] = useState("");
  const disabled = busy || readOnly;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed) {
      setMessage(workbenchCopy.doc.editEmpty);
      return;
    }
    setMessage("");
    try {
      if (editableReview) {
        await onSubmit(editableReview.id, trimmed);
        setMessage(workbenchCopy.doc.patchSent);
      } else {
        await onSubmitConversational(trimmed);
      }
      onCancel();
    } catch {
      setMessage(workbenchCopy.doc.editFailed);
    }
  }

  return (
    <form className="section-edit-box" onSubmit={(event) => void submit(event)}>
      <p>{editableReview ? workbenchCopy.doc.editHelp : workbenchCopy.doc.editHelpConversational}</p>
      <textarea value={text} disabled={readOnly || busy} onChange={(event) => setText(event.target.value)} />
      <div>
        <button type="button" className="secondary-button" onClick={onCancel}>
          {workbenchCopy.doc.editCancel}
        </button>
        <button type="submit" className="primary-button" disabled={disabled || !text.trim()}>
          {workbenchCopy.doc.editSubmit}
        </button>
      </div>
      {message && <p className="section-edit-message">{message}</p>}
    </form>
  );
}
