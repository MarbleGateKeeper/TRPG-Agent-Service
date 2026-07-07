import { MessageSquare, Pencil } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { productTypeLabel, statusLabel, workbenchCopy } from "../../copy.ts";
import type { ContentBlock, ProductType, ReviewBlock, ReviewDecisionLabel, SelectedOption } from "../../types";
import {
  candidateEntriesFromBlock,
  editableReviewForSection,
  fieldBlocksFromContent,
  pendingReviewsForSection,
  sectionDisplayTitleFromBlock,
} from "./documentModel.ts";
import { selectedOptionFromCandidate } from "./decisionModel.ts";
import ReviewBadge from "./ReviewBadge.tsx";
import SectionEditBox from "./SectionEditBox.tsx";
import { useState } from "react";

export interface SectionViewProps {
  block?: ContentBlock;
  reviewBlocks: ReviewBlock[];
  busy?: boolean;
  readOnly?: boolean;
  onDiscussSection: (block: ContentBlock) => void;
  onPickCandidate: (label: string, selectedOption: SelectedOption) => void;
  onDiscussReview: (review: ReviewBlock) => void;
  onDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void> | void;
  onCreatePatch: (reviewBlockId: string, authorEditedMarkdown: string, productType?: ProductType) => Promise<void> | void;
  onEditSectionConversational: (block: ContentBlock, text: string) => Promise<void> | void;
}

export default function SectionView({
  block,
  reviewBlocks,
  busy = false,
  readOnly = false,
  onDiscussSection,
  onPickCandidate,
  onDiscussReview,
  onDecision,
  onCreatePatch,
  onEditSectionConversational,
}: SectionViewProps) {
  const [editing, setEditing] = useState(false);

  if (!block) {
    return (
      <article className="section-view empty">
        <p>{workbenchCopy.doc.emptySection}</p>
      </article>
    );
  }

  const status = String(block.validation?.status ?? "draft");
  const pendingReviews = pendingReviewsForSection(block, reviewBlocks);
  const editableReview = editableReviewForSection(block, reviewBlocks);
  const disabled = busy || readOnly;
  const { authorText, fields, backstage, structuralCollapsed } = fieldBlocksFromContent(block.content);
  const candidates = candidateEntriesFromBlock(block);
  const title = sectionDisplayTitleFromBlock(block);

  return (
    <article className="section-view">
      <header className="section-view-header">
        <div>
          <span>{productTypeLabel(block.productType)} · {title}</span>
          <h2>{title}</h2>
        </div>
        <em className={`status-chip status-${status}`}>{statusLabel(status)}</em>
      </header>

      <div className="section-actions">
        <button type="button" className="secondary-button" onClick={() => onDiscussSection(block)}>
          <MessageSquare aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.discussSection}</span>
        </button>
        <button type="button" className="secondary-button" disabled={disabled} onClick={() => setEditing((value) => !value)}>
          <Pencil aria-hidden="true" size={16} />
          <span>{workbenchCopy.doc.editSection}</span>
        </button>
      </div>

      {pendingReviews.length > 0 && (
        <div className="review-badge-list">
          {pendingReviews.map((review) => (
            <ReviewBadge
              key={review.id}
              review={review}
              busy={busy}
              readOnly={readOnly}
              onDiscuss={onDiscussReview}
              onDecision={onDecision}
            />
          ))}
        </div>
      )}

      {editing && (
        <SectionEditBox
          block={block}
          editableReview={editableReview}
          busy={busy}
          readOnly={readOnly}
          onCancel={() => setEditing(false)}
          onSubmit={(reviewBlockId, authorEditedMarkdown) =>
            onCreatePatch(reviewBlockId, authorEditedMarkdown, editableReview?.productType ?? block.productType)
          }
          onSubmitConversational={(text) => onEditSectionConversational(block, text)}
        />
      )}

      {authorText && (
        <div className="section-manuscript">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{authorText}</ReactMarkdown>
        </div>
      )}

      {candidates ? (
        <div className="candidate-zone">
          <p className="candidate-zone-hint">{workbenchCopy.doc.candidateHint}</p>
          {candidates.map((candidate) => (
            <article className="candidate-card" key={candidate.id ?? candidate.label}>
              <h3>{candidate.label}</h3>
              {candidate.pitch?.split(/\n{2,}/).map((paragraph) => (
                <p className="candidate-pitch" key={paragraph}>{paragraph}</p>
              ))}
              {candidate.fields.map((field, index) => (
                <section className="section-field" key={`${field.label}-${index}`}>
                  <h3>{field.label}</h3>
                  <p>{field.text}</p>
                </section>
              ))}
              <div className="candidate-actions">
                <button type="button" className="secondary-button" disabled={disabled}
                  onClick={() => onPickCandidate(candidate.label, selectedOptionFromCandidate(block, candidate))}>
                  {workbenchCopy.doc.pickCandidate}
                </button>
                <button type="button" className="secondary-button" disabled={disabled} onClick={() => onDiscussSection(block)}>
                  {workbenchCopy.doc.reviewDiscuss}
                </button>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <>
          {structuralCollapsed && fields.length > 0 ? (
            <details className="backstage-fields structural-fields">
              <summary>{workbenchCopy.doc.structuralSummary}</summary>
              {fields.map((field, index) => (
                <section className="section-field" key={`structural-${field.label}-${index}`}>
                  <h3>{field.label}</h3>
                  {field.text.split(/\n{2,}/).map((paragraph) => (
                    <p key={paragraph}>{paragraph}</p>
                  ))}
                </section>
              ))}
            </details>
          ) : (
            <div className="section-fields">
              {fields.map((field, index) => (
                <section className="section-field" key={`${field.label}-${index}`}>
                  <h3>{field.label}</h3>
                  {field.text.split(/\n{2,}/).map((paragraph) => (
                    <p key={paragraph}>{paragraph}</p>
                  ))}
                </section>
              ))}
            </div>
          )}

          {backstage.length > 0 && (
            <details className="backstage-fields">
              <summary>{workbenchCopy.doc.backstageSummary}</summary>
              {backstage.map((field, index) => (
                <section className="section-field" key={`backstage-${field.label}-${index}`}>
                  <h3>{field.label}</h3>
                  {field.text.split(/\n{2,}/).map((paragraph) => (
                    <p key={paragraph}>{paragraph}</p>
                  ))}
                </section>
              ))}
            </details>
          )}
        </>
      )}
    </article>
  );
}
