import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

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
const copySource = readFileSync(new URL("../../copy.ts", import.meta.url), "utf8");

test("platform auth client exposes cookie-backed account operations", () => {
  assert.match(authSource, /export async function login/);
  assert.match(authSource, /export async function me/);
  assert.match(authSource, /export async function changePassword/);
  assert.match(authSource, /export async function logout/);
  assert.match(authSource, /credentials:\s*"include"/);
});

test("LoginPage submits through platformAuth and renders copy-driven failure state", () => {
  assert.match(loginSource, /platformAuth\.login/);
  assert.match(loginSource, /workbenchCopy\.platform/);
  assert.match(loginSource, /loginFailed/);
  assert.doesNotMatch(loginSource, /[\u3400-\u9fff]/u);
});

test("AccountPage renders password change form and conditional first-login notice", () => {
  assert.match(accountSource, /platformAuth\.changePassword/);
  assert.match(accountSource, /currentPassword/);
  assert.match(accountSource, /newPassword/);
  assert.match(accountSource, /account\.mustChangePassword\s*\?/);
  assert.match(accountSource, /mustChangePasswordNotice/);
  assert.match(accountSource, /workbenchCopy\.platform/);
  assert.doesNotMatch(accountSource, /[\u3400-\u9fff]/u);
});

test("App routes platform paths through the platform auth surface", () => {
  assert.match(appSource, /pathname\.startsWith\("\/platform"\)/);
  assert.match(appSource, /<LoginPage/);
  assert.match(appSource, /<AccountPage/);
  assert.match(appSource, /platformAuth\.me/);
});

test("platform user-facing copy is centralized", () => {
  assert.match(copySource, /platform:\s*\{/);
  for (const key of [
    "loginTitle",
    "usernameLabel",
    "passwordLabel",
    "loginFailed",
    "mustChangePasswordNotice",
    "changePasswordTitle",
    "logout",
  ]) {
    assert.match(copySource, new RegExp(`${key}:`));
  }
});
