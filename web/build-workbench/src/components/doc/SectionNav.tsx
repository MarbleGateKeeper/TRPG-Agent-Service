import { productTypeLabel, workbenchCopy } from "../../copy.ts";
import type { SectionGroup } from "./documentModel.ts";

export interface SectionNavProps {
  groups: SectionGroup[];
  selectedBlockId?: string;
  onSelect: (blockId: string) => void;
}

export default function SectionNav({ groups, selectedBlockId, onSelect }: SectionNavProps) {
  const hasSections = groups.some((group) => group.sections.length > 0);
  if (!hasSections) {
    return (
      <aside className="section-nav empty">
        <p>{workbenchCopy.doc.emptyDraft}</p>
      </aside>
    );
  }

  return (
    <aside className="section-nav" aria-label={workbenchCopy.doc.tabs.document}>
      {groups.map((group) => (
        <div className="section-group" key={group.id}>
          <h3>{group.title || productTypeLabel(group.productType)}</h3>
          <div className="section-list">
            {group.sections.map((section) => (
              <button
                key={section.id}
                type="button"
                className={section.block?.id === selectedBlockId ? "is-active" : ""}
                disabled={!section.block}
                onClick={() => section.block && onSelect(section.block.id)}
              >
                <span>{section.title}</span>
                {section.reviewCount > 0 && <em aria-label={`${section.reviewCount} 项待确认`}>{section.reviewCount}</em>}
              </button>
            ))}
          </div>
        </div>
      ))}
    </aside>
  );
}
