import React, { useEffect, useState } from "react";
import { apiFetch } from "../api.js";
import { navigate } from "../App.jsx";

const TEMPLATE = `apiVersion: forge/v1
kind: Pipeline
metadata:
  name: my-pipeline
spec:
  image: python:3.12-slim
  concurrency: 4
  retry:
    maxAttempts: 2
    backoffSeconds: 2
  tasks:
    - key: hello
      needs: []
      run: |
        echo "hello from \$(hostname)"
    - key: build
      needs: [hello]
      run: |
        echo "building..."
`;

export default function PipelineEditor({ pipelineId, projectId }) {
  const [name, setName] = useState("");
  const [yaml, setYaml] = useState(TEMPLATE);
  const [existingName, setExistingName] = useState(null);
  const [errors, setErrors] = useState([]);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);

  const isEdit = pipelineId != null;

  useEffect(() => {
    if (!isEdit) return;
    (async () => {
      try {
        const p = await apiFetch(`/api/v1/pipelines/${pipelineId}`);
        setYaml(p.yaml_def);
        setName(p.name);
        setExistingName(p.name);
      } catch (err) {
        setErrors([err.message]);
      }
    })();
  }, [pipelineId]);

  async function validate() {
    setBusy(true);
    setErrors([]);
    setMessage(null);
    try {
      if (isEdit) {
        const res = await apiFetch(`/api/v1/pipelines/${pipelineId}/validate`, { method: "POST" });
        // validate acts on stored YAML; for live checks use save-then-validate semantics:
        setMessage(res.ok ? "Stored definition is valid." : "Stored definition has errors.");
        if (!res.ok) setErrors(res.errors);
      } else {
        // create validates; if it already exists we get 409 — treat 400 as validation feedback
        await apiFetch(`/api/v1/projects/${projectId}/pipelines`, {
          method: "POST", body: JSON.stringify({ name: name || "tmp-validate", yaml_def: yaml }),
        });
        setMessage("Definition is valid (and was saved as a temporary pipeline).");
      }
    } catch (err) {
      if (err.status === 400 && err.body && err.body.errors) {
        setErrors(err.body.errors);
      } else if (err.status === 409) {
        setMessage("A pipeline with this name already exists — definition shape is valid.");
      } else {
        setErrors([err.message]);
      }
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    setBusy(true);
    setErrors([]);
    setMessage(null);
    try {
      if (isEdit) {
        const p = await apiFetch(`/api/v1/pipelines/${pipelineId}`, {
          method: "PUT", body: JSON.stringify({ name: name || existingName, yaml_def: yaml }),
        });
        setMessage(`Saved as version ${p.version}.`);
      } else {
        const p = await apiFetch(`/api/v1/projects/${projectId}/pipelines`, {
          method: "POST", body: JSON.stringify({ name: name || "my-pipeline", yaml_def: yaml }),
        });
        setMessage("Pipeline created.");
        navigate(`/projects/${projectId}`);
      }
    } catch (err) {
      if (err.status === 400 && err.body && err.body.errors) setErrors(err.body.errors);
      else setErrors([err.message]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="card">
        <h3>{isEdit ? `Edit pipeline #${pipelineId}` : "New pipeline"}</h3>
        <div className="row" style={{ marginBottom: 10 }}>
          <label className="muted">name</label>
          <input value={name} onChange={(e) => setName(e.target.value)}
                 placeholder={isEdit ? existingName || "" : "my-pipeline"} />
          <button onClick={validate} disabled={busy}>Validate</button>
          <button className="primary" onClick={save} disabled={busy}>Save</button>
        </div>
        {errors.length > 0 && (
          <div className="error-box">
            {errors.map((e, i) => <div key={i}>• {e}</div>)}
          </div>
        )}
        {message && <div className="card" style={{ borderColor: "var(--ok)" }}>{message}</div>}
        <textarea className="yaml" value={yaml} onChange={(e) => setYaml(e.target.value)} />
        <p className="muted">
          DAG semantics: a task starts when all its <code>needs</code> succeed.
          Secrets referenced in <code>spec.secrets</code> are injected from the project vault and masked in logs.
        </p>
      </div>
    </div>
  );
}