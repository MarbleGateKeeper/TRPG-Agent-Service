import { useState, type FormEvent } from "react";
import { KeyRound, LogOut, ShieldCheck, UserRound } from "lucide-react";

import { platformAuth, type PlatformAccount } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";

type AccountPageProps = {
  account: PlatformAccount;
  onAccountChange: (account: PlatformAccount) => void;
  onLoggedOut: () => void;
};

export default function AccountPage({
  account,
  onAccountChange,
  onLoggedOut,
}: AccountPageProps) {
  const copy = workbenchCopy.platform;
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [success, setSuccess] = useState(false);
  const [error, setError] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setSuccess(false);
    setError(false);
    try {
      const updated = await platformAuth.changePassword(currentPassword, newPassword);
      onAccountChange(updated);
      setCurrentPassword("");
      setNewPassword("");
      setSuccess(true);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    setError(false);
    try {
      await platformAuth.logout();
      onLoggedOut();
    } catch {
      setError(true);
      setBusy(false);
    }
  }

  return (
    <main className="platform-page">
      <section className="platform-card" aria-labelledby="platform-account-title">
        <span className="platform-icon" aria-hidden="true">
          <UserRound size={24} />
        </span>
        <header className="platform-card-header">
          <p>{copy.eyebrow}</p>
          <h1 id="platform-account-title">{copy.accountTitle(account.qqUserId)}</h1>
          <div className="platform-badges">
            {account.isAdmin ? <span><ShieldCheck size={15} />{copy.adminBadge}</span> : null}
            <span>{account.canCreate ? copy.creatorEnabled : copy.creatorDisabled}</span>
          </div>
        </header>
        {account.mustChangePassword ? (
          <p className="platform-notice" role="status">{copy.mustChangePasswordNotice}</p>
        ) : null}
        <form className="platform-form" onSubmit={submit}>
          <h2>{copy.changePasswordTitle}</h2>
          <label className="platform-field">
            <span>{copy.currentPasswordLabel}</span>
            <input
              autoComplete="current-password"
              type="password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
              required
            />
          </label>
          <label className="platform-field">
            <span>{copy.newPasswordLabel}</span>
            <input
              autoComplete="new-password"
              minLength={10}
              type="password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              required
            />
          </label>
          {success ? <p className="platform-success" role="status">{copy.changePasswordSuccess}</p> : null}
          {error ? <p className="platform-error" role="alert">{copy.changePasswordFailed}</p> : null}
          <div className="platform-actions">
            <button className="platform-primary-button" disabled={busy} type="submit">
              <KeyRound aria-hidden="true" size={18} />
              {busy ? copy.changePasswordBusy : copy.changePasswordAction}
            </button>
            <button className="platform-secondary-button" disabled={busy} onClick={logout} type="button">
              <LogOut aria-hidden="true" size={18} />
              {copy.logout}
            </button>
          </div>
        </form>
      </section>
    </main>
  );
}
