import { Braces, ListTree } from "lucide-react";
import { useEffect, useState } from "react";

import { workbenchCopy } from "../../copy";
import DetailView from "../foundation/DetailView";
import {
  inferCardSheetFields,
  parseCardSheetObject,
  updateCardSheetField,
  type CardSheetField,
} from "./cardSheetEditorModel";

type CardSheetEditorProps = {
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
};

function fieldText(field: CardSheetField): string {
  return field.kind === "json"
    ? JSON.stringify(field.value, null, 2)
    : String(field.value ?? "");
}

export default function CardSheetEditor({ value, disabled, onChange }: CardSheetEditorProps) {
  const copy = workbenchCopy.platform.tables;
  const [mode, setMode] = useState<"structured" | "json">("structured");
  const [fieldDrafts, setFieldDrafts] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, boolean>>({});
  let sheet: Record<string, unknown> | null = null;
  try {
    sheet = parseCardSheetObject(value);
  } catch {
    sheet = null;
  }
  const fields = sheet ? inferCardSheetFields(sheet) : [];

  useEffect(() => {
    if (!sheet) return;
    setFieldDrafts(Object.fromEntries(fields.map((field) => [field.key, fieldText(field)])));
    setFieldErrors({});
  }, [value]);

  function commitField(field: CardSheetField, input: string | boolean) {
    if (!sheet) return;
    if (typeof input === "string") {
      setFieldDrafts((current) => ({ ...current, [field.key]: input }));
    }
    try {
      const next = updateCardSheetField(sheet, field.key, input, field.kind);
      setFieldErrors((current) => ({ ...current, [field.key]: false }));
      onChange(JSON.stringify(next, null, 2));
    } catch {
      setFieldErrors((current) => ({ ...current, [field.key]: true }));
    }
  }

  const provenance = sheet?.trpgProvenance;
  return (
    <div className="platform-card-sheet-editor">
      <div className="platform-segmented-control" role="group" aria-label={copy.cardEditorModeLabel}>
        <button aria-pressed={mode === "structured"} className={mode === "structured" ? "is-active" : ""} disabled={disabled || !sheet} onClick={() => setMode("structured")} type="button"><ListTree aria-hidden="true" size={16} />{copy.cardEditorStructured}</button>
        <button aria-pressed={mode === "json"} className={mode === "json" ? "is-active" : ""} disabled={disabled} onClick={() => setMode("json")} type="button"><Braces aria-hidden="true" size={16} />{copy.cardEditorJson}</button>
      </div>
      {mode === "structured" && sheet ? (
        <div className="platform-card-structured-fields">
          {fields.length ? fields.map((field) => (
            <label className="platform-field" key={field.key}>
              <span>{field.key}</span>
              {field.kind === "boolean" ? (
                <input checked={field.value === true} disabled={disabled} onChange={(event) => commitField(field, event.target.checked)} type="checkbox" />
              ) : field.kind === "json" ? (
                <textarea aria-invalid={fieldErrors[field.key] || undefined} disabled={disabled} onChange={(event) => commitField(field, event.target.value)} rows={4} value={fieldDrafts[field.key] ?? fieldText(field)} />
              ) : (
                <input aria-invalid={fieldErrors[field.key] || undefined} disabled={disabled} onChange={(event) => commitField(field, event.target.value)} type={field.kind === "number" ? "number" : "text"} value={fieldDrafts[field.key] ?? fieldText(field)} />
              )}
              {fieldErrors[field.key] ? <small className="platform-error">{copy.cardEditorFieldInvalid}</small> : null}
            </label>
          )) : <p>{copy.cardEditorNoFields}</p>}
          {provenance ? (
            <section className="platform-card-provenance-readonly">
              <h3>{copy.cardProvenanceTitle}</h3>
              <DetailView label={copy.cardProvenanceTitle} value={provenance} />
            </section>
          ) : null}
        </div>
      ) : (
        <label className="platform-field">
          <span>{copy.cardEditorJsonEscape}</span>
          <textarea aria-invalid={!sheet || undefined} disabled={disabled} onChange={(event) => onChange(event.target.value)} rows={14} value={value} />
          {!sheet ? <small className="platform-error">{copy.invalidJson}</small> : null}
        </label>
      )}
    </div>
  );
}
