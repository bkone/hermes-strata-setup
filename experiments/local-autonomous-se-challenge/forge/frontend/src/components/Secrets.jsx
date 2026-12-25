import React, { useEffect, useState } from "react";
import { apiFetch } from "../api.js";

export default function Secrets() {
  const [projects, setProjects] = useState([]);
  const [projectId, setProjectId] = useState("");
  const [secrets, setSecrets] = useState([]);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch("/api/v1/projects").then(setProjects).catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!projectId) return;
    apiFetch(`/api/v1/projects/${projectId}/secrets`)
      .then(setSecrets)
      .catch((e) => setError(e.message));
  }, [projectId]);

  async function upsert(e) {
    e.preventDefault();
    if (!projectId || !name || !value) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await apiFetch(`/api/v1/projects/${projectId}/secrets/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: JSON.stringify({ name, value }),
      });
      setValue("");
      setMessage(`Secret ${name} stored (encrypted at rest; value will not be shown again).`);
      const list = await apiFetch(`/api/v1/projects/${projectId}/secrets`);
      setSecrets(list);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <h3>Secrets vault</h3>
        <div className="row">
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">choose a project…</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name} (#{p.id})</option>)}
          </select>
        </div>
        {message && <div className="card" style={{ borderColor: "var(--ok)" }}>{message}</div>}
        <form onSubmit={upsert} className="row" style={{ marginTop: 10 }}>
          <input placeholder="NAME (UPPER_SNAKE)" value={name} onChange={(e) => setName(e.target.value.toUpperCase())} />
          <input className="grow" type="password" placeholder="value (stored encrypted, never displayed)"
                 value={value} onChange={(e) => setValue(e.target.value)} />
          <button className="primary" disabled={busy || !projectId || !name || !value}>Store</button>
        </form>
      </div>
      <div className="card">
        <h3>Stored secrets</h3>
        <table className="grid">
          <thead><tr><th>ID</th><th>Name</th><th>Created</th><th></th></tr></thead>
          <tbody>
            {secrets.map((s) => (
              <tr key={s.id}>
                <td>{s.id}</td>
                <td><code>{s.name}</code></td>
                <td className="muted">{s.created_at.replace("T", " ").slice(0, 19)}</td>
                <td>
                  <button onClick={() => apiFetch(`/api/v1/projects/${projectId}/secrets/${encodeURIComponent(s.name)}`, { method: "DELETE" })
                    .then(() => apiFetch(`/api/v1/projects/${projectId}/secrets`)).then(setSecrets)}>
                    delete
                  </button>
                </td>
              </tr>
            ))}
            {secrets.length === 0 && <tr><td colSpan="4" className="muted">No secrets for this project.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}