import { CheckCircle2, Info, X, XCircle } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { workbenchCopy } from "../../copy.ts";
import { addToast, dismissToast, type ToastItem, type ToastTone } from "./toastModel.ts";

interface ToastOptions {
  message: string;
  tone?: ToastTone;
  durationMs?: number;
}

type ToastContextValue = {
  showToast: (options: ToastOptions) => string;
  dismissToast: (id: string) => void;
};

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(0);
  const timersRef = useRef(new Map<string, ReturnType<typeof setTimeout>>());

  const removeToast = useCallback((id: string) => {
    const timer = timersRef.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((current) => dismissToast(current, id));
  }, []);

  const showToast = useCallback((options: ToastOptions) => {
    const id = `toast-${++nextIdRef.current}`;
    setToasts((current) => addToast(current, {
      id,
      message: options.message,
      tone: options.tone ?? "info",
    }));
    const timer = setTimeout(() => removeToast(id), options.durationMs ?? 5000);
    timersRef.current.set(id, timer);
    return id;
  }, [removeToast]);

  useEffect(() => () => {
    for (const timer of timersRef.current.values()) {
      clearTimeout(timer);
    }
    timersRef.current.clear();
  }, []);

  return (
    <ToastContext.Provider value={{ showToast, dismissToast: removeToast }}>
      {children}
      <section
        className="toast-region"
        role="region"
        aria-label={workbenchCopy.interactions.toastRegion}
        aria-live="polite"
      >
        {toasts.map((toast) => {
          const Icon = toast.tone === "success" ? CheckCircle2 : toast.tone === "error" ? XCircle : Info;
          return (
            <article className={`toast-item is-${toast.tone}`} key={toast.id}>
              <Icon aria-hidden="true" size={18} />
              <p>{toast.message}</p>
              <button
                type="button"
                aria-label={workbenchCopy.interactions.toastClose}
                onClick={() => removeToast(toast.id)}
              >
                <X aria-hidden="true" size={16} />
              </button>
            </article>
          );
        })}
      </section>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error("useToast must be used within ToastProvider");
  }
  return context;
}
