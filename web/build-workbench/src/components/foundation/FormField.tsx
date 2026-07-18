import { cloneElement, useId, type ReactElement, type ReactNode } from "react";

import { mergeDescriptionIds } from "./formFieldModel.ts";

type FieldControlProps = {
  id?: string;
  disabled?: boolean;
  required?: boolean;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean;
};

export interface FormFieldProps {
  label: ReactNode;
  children: ReactElement<FieldControlProps>;
  id?: string;
  hint?: ReactNode;
  error?: ReactNode;
  required?: boolean;
  disabled?: boolean;
  className?: string;
}

export default function FormField({
  label,
  children,
  id,
  hint,
  error,
  required = false,
  disabled = false,
  className = "",
}: FormFieldProps) {
  const generatedId = useId();
  const controlId = children.props.id ?? id ?? `field-${generatedId}`;
  const hintId = hint ? `${controlId}-hint` : undefined;
  const errorId = error ? `${controlId}-error` : undefined;
  const describedBy = mergeDescriptionIds(children.props["aria-describedby"], hintId, errorId);
  const control = cloneElement(children, {
    id: controlId,
    disabled: disabled || children.props.disabled,
    required: required || children.props.required,
    "aria-describedby": describedBy,
    "aria-invalid": Boolean(error) || children.props["aria-invalid"],
  });

  return (
    <div className={`form-field${className ? ` ${className}` : ""}`}>
      <label htmlFor={controlId}>
        {label}
        {required ? <span aria-hidden="true">*</span> : null}
      </label>
      {control}
      {hint ? <p className="form-field-hint" id={hintId}>{hint}</p> : null}
      {error ? <p className="form-field-error" id={errorId} role="alert">{error}</p> : null}
    </div>
  );
}
