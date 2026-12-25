import React, { useEffect, useState } from "react";
import { apiFetch } from "../api.js";

export default function Users() {
  const [users, setUsers] = useState([]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("developer");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setUsers(await apiFetch("/api/v1/users"));
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  useEffect(() => { load(); }, []);

  async function create(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await apiFetch("/api/v1/users", {
        method: "POST",
        body: JSON.stringify({ username, password, role }),
      });
      setUsername(""); setPassword(""); setRole("developer");
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function patch(id, changes) {
    try {
      await apiFetch(`/api/v1/users/${id}`, { method: "PATCH", body: JSON.stringify(changes) });
      await load();
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <h3>Create user</h3>
        <form onSubmit={create} className="row">
          <input placeholder="username" value={username} onChange={(e) => setUsername(e.target.value)} />
          <input type="password" placeholder="password (min 10 chars)" value={password}
                 onChange={(e) => setPassword(e.target.value)} />
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            <option value="admin">admin</option>
            <option value="developer">developer</option>
            <option value="viewer">viewer</option>
          </select>
          <button className="primary" disabled={busy || username.length < 3 || password.length < 10}>Create</button>
        </form>
      </div>
      <div className="card">
        <h3>Users</h3>
        <table className="grid">
          <thead><tr><th>ID</th><th>Username</th><th>Role</th><th>Active</th><th>Actions</th></tr></thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id}>
                <td>{u.id}</td>
                <td>{u.username}</td>
                <td>
                  <select value={u.role} onChange={(e) => patch(u.id, { role: e.target.value })}>
                    <option value="admin">admin</option>
                    <option value="developer">developer</option>
                    <option value="viewer">viewer</option>
                  </select>
                </td>
                <td>{u.is_active ? "yes" : "no"}</td>
                <td>
                  {u.is_active && <button className="danger" onClick={() => patch(u.id, { is_active: false })}>disable</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}