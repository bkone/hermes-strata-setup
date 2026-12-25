import React, { useEffect, useState } from "react";
import { getState, subscribe, clearSession } from "./api.js";
import Login from "./components/Login.jsx";
import Dashboard from "./components/Dashboard.jsx";
import ProjectView from "./components/ProjectView.jsx";
import PipelineEditor from "./components/PipelineEditor.jsx";
import RunView from "./components/RunView.jsx";
import Secrets from "./components/Secrets.jsx";
import Users from "./components/Users.jsx";

export function navigate(path) {
  window.location.hash = path;
}

function useRoute() {
  const [route, setRoute] = useState(() => window.location.hash.slice(1) || "/");
  useEffect(() => {
    const onHash = () => setRoute(window.location.hash.slice(1) || "/");
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  return route;
}

export default function App() {
  const [session, setSessionState] = useState(getState());
  useEffect(() => subscribe(setSessionState), []);
  const route = useRoute();

  if (!session.accessToken) {
    return <Login />;
  }

  const isAdmin = session.user && session.user.role === "admin";
  const active = (path) => (route === path ? "active" : "");

  let content = null;
  const m = route.match(/^\/projects\/(\d+)$/);
  const r = route.match(/^\/runs\/(\d+)$/);
  const pe = route.match(/^\/pipelines\/(\d+)$/);
  const pn = route.match(/^\/pipelines\/new\/(\d+)$/);

  if (route === "/") {
    content = <Dashboard />;
  } else if (m) {
    content = <ProjectView projectId={Number(m[1])} />;
  } else if (pe) {
    content = <PipelineEditor pipelineId={Number(pe[1])} />;
  } else if (pn) {
    content = <PipelineEditor projectId={Number(pn[1])} />;
  } else if (r) {
    content = <RunView runId={Number(r[1])} />;
  } else if (route === "/secrets") {
    content = <Secrets />;
  } else if (route === "/users") {
    content = isAdmin ? <Users /> : <Dashboard />;
  } else {
    content = <Dashboard />;
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <span className="brand">⚒ Forge</span>
        <nav>
          <a href="#/" className={active("/")}>Dashboard</a>
          <a href="#/secrets" className={active("/secrets")}>Secrets</a>
          {isAdmin && <a href="#/users" className={active("/users")}>Users</a>}
        </nav>
        <span className="spacer" />
        <span className="user">
          {session.user ? `${session.user.username} (${session.user.role})` : ""}
        </span>
        <button onClick={() => { clearSession(); navigate("/"); }}>Log out</button>
      </header>
      <main>{content}</main>
    </div>
  );
}