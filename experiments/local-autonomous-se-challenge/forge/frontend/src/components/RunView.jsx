import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiFetch, wsUrl } from "../api.js";
import { navigate } from "../App.jsx";
import DagGraph from "./DagGraph.jsx";

const TERMINAL = ["succeeded", "failed", "cancelled"];
const MAX_LOG_LINES = 3000;

// Minimal client-side DAG extraction from pipeline YAML (visualization only).
export function parseDagFromYaml(yamlText) {
  const tasks = [];
  let current = null;
  let inTasks = false;
  for (const line of yamlText.split("\n")) {
    if (/^\s*tasks\s*:/.test(line)) { inTasks = true; continue; }
    if (!inTasks) continue;
    if (/^\S/.test(line)) { inTasks = false; continue; } // dedented out
    const keyMatch = line.match(/-\s*key\s*:\s*([A-Za-z0-9_-]+)/);
    if (keyMatch) {
      current = { key: keyMatch[1], needs: [] };
      tasks.push(current);
      continue;
    }
    const needsInline = line.match(/needs\s*:\s*\[([^\]]*)\]/);
    if (needsInline && current) {
      current.needs = needsInline[1].split(",").map((s) => s.trim().replace(/^['"]|['"]$/g, "")).filter(Boolean);
      continue;
    }
    const needsItem = line.match(/^\s+-\s+([A-Za-z0-9_-]+)\s*$/);
    if (needsItem && current) current.needs.push(needsItem[1]);
  }
  return tasks;
}

export default function RunView({ runId }) {
  const [run, setRun] = useState(null);
  const [pipelineYaml, setPipelineYaml] = useState(null);
  const [logs, setLogs] = useState([]);
  const [taskFilter, setTaskFilter] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const wsRef = useRef(null);

  const terminal = run && TERMINAL.includes(run.status);

  // --- run state polling ---
  useEffect(() => {
    let timer = null;
    (async () => {
      try {
        const r = await apiFetch(`/api/v1/runs/${runId}`);
        setRun(r);
        const p = await apiFetch(`/api/v1/pipelines/${r.pipeline_id}`);
        setPipelineYaml(p.yaml_def);
        setError(null);
        if (!TERMINAL.includes(r.status)) {
          timer = setInterval(async () => {
            try {
              const fresh = await apiFetch(`/api/v1/runs/${runId}`);
              setRun(fresh);
              if (TERMINAL.includes(fresh.status)) clearInterval(timer);
            } catch { /* keep last known state */ }
          }, 2000);
        }
      } catch (err) {
        setError(err.message);
      }
    })();
    return () => clearInterval(timer);
  }, [runId]);

  // --- live logs over WebSocket ---
  useEffect(() => {
    let ws = null;
    let reconnect = null;
    let closed = false;

    function connect() {
      if (closed) return;
      ws = new WebSocket(wsUrl(runId));
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "snapshot") {
            setLogs(msg.events.slice(-MAX_LOG_LINES));
          } else if (msg.type === "log") {
            setLogs((prev) => {
              const next = prev.concat(msg);
              return next.length > MAX_LOG_LINES ? next.slice(-MAX_LOG_LINES) : next;
            });
          } else if (msg.type === "resync") {
            apiFetch(`/api/v1/runs/${runId}/logs?limit=2000`).then((rows) => setLogs(rows));
          }
        } catch { /* ignore malformed frame */ }
      };
      ws.onclose = () => {
        if (!closed && run && !TERMINAL.includes(run.status)) {
          reconnect = setTimeout(connect, 3000);
        }
      };
    }
    connect();
    return () => {
      closed = true;
      clearTimeout(reconnect);
      if (ws && ws.readyState <= 1) ws.close();
    };
  }, [runId, terminal]); // eslint-disable-line

  const tasks = useMemo(() => (pipelineYaml ? parseDagFromYaml(pipelineYaml) : []), [pipelineYaml]);
  const statuses = useMemo(() => {
    const out = {};
    (run && run.task_runs ? run.task_runs : []).forEach((t) => {
      // latest attempt wins for display status
      out[t.task_key] = t.status;
    });
    return out;
  }, [run]);

  const visibleLogs = useMemo(
    () => (taskFilter ? logs.filter((l) => l.task_key === taskFilter) : logs),
    [logs, taskFilter]
  );

  async function act(fn) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  if (error && !run) return <div className="error-box">{error}</div>;

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <h3>
          Run #{runId}{" "}
          {run && <span className={`badge ${run.status}`}>{run.status}</span>}
        </h3>
        <div className="row">
          {run && !TERMINAL.includes(run.status) && (
            <button className="danger" onClick={() => act(() => apiFetch(`/api/v1/runs/${runId}/cancel`, { method: "POST" }))} disabled={busy}>
              Cancel
            </button>
          )}
          {run && ["failed", "cancelled"].includes(run.status) && (
            <button className="primary" onClick={() => act(async () => {
              await apiFetch(`/api/v1/runs/${runId}/resume`, { method: "POST" });
              const fresh = await apiFetch(`/api/v1/runs/${runId}`);
              setRun(fresh);
            })} disabled={busy}>
              Resume from checkpoint
            </button>
          )}
          <button onClick={() => act(() => apiFetch(`/api/v1/runs/${runId}/scan`, { method: "POST" }))} disabled={busy}>
            Scan this run's workspace
          </button>
          {run && run.error && <span className="muted">{run.error}</span>}
        </div>
      </div>

      <div className="card">
        <h3>Pipeline DAG</h3>
        {tasks.length > 0 ? <DagGraph tasks={tasks} statuses={statuses} /> : <p className="muted">Loading…</p>}
      </div>

      <div className="card">
        <h3>Task attempts</h3>
        <table className="grid">
          <thead><tr><th>Task</th><th>Attempt</th><th>Status</th><th>Exit</th><th>Duration</th><th>Error</th></tr></thead>
          <tbody>
            {(run && run.task_runs ? run.task_runs : []).map((t) => (
              <tr key={t.id}>
                <td>{t.task_key}</td>
                <td>#{t.attempt}</td>
                <td><span className={`badge ${t.status}`}>{t.status}</span></td>
                <td>{t.exit_code ?? "—"}</td>
                <td>{t.duration_s != null ? `${t.duration_s}s` : "—"}</td>
                <td className="muted">{t.error || ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h3>
          Logs
          <select value={taskFilter} onChange={(e) => setTaskFilter(e.target.value)}
                  style={{ marginLeft: 10, fontSize: 12 }}>
            <option value="">all tasks</option>
            {[...new Set(logs.map((l) => l.task_key))].map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
        </h3>
        <div className="logview">
          {visibleLogs.map((l, i) => (
            <div key={i} className={`line-${l.stream}`}>
              <span className="muted">[{l.task_key}]</span> {l.text}
            </div>
          ))}
          {visibleLogs.length === 0 && <span className="muted">Waiting for output…</span>}
        </div>
      </div>
    </div>
  );
}