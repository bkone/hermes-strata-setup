import React, { useEffect, useState } from "react";
import { apiFetch } from "../api.js";
import { navigate } from "../App.jsx";

export default function ProjectView({ projectId }) {
  const [project, setProject] = useState(null);
  const [pipelines, setPipelines] = useState([]);
  const [runs, setRuns] = useState([]);
  const [error, setError] = useState(null);

  async function load() {
    try {
      const p = await apiFetch(`/api/v1/projects/${projectId}`);
      const pls = await apiFetch(`/api/v1/projects/${projectId}/pipelines`);
      const rs = await apiFetch(`/api/v1/runs?project_id=${projectId}&limit=25`);
      setProject(p); setPipelines(pls); setRuns(rs); setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  useEffect(() => { load(); }, [projectId]);

  async function triggerRun(pipelineId) {
    try {
      const run = await apiFetch(`/api/v1/pipelines/${pipelineId}/runs`, {
        method: "POST", body: JSON.stringify({ trigger: "manual" }),
      });
      navigate(`/runs/${run.id}`);
    } catch (err) {
      setError(err.message);
    }
  }

  async function scan() {
    try {
      const report = await apiFetch(`/api/v1/projects/${projectId}/scan`, { method: "POST" });
      setError(null);
      alert(`Scan done: ${report.component_count} SBOM components, findings: ${JSON.stringify(report.finding_counts)}`);
    } catch (err) {
      setError(err.message);
    }
  }

  if (error && !project) return <div className="error-box">{error}</div>;

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <h3>{project ? project.name : "Loading…"} <span className="muted">#{projectId}</span></h3>
        <div className="row">
          <a href={`#/pipelines/new/${projectId}`}>New pipeline</a>
          <a href="#/secrets">Secrets</a>
          <button onClick={scan}>Run scan + SBOM</button>
        </div>
      </div>
      <div className="card">
        <h3>Pipelines</h3>
        <table className="grid">
          <thead><tr><th>ID</th><th>Name</th><th>Version</th><th>Updated</th><th></th></tr></thead>
          <tbody>
            {pipelines.map((p) => (
              <tr key={p.id}>
                <td>{p.id}</td>
                <td>{p.name}</td>
                <td>v{p.version}</td>
                <td className="muted">{p.updated_at.replace("T", " ").slice(0, 19)}</td>
                <td>
                  <a href={`#/pipelines/${p.id}`}>edit</a>{" · "}
                  <button onClick={() => triggerRun(p.id)}>trigger run</button>
                </td>
              </tr>
            ))}
            {pipelines.length === 0 && <tr><td colSpan="5" className="muted">No pipelines. <a href={`#/pipelines/new/${projectId}`}>Create one</a>.</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="card">
        <h3>Runs</h3>
        <table className="grid">
          <thead><tr><th>Run</th><th>Status</th><th>Tasks</th><th></th></tr></thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td>#{r.id}</td>
                <td><span className={`badge ${r.status}`}>{r.status}</span></td>
                <td className="muted">{r.task_runs.length} task records</td>
                <td><a href={`#/runs/${r.id}`}>view</a></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}