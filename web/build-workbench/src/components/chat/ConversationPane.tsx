import { useEffect, useMemo, useRef, useState } from "react";
import { workbenchCopy } from "../../copy";
import { AUTO_CONTINUE_MAX_ROUNDS } from "../../state/autoContinue";
import type { PollingState } from "../../state/turnPolling";
import type { WorkbenchSendContext } from "../../state/useWorkbench";
import type { ConversationEntry, MaterialItem, TurnView } from "../../types";
import Composer, { type ComposerContext } from "./Composer";
import MessageCard from "./MessageCard";
import TurnProgressCard from "./TurnProgressCard";

export interface ConversationPaneProps {
  entries: ConversationEntry[];
  hasMore: boolean;
  activeTurn: TurnView | null;
  polling: PollingState;
  pendingLaunchIntent?: string;
  readOnly?: boolean;
  sending?: boolean;
  focusSignal?: number;
  autoContinueEnabled?: boolean;
  autoContinueActive?: boolean;
  autoContinueRounds?: number;
  contexts: ComposerContext[];
  onContextsChange: (contexts: ComposerContext[]) => void;
  onLoadOlder: () => Promise<void> | void;
  onSendMessage: (text: string, ctx?: WorkbenchSendContext) => Promise<void> | void;
  onAutoContinueEnabledChange?: (enabled: boolean) => void;
  onPauseAutoContinue?: () => void;
  onUploadMaterial: (file: File) => Promise<MaterialItem>;
  onJumpToSection: (path: string) => void;
}

export default function ConversationPane({
  entries,
  hasMore,
  activeTurn,
  polling,
  pendingLaunchIntent = "",
  readOnly = false,
  sending = false,
  focusSignal = 0,
  autoContinueEnabled = true,
  autoContinueActive = false,
  autoContinueRounds = 0,
  contexts,
  onContextsChange,
  onLoadOlder,
  onSendMessage,
  onAutoContinueEnabledChange,
  onPauseAutoContinue,
  onUploadMaterial,
  onJumpToSection,
}: ConversationPaneProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [autoScroll, setAutoScroll] = useState(true);
  const visibleTurn = polling.turn ?? activeTurn;
  const optionsDisabled = readOnly || Boolean(visibleTurn) || sending;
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
  }, [autoScroll, entries.length, visibleTurn?.steps.length]);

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
        {autoContinueActive && autoContinueRounds > 0 && (
          <button
            type="button"
            className="auto-continue-banner"
            onClick={onPauseAutoContinue}
            title={workbenchCopy.chat.autoContinuePause}
          >
            {workbenchCopy.chat.autoContinueBanner(autoContinueRounds, AUTO_CONTINUE_MAX_ROUNDS)}
          </button>
        )}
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
            onPickOption={(label, selectedOption) => void onSendMessage(label, { selectedOption })}
            onContinueWithheld={(message) => void onSendMessage(message)}
            onJumpToSection={onJumpToSection}
          />
        ))}
        {visibleTurn && (
          <TurnProgressCard
            polling={{ ...polling, turn: visibleTurn, done: visibleTurn.status !== "running" }}
            onRetry={() => {
              const lastAuthor = [...entries].reverse().find((entry) => entry.role === "author");
              if (lastAuthor?.role === "author") {
                void onSendMessage(lastAuthor.text);
              }
            }}
          />
        )}
      </div>
      <Composer
        initialText={initialText}
        contexts={contexts}
        onContextsChange={onContextsChange}
        disabled={optionsDisabled}
        readOnly={readOnly}
        focusSignal={focusSignal}
        autoContinueEnabled={autoContinueEnabled}
        onAutoContinueEnabledChange={onAutoContinueEnabledChange}
        onSubmit={onSendMessage}
        onUploadMaterial={onUploadMaterial}
      />
    </div>
  );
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
