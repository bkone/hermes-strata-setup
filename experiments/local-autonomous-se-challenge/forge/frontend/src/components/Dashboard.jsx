import React, { useEffect, useState } from "react";
import { apiFetch } from "../api.js";
import { navigate } from "../App.jsx";

function StatusBadge({ status }) {
  return <span className={`badge ${status}`}>{status}</span>;
}

export default function Dashboard() {
  const [projects, setProjects] = useState([]);
  const [runs, setRuns] = useState([]);
  const [error, setError] = useState(null);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  async function load() {
    try {
      const [p, r] = await Promise.all([
        apiFetch("/api/v1/projects"),
        apiFetch("/api/v1/runs?limit=25"),
      ]);
      setProjects(p);
      setRuns(r);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  useEffect(() => { load(); }, []);

  async function createProject(e) {
    e.preventDefault();
    if (!newName.trim()) return;
    setCreating(true);
    try {
      const proj = await apiFetch("/api/v1/projects", {
        method: "POST",
        body: JSON.stringify({ name: newName.trim(), description: "" }),
      });
      setNewName("");
      navigate(`/projects/${proj.id}`);
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setCreating(false);
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <h3>New project</h3>
        <div className="row">
          <input className="grow" placeholder="Project name" value={newName}
                 onChange={(e) => setNewName(e.target.value)} />
          <button className="primary" onClick={createProject} disabled={creating || !newName.trim()}>
            Create
          </button>
        </div>
      </div>
      <div className="card">
        <h3>Projects</h3>
        <table className="grid">
          <thead><tr><th>ID</th><th>Name</th><th>Slug</th><th>Owner</th><th></th></tr></thead>
          <tbody>
            {projects.map((p) => (
              <tr key={p.id}>
                <td>{p.id}</td>
                <td>{p.name}</td>
                <td className="muted">{p.slug}</td>
                <td className="muted">user {p.owner_id}</td>
                <td><a href={`#/projects/${p.id}`}>open</a></td>
              </tr>
            ))}
            {projects.length === 0 && <tr><td colSpan="5" className="muted">No projects yet.</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="card">
        <h3>Recent runs</h3>
        <table className="grid">
          <thead><tr><th>Run</th><th>Pipeline</th><th>Status</th><th>Trigger</th><th>Started</th><th></th></tr></thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td>#{r.id}</td>
                <td>pipeline {r.pipeline_id}</td>
                <td><StatusBadge status={r.status} /></td>
                <td className="muted">{r.trigger}</td>
                <td className="muted">{r.started_at ? r.started_at.replace("T", " ").slice(0, 19) : "—"}</td>
                <td><a href={`#/runs/${r.id}`}>view</a></td>
              </tr>
            ))}
            {runs.length === 0 && <tr><td colSpan="6" className="muted">No runs yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}