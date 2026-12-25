import React from "react";

const STATUS_FILL = {
  succeeded: "#1a7f37",
  running: "#9a6700",
  failed: "#b91c1c",
  pending: "#374151",
  skipped: "#4b5563",
  cancelled: "#4b5563",
};

// Minimal layout: longest-path levels → columns; tasks stacked per level.
export function layoutDag(tasks) {
  const byKey = Object.fromEntries(tasks.map((t) => [t.key, t]));
  const level = {};
  const visit = (key, seen = new Set()) => {
    if (key in level) return level[key];
    if (seen.has(key)) return 0;
    seen.add(key);
    const needs = (byKey[key] && byKey[key].needs) || [];
    const lvl = needs.length === 0 ? 0 : Math.max(...needs.map((n) => visit(n, new Set(seen))) ) + 1;
    level[key] = lvl;
    return lvl;
  };
  tasks.forEach((t) => visit(t.key));
  const perLevel = {};
  tasks.forEach((t) => {
    const l = level[t.key] || 0;
    (perLevel[l] = perLevel[l] || []).push(t.key);
  });
  const pos = {};
  Object.entries(perLevel).forEach(([l, keys]) => {
    keys.forEach((k, i) => {
      pos[k] = { x: 40 + Number(l) * 190, y: 30 + i * 64 };
    });
  });
  return { pos, level };
}

export default function DagGraph({ tasks, statuses }) {
  const { pos } = layoutDag(tasks);
  const width = 40 + (Math.max(...Object.values(pos).map((p) => p.x)) + 150);
  const height = 60 + Math.max(...Object.values(pos).map((p) => p.y)) - 30 + 60;

  return (
    <svg className="dag-svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5"
                markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" fill="#5b6b80" />
        </marker>
      </defs>
      {tasks.map((t) =>
        (t.needs || []).map((n) => {
          const a = pos[n], b = pos[t.key];
          if (!a || !b) return null;
          return (
            <line key={`${n}->${t.key}`} className="dag-edge"
                  x1={a.x + 130} y1={a.y + 17} x2={b.x} y2={b.y + 17}
                  markerEnd="url(#arrow)" />
          );
        })
      )}
      {tasks.map((t) => {
        const p = pos[t.key];
        const fill = STATUS_FILL[statuses[t.key] || "pending"] || "#374151";
        return (
          <g key={t.key} transform={`translate(${p.x}, ${p.y})`}>
            <rect width="130" height="34" rx="6" fill={fill} opacity="0.85" />
            <text x="65" y="21" textAnchor="middle" fill="#fff"
                  font-size="12" font-family="monospace">{t.key}</text>
          </g>
        );
      })}
    </svg>
  );
}