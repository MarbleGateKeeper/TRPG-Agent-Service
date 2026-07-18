import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { aggregateStyleSource, loadStyleGraph } from "../../styles.test-helpers.mjs";

const loginSource = readFileSync(
  new URL("./LoginPage.tsx", import.meta.url),
  "utf8",
);
const accountSource = readFileSync(
  new URL("./AccountPage.tsx", import.meta.url),
  "utf8",
);
const authSource = readFileSync(
  new URL("../../api/platformAuth.ts", import.meta.url),
  "utf8",
);
const appSource = readFileSync(new URL("../../App.tsx", import.meta.url), "utf8");
let platformRouteSource = "";
try {
  platformRouteSource = readFileSync(new URL("../../routes/PlatformRoutes.tsx", import.meta.url), "utf8");
} catch {
  // The red phase intentionally starts before the route module exists.
}
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");
const stylesSource = aggregateStyleSource(await loadStyleGraph(new URL("../../styles.css", import.meta.url)));
const viteSource = readFileSync(new URL("../../../vite.config.ts", import.meta.url), "utf8");

test("platform auth client exposes cookie-backed account operations", () => {
  assert.match(authSource, /export async function login/);
  assert.match(authSource, /export async function me/);
  assert.match(authSource, /export async function changePassword/);
  assert.match(authSource, /export async function logout/);
  assert.match(authSource, /credentials:\s*"include"/);
});

const HARDCODED_CJK = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/u;

test("LoginPage submits through platformAuth and renders copy-driven failure states", () => {
  assert.match(loginSource, /platformAuth\.login/);
  assert.match(loginSource, /workbenchCopy\.platform/);
  assert.match(loginSource, /loginFailed/);
  assert.match(loginSource, /loginBanned/);
  assert.match(loginSource, /loginUnavailable/);
  assert.match(loginSource, /PlatformAuthError/);
  assert.doesNotMatch(loginSource, HARDCODED_CJK);
});

test("AccountPage renders password change form and conditional first-login notice", () => {
  assert.match(accountSource, /platformAuth\.changePassword/);
  assert.match(accountSource, /currentPassword/);
  assert.match(accountSource, /newPassword/);
  assert.match(accountSource, /account\.mustChangePassword\s*\?/);
  assert.match(accountSource, /mustChangePasswordNotice/);
  assert.match(accountSource, /workbenchCopy\.platform/);
  assert.doesNotMatch(accountSource, HARDCODED_CJK);
});

test("AccountPage treats lost sessions as logged out instead of surfacing form errors", () => {
  assert.match(accountSource, /PlatformAuthError/);
  assert.match(accountSource, /status === 401/);
  assert.match(accountSource, /onLoggedOut\(\)/);
  assert.match(accountSource, /logoutFailed/);
});

test("platform authentication forms use the shared structured field component", () => {
  for (const source of [loginSource, accountSource]) {
    assert.match(source, /foundation\/FormField/);
    assert.match(source, /<FormField\b/);
    assert.doesNotMatch(source, /className="platform-field"/);
  }
});

test("App routes platform paths through the lazy platform auth surface", () => {
  assert.match(appSource, /createBrowserRouter/);
  assert.match(appSource, /path:\s*"\/platform\/\*"/);
  assert.match(appSource, /import\("\.\/routes\/PlatformRoutes/);
  assert.match(platformRouteSource, /<LoginPage/);
  assert.match(platformRouteSource, /<AccountPage/);
  assert.match(platformRouteSource, /platformAuth\.me/);
  assert.doesNotMatch(appSource, HARDCODED_CJK);
  assert.doesNotMatch(platformRouteSource, HARDCODED_CJK);
});

test("platform user-facing copy is centralized", () => {
  assert.match(copySource, /platform:\s*\{/);
  for (const key of [
    "loginTitle",
    "usernameLabel",
    "passwordLabel",
    "loginFailed",
    "loginBanned",
    "loginUnavailable",
    "mustChangePasswordNotice",
    "changePasswordTitle",
    "logout",
    "logoutFailed",
  ]) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
});

test("vite development server proxies platform API requests", () => {
  assert.match(viteSource, /"\/platform\/api"\s*:\s*"http:\/\/127\.0\.0\.1:8000"/);
});

test("platform works workspace and import controls shrink on mobile", () => {
  assert.match(
    stylesSource,
    /\.platform-workspace\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/s,
  );
  assert.match(
    stylesSource,
    /\.platform-import-card\s*>\s*\*\s*\{[^}]*min-width:\s*0\s*;?/s,
  );
  assert.match(
    stylesSource,
    /\.platform-field input\[type="file"\]\s*\{[^}]*width:\s*100%\s*;?[^}]*min-width:\s*0\s*;?[^}]*max-width:\s*100%\s*;?/s,
  );
});
