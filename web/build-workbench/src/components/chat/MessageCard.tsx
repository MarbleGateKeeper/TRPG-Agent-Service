import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { workbenchCopy } from "../../copy";
import type { ConversationEntry } from "../../types";
import { withheldContinueChip } from "./messageModel";
import OptionChips from "./OptionChips";
import WorkLogList from "./WorkLogList";

export interface MessageCardProps {
  entry: ConversationEntry;
  latestAssistantId?: string;
  latestAssistantEntryId?: string;
  optionsDisabled?: boolean;
  onPickOption: (label: string) => void;
  onContinueWithheld?: (message: string) => void;
  onJumpToSection: (path: string) => void;
}

export default function MessageCard({
  entry,
  latestAssistantId,
  latestAssistantEntryId,
  optionsDisabled = false,
  onPickOption,
  onContinueWithheld,
  onJumpToSection,
}: MessageCardProps) {
  if (entry.role === "author") {
    return (
      <article className="message-card message-author">
        <p>{entry.text}</p>
        {entry.materialRefs && entry.materialRefs.length > 0 && (
          <div className="message-material-refs" aria-label={workbenchCopy.chat.materialReferencesLabel}>
            {entry.materialRefs.map((material) => (
              <span key={material.id} className="context-chip">
                {workbenchCopy.chat.materialReference(material.title || material.url || material.fileName || material.id)}
              </span>
            ))}
          </div>
        )}
        {entry.materialWarnings && entry.materialWarnings.length > 0 && (
          <div className="message-material-warnings" role="status">
            {entry.materialWarnings.map((warning) => (
              <p key={`${warning.url}:${warning.reason}`}>
                {workbenchCopy.chat.materialReferenceWarning(warning.url, warning.reason)}
              </p>
            ))}
          </div>
        )}
        <MessageTime value={entry.createdAt} />
      </article>
    );
  }

  if (entry.role === "assistant") {
    const changedPaths = entry.processing?.changedPaths ?? [];
    const canPickOptions = entry.id === latestAssistantId && !optionsDisabled;
    const continueChip =
      entry.id === latestAssistantEntryId && !optionsDisabled ? withheldContinueChip(entry) : null;
    return (
      <article className="message-card message-assistant">
        <div className="markdown-body">
          {(entry.texts.length ? entry.texts : [workbenchCopy.chat.noReply]).map((text, index) => (
            <ReactMarkdown key={`${entry.id}-${index}`} remarkPlugins={[remarkGfm]}>
              {text}
            </ReactMarkdown>
          ))}
        </div>
        <WorkLogList steps={entry.workLog} />
        <OptionChips
          options={entry.authorOptions}
          sourceTurnId={entry.rootTurnId ?? entry.id}
          disabled={!canPickOptions}
          onPick={(option) => onPickOption(option.label)}
        />
        {continueChip && (
          <div className="option-chips">
            <button
              type="button"
              className="option-chip"
              disabled={!onContinueWithheld}
              title={workbenchCopy.chat.optionTitle(continueChip.message)}
              onClick={() => onContinueWithheld?.(continueChip.message)}
            >
              {continueChip.label}
            </button>
          </div>
        )}
        {changedPaths.length > 0 && (
          <div className="changed-paths">
            <span>{workbenchCopy.chat.updatedPrefix}</span>
            {changedPaths.map((path) => (
              <button key={path} type="button" className="context-chip" onClick={() => onJumpToSection(path)}>
                {path}
              </button>
            ))}
          </div>
        )}
        <MessageTime value={entry.createdAt} />
      </article>
    );
  }

  if (entry.role === "system") {
    return (
      <article className="message-strip message-system">
        <p>{entry.text}</p>
        <MessageTime value={entry.createdAt} />
      </article>
    );
  }

  return (
    <article className="message-strip message-error">
      <p>{entry.text}</p>
      <MessageTime value={entry.createdAt} />
    </article>
  );
}

function MessageTime({ value }: { value: string }) {
  return <time dateTime={value}>{formatTime(value)}</time>;
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}
