import type { ReactNode } from "react";
import { useLocation } from "react-router-dom";

import { ConfirmationProvider } from "./ConfirmationProvider.tsx";
import { ToastProvider } from "./ToastProvider.tsx";

export default function InteractionProviders({ children }: { children: ReactNode }) {
  const location = useLocation();
  return (
    <ToastProvider>
      <ConfirmationProvider scopeKey={location.key}>{children}</ConfirmationProvider>
    </ToastProvider>
  );
}
