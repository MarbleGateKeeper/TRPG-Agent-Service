import { FormEvent, useState } from "react";
import { Edit3, Send } from "lucide-react";
import { reviewBlockLabel, sectionLabel } from "../copy";
import type { ContentBlock, MaterialItem, ReviewBlock } from "../types";

interface CommandBarProps {
  selectedBlock?: ContentBlock;
  selectedMaterial?: MaterialItem;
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
      setError("发送失败。请刷新页面后再试一次。");
    }
  }

  return (
    <section className="command-bar panel" aria-label="创作输入栏">
      <div className="command-context">
        <Edit3 size={16} />
        <span>{selectedBlock ? sectionLabel(selectedBlock.section) : "新的创作起点"}</span>
        <span>{selectedMaterial?.title ?? "暂无选中材料"}</span>
        <span>{selectedReviewBlock ? reviewBlockLabel(selectedReviewBlock) : "暂无确认项"}</span>
      </div>
      <form onSubmit={handleSubmit}>
        <input
          value={command}
          onChange={(event) => setCommand(event.target.value)}
          disabled={disabled}
          placeholder="把想法交给创世织机，例如：写一个雪国边境的开场，或根据我上传的地图整理地点。"
        />
        <button type="submit" aria-label="发送给创世织机" disabled={disabled}>
          <Send size={17} />
        </button>
      </form>
      {isReadOnly && <p className="terminal-guidance">{readOnlyGuidance}</p>}
      {error && <p className="mutation-message error">{error}</p>}
      <div className="command-history" aria-label="最近发送的创作要求">
        {commandHistory.map((item) => (
          <p key={item}>{item}</p>
        ))}
      </div>
    </section>
  );
}
