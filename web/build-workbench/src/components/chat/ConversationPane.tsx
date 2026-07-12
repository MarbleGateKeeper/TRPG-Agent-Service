import { useEffect, useMemo, useRef, useState } from "react";
import { workbenchCopy } from "../../copy";
import type { PollingState } from "../../state/turnPolling";
import type { WorkbenchSendContext } from "../../state/useWorkbench";
import type { AttentionItem, ConversationEntry, MaterialItem, TaskView } from "../../types";
import Composer, { type ComposerContext } from "./Composer";
import MessageCard from "./MessageCard";
import PendingDecisionsBlock from "./PendingDecisionsBlock";
import TurnProgressCard from "./TurnProgressCard";

export interface ConversationPaneProps {
  entries: ConversationEntry[];
  hasMore: boolean;
  activeTask: TaskView | null;
  attentionItems: AttentionItem[];
  answeredAttention: ReadonlySet<string>;
  polling: PollingState;
  pendingLaunchIntent?: string;
  readOnly?: boolean;
  sending?: boolean;
  focusSignal?: number;
  contexts: ComposerContext[];
  onContextsChange: (contexts: ComposerContext[]) => void;
  onLoadOlder: () => Promise<void> | void;
  onSendMessage: (text: string, ctx?: WorkbenchSendContext) => Promise<void> | void;
  onPauseTask: (rootTurnId: string) => Promise<void> | void;
  onAnswerAttention: (
    attentionId: string,
    request: { selectedOptionIds: string[]; customText?: string; expectedSourceHash: string },
  ) => Promise<unknown>;
  onRefreshAttention: () => Promise<unknown>;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
  onJumpToSection: (path: string) => void;
}

export default function ConversationPane({
  entries,
  hasMore,
  activeTask,
  attentionItems,
  answeredAttention,
  polling,
  pendingLaunchIntent = "",
  readOnly = false,
  sending = false,
  focusSignal = 0,
  contexts,
  onContextsChange,
  onLoadOlder,
  onSendMessage,
  onPauseTask,
  onAnswerAttention,
  onRefreshAttention,
  onUploadMaterial,
  onJumpToSection,
}: ConversationPaneProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [autoScroll, setAutoScroll] = useState(true);
  const visibleTask = taskForDisplay(polling.task, activeTask);
  const optionsDisabled = readOnly || isTaskBusy(visibleTask) || sending;
  const latestAssistantId = useMemo(() => latestAssistantWithOptions(entries), [entries]);
  const latestAssistantEntryId = useMemo(() => latestAssistant(entries), [entries]);
  const initialText = entries.length === 0 ? pendingLaunchIntent : "";

  useEffect(() => {
    if (!autoScroll) {
      return;
    }
    const scroller = scrollRef.current;
    if (scroller) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }, [answeredAttention.size, attentionItems.length, autoScroll, entries.length, visibleTask?.steps.length]);

  return (
    <div className="conversation-pane">
      <div
        ref={scrollRef}
        className="conversation-scroll"
        onScroll={(event) => {
          const target = event.currentTarget;
          setAutoScroll(target.scrollHeight - target.scrollTop - target.clientHeight < scrollPauseDistance());
        }}
      >
        {hasMore && (
          <button type="button" className="load-older-button" onClick={() => void onLoadOlder()}>
            {workbenchCopy.chat.loadOlder}
          </button>
        )}
        {entries.length === 0 && (
          <article className="welcome-card">
            <p>{workbenchCopy.chat.welcome}</p>
          </article>
        )}
        {entries.map((entry) => (
          <MessageCard
            key={entry.id}
            entry={entry}
            latestAssistantId={latestAssistantId}
            latestAssistantEntryId={latestAssistantEntryId}
            optionsDisabled={optionsDisabled}
            onPickOption={(label) => void onSendMessage(label)}
            onContinueWithheld={(message) => void onSendMessage(message)}
            onJumpToSection={onJumpToSection}
          />
        ))}
        {visibleTask && (
          <TurnProgressCard
            task={visibleTask}
            polling={polling}
            onPause={onPauseTask}
            onRetry={() => {
              const lastAuthor = [...entries].reverse().find((entry) => entry.role === "author");
              if (lastAuthor?.role === "author") {
                void onSendMessage(lastAuthor.text);
              }
            }}
          />
        )}
        <PendingDecisionsBlock
          attentionItems={attentionItems}
          answeredAttention={answeredAttention}
          busy={isTaskBusy(visibleTask) || sending}
          readOnly={readOnly}
          onAnswer={onAnswerAttention}
          onRefreshAttention={onRefreshAttention}
        />
      </div>
      <Composer
        initialText={initialText}
        contexts={contexts}
        onContextsChange={onContextsChange}
        disabled={optionsDisabled}
        readOnly={readOnly}
        focusSignal={focusSignal}
        onSubmit={onSendMessage}
        onUploadMaterial={onUploadMaterial}
      />
    </div>
  );
}

function isTaskBusy(task: TaskView | null): boolean {
  return task?.status === "running" || task?.status === "pausing";
}

function taskForDisplay(polled: TaskView | null, projected: TaskView | null): TaskView | null {
  if (!polled) {
    return projected;
  }
  if (projected?.rootTurnId === polled.rootTurnId && projected.status === "pausing" && polled.status === "running") {
    return { ...polled, status: "pausing" };
  }
  return polled;
}

function latestAssistantWithOptions(entries: ConversationEntry[]): string | undefined {
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const entry = entries[index];
    if (entry.role === "assistant" && entry.authorOptions.length > 0) {
      return entry.id;
    }
  }
  return undefined;
}

function latestAssistant(entries: ConversationEntry[]): string | undefined {
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const entry = entries[index];
    if (entry.role === "assistant") {
      return entry.id;
    }
  }
  return undefined;
}

function scrollPauseDistance(): number {
  const styles = getComputedStyle(document.documentElement);
  const value = Number.parseFloat(styles.getPropertyValue("--scroll-pause-distance"));
  return Number.isFinite(value) ? value : 120;
}
