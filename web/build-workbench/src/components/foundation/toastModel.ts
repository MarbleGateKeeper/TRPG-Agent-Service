export type ToastTone = "success" | "error" | "info";

export interface ToastItem {
  id: string;
  message: string;
  tone: ToastTone;
}

export function addToast(current: ToastItem[], next: ToastItem, limit = 4): ToastItem[] {
  return [...current, next].slice(-Math.max(1, limit));
}

export function dismissToast(current: ToastItem[], id: string): ToastItem[] {
  return current.filter((toast) => toast.id !== id);
}

export function clearToasts(_current: ToastItem[]): ToastItem[] {
  return [];
}
