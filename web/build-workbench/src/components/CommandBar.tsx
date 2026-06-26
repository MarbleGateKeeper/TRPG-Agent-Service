import { FormEvent, useState } from "react";
import { Edit3, Send } from "lucide-react";
import type { ContentBlock, MaterialItem, ReviewBlock } from "../types";

interface CommandBarProps {
  selectedBlock: ContentBlock;
  selectedMaterial: MaterialItem;
  selectedReviewBlock?: ReviewBlock;
  commandHistory: string[];
  onSubmit: (command: string) => void;
}

export default function CommandBar({
  selectedBlock,
  selectedMaterial,
  selectedReviewBlock,
  commandHistory,
  onSubmit,
}: CommandBarProps) {
  const [command, setCommand] = useState("");

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = command.trim();
    if (!trimmed) {
      return;
    }
    onSubmit(trimmed);
    setCommand("");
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
          placeholder="Ask the loom to revise a layer, bind a material, or resolve a review gate"
        />
        <button type="submit" aria-label="Send command">
          <Send size={17} />
        </button>
      </form>
      <div className="command-history" aria-label="Recent commands">
        {commandHistory.map((item) => (
          <p key={item}>{item}</p>
        ))}
      </div>
    </section>
  );
}
