import { workbenchCopy } from "../../copy";
import type { AuthorOption } from "../../types";

export interface OptionChipsProps {
  options: AuthorOption[];
  sourceTurnId: string;
  disabled?: boolean;
  onPick: (option: AuthorOption, sourceTurnId: string) => void;
}

export default function OptionChips({ options, sourceTurnId, disabled = false, onPick }: OptionChipsProps) {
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
          onClick={() => onPick(option, sourceTurnId)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
