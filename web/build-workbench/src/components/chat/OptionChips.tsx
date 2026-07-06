import { workbenchCopy } from "../../copy";
import type { AuthorOption } from "../../types";

export interface OptionChipsProps {
  options: AuthorOption[];
  disabled?: boolean;
  onPick: (label: string) => void;
}

export default function OptionChips({ options, disabled = false, onPick }: OptionChipsProps) {
  if (options.length === 0) {
    return null;
  }

  return (
    <div className="option-chips">
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          className="option-chip"
          disabled={disabled}
          title={workbenchCopy.chat.optionTitle(option.hint)}
          onClick={() => onPick(option.label)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
