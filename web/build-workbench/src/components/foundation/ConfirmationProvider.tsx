import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";

import { workbenchCopy } from "../../copy.ts";
import ConfirmDialog from "./ConfirmDialog.tsx";
import { shouldCancelPendingConfirmation } from "./confirmationScope.ts";

export interface ConfirmationOptions {
  actionLabel: string;
  title?: string;
  body?: string;
  confirmLabel?: string;
  destructive?: boolean;
}

interface ConfirmationRequest {
  options: ConfirmationOptions;
  openerRef: RefObject<HTMLElement | null>;
  resolve: (confirmed: boolean) => void;
}

type ConfirmationContextValue = {
  confirmAction: (options: ConfirmationOptions) => Promise<boolean>;
};

const ConfirmationContext = createContext<ConfirmationContextValue | null>(null);

export function ConfirmationProvider({
  children,
  scopeKey,
}: {
  children: ReactNode;
  scopeKey: string;
}) {
  const copy = workbenchCopy.interactions;
  const requestRef = useRef<ConfirmationRequest | null>(null);
  const emptyOpenerRef = useRef<HTMLElement | null>(null);
  const previousScopeKeyRef = useRef(scopeKey);
  const [request, setRequest] = useState<ConfirmationRequest | null>(null);

  const settle = useCallback((confirmed: boolean) => {
    const current = requestRef.current;
    if (!current) {
      return;
    }
    requestRef.current = null;
    setRequest(null);
    current.resolve(confirmed);
  }, []);

  const confirmAction = useCallback((options: ConfirmationOptions) => {
    const openerRef = requestRef.current?.openerRef ?? {
      current: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    };
    requestRef.current?.resolve(false);
    return new Promise<boolean>((resolve) => {
      const nextRequest = { options, openerRef, resolve };
      requestRef.current = nextRequest;
      setRequest(nextRequest);
    });
  }, []);

  useLayoutEffect(() => {
    const previousScopeKey = previousScopeKeyRef.current;
    previousScopeKeyRef.current = scopeKey;
    if (shouldCancelPendingConfirmation(
      previousScopeKey,
      scopeKey,
      requestRef.current !== null,
    )) {
      settle(false);
    }
  }, [scopeKey, settle]);

  useEffect(() => () => {
    requestRef.current?.resolve(false);
    requestRef.current = null;
  }, []);

  const cancel = useCallback(() => settle(false), [settle]);
  const confirm = useCallback(() => settle(true), [settle]);

  return (
    <ConfirmationContext.Provider value={{ confirmAction }}>
      {children}
      <ConfirmDialog
        open={request !== null}
        title={request?.options.title ?? copy.confirmTitle(request?.options.actionLabel ?? "")}
        body={request?.options.body ?? copy.confirmBody}
        confirmLabel={request?.options.confirmLabel ?? copy.confirmAction}
        cancelLabel={copy.cancelAction}
        openerRef={request?.openerRef ?? emptyOpenerRef}
        destructive={request?.options.destructive ?? true}
        onCancel={cancel}
        onConfirm={confirm}
      />
    </ConfirmationContext.Provider>
  );
}

export function useConfirmation(): ConfirmationContextValue {
  const context = useContext(ConfirmationContext);
  if (!context) {
    throw new Error("useConfirmation must be used within ConfirmationProvider");
  }
  return context;
}
