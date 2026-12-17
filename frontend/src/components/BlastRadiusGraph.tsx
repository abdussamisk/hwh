import type { BlastRadius, Topology } from "../types";

interface Props {
  radius: BlastRadius;
  topology: Topology | null;
}

interface NodePosition {
  id: string;
  x: number;
  y: number;
}

const WIDTH = 640;
const HEIGHT = 380;
const CX = WIDTH / 2;
const CY = HEIGHT / 2;
const RING = 138;

export function BlastRadiusGraph({ radius, topology }: Props) {
  const topologyNodes = new Map((topology?.nodes ?? []).map((node) => [node.id, node]));
  const services = radius.services ?? [];

  const positions = new Map<string, NodePosition>();
  const others = services.filter((svc) => svc.id !== radius.service_id);
  const centerNode = services.find((svc) => svc.id === radius.service_id);
  if (centerNode) positions.set(centerNode.id, { id: centerNode.id, x: CX, y: CY });
  others.forEach((svc, index) => {
    let angle: number;
    if (others.length === 1) {
      angle = 0;
    } else if (others.length === 2) {
      // Place a pair on the same side so the chord between them never crosses the center node.
      angle = Math.PI + (index === 0 ? -0.62 : 0.62);
    } else {
      angle = -Math.PI / 2 + (index / others.length) * Math.PI * 2;
    }
    positions.set(svc.id, {
      id: svc.id,
      x: CX + Math.cos(angle) * RING,
      y: CY + Math.sin(angle) * RING * 0.82,
    });
  });

  const nodeStatus = (id: string, fallback?: string) =>
    topologyNodes.get(id)?.status ?? fallback ?? "healthy";

  const fillFor = (status: string) => {
    if (status === "critical") return "#dc2626";
    if (status === "degraded") return "#d97706";
    return "#16a34a";
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h3>Blast Radius Graph</h3>
          <div className="muted small">
            Undirected dependency traversal up to {radius.max_hops} hops from{" "}
            <strong>{radius.service_name}</strong> · {radius.upstream_count} upstream ·{" "}
            {radius.downstream_count} downstream
          </div>
        </div>
        <div className="legend">
          <span className="legend-item">
            <i style={{ background: "#dc2626" }} /> critical
          </span>
          <span className="legend-item">
            <i style={{ background: "#d97706" }} /> degraded
          </span>
          <span className="legend-item">
            <i style={{ background: "#16a34a" }} /> healthy
          </span>
        </div>
      </div>

      {services.length === 0 ? (
        <div className="empty-inline">No topology registered for this service.</div>
      ) : (
        <div className="graph-wrap">
          <svg
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            className="blast-svg"
            role="img"
            aria-label={`Blast radius graph for ${radius.service_name}`}
          >
            <defs>
              <marker
                id="arrow"
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="7"
                markerHeight="7"
                orient="auto-start-reverse"
              >
                <path d="M 0 0 L 10 5 L 0 10 z" fill="#64748b" />
              </marker>
            </defs>

            {(radius.edges ?? []).map((edge) => {
              const from = positions.get(edge.upstream_service_id);
              const to = positions.get(edge.downstream_service_id);
              if (!from || !to) return null;
              const dx = to.x - from.x;
              const dy = to.y - from.y;
              const length = Math.hypot(dx, dy) || 1;
              const offsetX = (-dy / length) * 12;
              const offsetY = (dx / length) * 12;
              // Anchor labels toward the source so they stay clear of node captions at the center.
              const labelX = from.x + dx * 0.36 + offsetX;
              const labelY = from.y + dy * 0.36 + offsetY;
              return (
                <g key={`${edge.upstream_service_id}->${edge.downstream_service_id}`}>
                  <line
                    x1={from.x}
                    y1={from.y}
                    x2={to.x}
                    y2={to.y}
                    stroke="#94a3b8"
                    strokeWidth={1.8}
                    markerEnd="url(#arrow)"
                  />
                  <text x={labelX} y={labelY} className="edge-label" textAnchor="middle">
                    {edge.dependency_type ?? "depends on"}
                  </text>
                </g>
              );
            })}

            {services.map((svc) => {
              const pos = positions.get(svc.id);
              if (!pos) return null;
              const status = nodeStatus(svc.id, svc.status);
              const isCenter = svc.id === radius.service_id;
              const r = isCenter ? 34 : 25;
              const name = svc.name.length > 16 ? `${svc.name.slice(0, 15)}…` : svc.name;
              return (
                <g key={svc.id} className="blast-node">
                  {isCenter ? (
                    <circle cx={pos.x} cy={pos.y} r={r + 9} fill="none" stroke="#2563eb" strokeOpacity={0.45} strokeDasharray="4 4" />
                  ) : null}
                  <circle
                    cx={pos.x}
                    cy={pos.y}
                    r={r}
                    fill={fillFor(status)}
                    fillOpacity={0.14}
                    stroke={fillFor(status)}
                    strokeWidth={2}
                  />
                  <text x={pos.x} y={pos.y + 4} textAnchor="middle" className="node-tier">
                    {svc.tier}
                  </text>
                  <text x={pos.x} y={pos.y + r + 16} textAnchor="middle" className="node-label">
                    {name}
                  </text>
                  <text x={pos.x} y={pos.y + r + 29} textAnchor="middle" className="node-sub">
                    {isCenter ? "primary" : `${svc.direction ?? "linked"} · hop ${svc.distance ?? "?"}`}
                  </text>
                </g>
              );
            })}
          </svg>
          <div className="graph-side">
            <div className="graph-side-block">
              <div className="inv-label">Upstream (callers)</div>
              {radius.upstream.length ? (
                <div className="chip-row">
                  {radius.upstream.map((id) => (
                    <span key={id} className="chip">
                      {id}
                    </span>
                  ))}
                </div>
              ) : (
                <div className="muted small">None within 3 hops</div>
              )}
            </div>
            <div className="graph-side-block">
              <div className="inv-label">Downstream (dependencies)</div>
              {radius.downstream.length ? (
                <div className="chip-row">
                  {radius.downstream.map((id) => (
                    <span key={id} className="chip">
                      {id}
                    </span>
                  ))}
                </div>
              ) : (
                <div className="muted small">None within 3 hops</div>
              )}
            </div>
            <div className="graph-side-block">
              <div className="inv-label">Reachable services</div>
              <div className="reach-list">
                {services.map((svc) => (
                  <div key={svc.id} className="reach-row">
                    <span className={`dot dot-${nodeStatus(svc.id, svc.status)}`} />
                    <span>{svc.name}</span>
                    <span className="muted small">
                      {svc.id === radius.service_id ? "primary" : `hop ${svc.distance ?? "?"}`}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
