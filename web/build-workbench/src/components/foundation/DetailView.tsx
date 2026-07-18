import { workbenchCopy } from "../../copy.ts";
import { normalizeDetailValue, type DetailNode } from "./detailViewModel.ts";

export interface DetailViewProps {
  value: unknown;
  label?: string;
  className?: string;
}

function DetailValue({ node }: { node: DetailNode }) {
  const copy = workbenchCopy.interactions;
  switch (node.kind) {
    case "object":
      return node.empty ? <span className="detail-empty">{copy.detailEmptyObject}</span> : (
        <dl className="detail-object">
          {node.children.map((child) => (
            <div key={String(child.key)}>
              <dt>{String(child.key)}</dt>
              <dd><DetailValue node={child} /></dd>
            </div>
          ))}
        </dl>
      );
    case "array":
      return node.empty ? <span className="detail-empty">{copy.detailEmptyArray}</span> : (
        <ol className="detail-array">
          {node.children.map((child, index) => <li key={index}><DetailValue node={child} /></li>)}
        </ol>
      );
    case "null":
      return <span className="detail-null">{copy.detailNull}</span>;
    case "boolean":
      return <span className={`detail-boolean is-${node.value ? "true" : "false"}`}>
        {node.value ? copy.detailTrue : copy.detailFalse}
      </span>;
    case "number":
      return <span className="detail-number">{node.value}</span>;
    case "string":
      return <span className="detail-string">{node.value}</span>;
    case "guard":
      return <span className="detail-guard">
        {node.guard === "cycle" ? copy.detailCycleGuard : copy.detailDepthGuard}
      </span>;
  }
}

export default function DetailView({ value, label, className = "" }: DetailViewProps) {
  const root = normalizeDetailValue(value);
  return (
    <section className={`detail-view${className ? ` ${className}` : ""}`} aria-label={label}>
      <DetailValue node={root} />
    </section>
  );
}
