export type ShellLayoutMode = "desktop" | "compact" | "mobile";
export type MobilePane = "chat" | "workspace";

export interface ShellLayout {
  mode: ShellLayoutMode;
  showBottomTabs: boolean;
}

export function resolveShellLayout(width: number): ShellLayout {
  if (width < 900) {
    return { mode: "mobile", showBottomTabs: true };
  }
  if (width <= 1180) {
    return { mode: "compact", showBottomTabs: false };
  }
  return { mode: "desktop", showBottomTabs: false };
}

export function switchMobilePane(value: string): MobilePane {
  return value === "workspace" ? "workspace" : "chat";
}
