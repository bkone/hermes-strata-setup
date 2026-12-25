import React, { useState } from "react";
import { login, ApiError } from "../api.js";
import { navigate } from "../App.jsx";

export default function Login() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
      navigate("/");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wrap">
      <div className="card login-card">
        <h1>Forge</h1>
        <p className="muted">Self-hosted CI/CD orchestration — sign in</p>
        {error && <div className="error-box">{error}</div>}
        <form onSubmit={onSubmit}>
          <input type="text" placeholder="Username" value={username}
                 onChange={(e) => setUsername(e.target.value)} autoFocus />
          <input type="password" placeholder="Password" value={password}
                 onChange={(e) => setPassword(e.target.value)} />
          <button className="primary" type="submit" disabled={busy || !username}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </div>
    </div>
  );
}