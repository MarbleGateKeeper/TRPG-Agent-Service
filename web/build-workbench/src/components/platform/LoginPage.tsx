import { useState, type FormEvent } from "react";
import { KeyRound, LogIn } from "lucide-react";

import { platformAuth, type PlatformAccount } from "../../api/platformAuth";
import { workbenchCopy } from "../../copy";

type LoginPageProps = {
  onAuthenticated: (account: PlatformAccount) => void;
};

export default function LoginPage({ onAuthenticated }: LoginPageProps) {
  const copy = workbenchCopy.platform;
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(false);
    try {
      onAuthenticated(await platformAuth.login(username.trim(), password));
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="platform-page">
      <section className="platform-card" aria-labelledby="platform-login-title">
        <span className="platform-icon" aria-hidden="true">
          <KeyRound size={24} />
        </span>
        <header className="platform-card-header">
          <p>{copy.eyebrow}</p>
          <h1 id="platform-login-title">{copy.loginTitle}</h1>
          <span>{copy.loginBody}</span>
        </header>
        <form className="platform-form" onSubmit={submit}>
          <label className="platform-field">
            <span>{copy.usernameLabel}</span>
            <input
              autoComplete="username"
              inputMode="numeric"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              required
            />
          </label>
          <label className="platform-field">
            <span>{copy.passwordLabel}</span>
            <input
              autoComplete="current-password"
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </label>
          {error ? <p className="platform-error" role="alert">{copy.loginFailed}</p> : null}
          <button className="platform-primary-button" disabled={busy} type="submit">
            <LogIn aria-hidden="true" size={18} />
            {busy ? copy.loginBusy : copy.loginAction}
          </button>
        </form>
      </section>
    </main>
  );
}
