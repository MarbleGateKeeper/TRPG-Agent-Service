import { FormEvent, useState } from "react";
import { Edit3, Send } from "lucide-react";
import type { ContentBlock, MaterialItem, ReviewBlock } from "../types";

interface CommandBarProps {
  selectedBlock: ContentBlock;
  selectedMaterial: MaterialItem;
  selectedReviewBlock?: ReviewBlock;
  commandHistory: string[];
  onSubmit: (command: string) => Promise<void>;
  isReadOnly: boolean;
  isSubmitting: boolean;
  readOnlyGuidance: string;
}

export default function CommandBar({
  selectedBlock,
  selectedMaterial,
  selectedReviewBlock,
  commandHistory,
  onSubmit,
  isReadOnly,
  isSubmitting,
  readOnlyGuidance,
}: CommandBarProps) {
  const [command, setCommand] = useState("");
  const [error, setError] = useState("");
  const disabled = isReadOnly || isSubmitting;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) {
      return;
    }
    const trimmed = command.trim();
    if (!trimmed) {
      return;
    }

    setError("");
    try {
      await onSubmit(trimmed);
      setCommand("");
    } catch {
      setError("Command failed before it reached the build-world stage session.");
    }
  }

  return (
    <section className="command-bar panel" aria-label="Natural language command bar">
      <div className="command-context">
        <Edit3 size={16} />
        <span>{selectedBlock.id}</span>
        <span>{selectedMaterial.id}</span>
        <span>{selectedReviewBlock?.id ?? "review:none"}</span>
      </div>
      <form onSubmit={handleSubmit}>
        <input
          value={command}
          onChange={(event) => setCommand(event.target.value)}
          disabled={disabled}
          placeholder="Ask the loom to revise a layer, bind a material, or resolve a review gate"
        />
        <button type="submit" aria-label="Send command" disabled={disabled}>
          <Send size={17} />
        </button>
      </form>
      {isReadOnly && <p className="terminal-guidance">{readOnlyGuidance}</p>}
      {error && <p className="mutation-message error">{error}</p>}
      <div className="command-history" aria-label="Recent commands">
        {commandHistory.map((item) => (
          <p key={item}>{item}</p>
        ))}
      </div>
    </section>
  );
}
