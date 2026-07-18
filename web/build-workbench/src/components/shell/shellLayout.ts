export type MobilePane = "chat" | "workspace";

export function switchMobilePane(value: string): MobilePane {
  return value === "workspace" ? "workspace" : "chat";
}
