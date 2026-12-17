"""Service topology graph and BFS blast-radius traversal (deterministic)."""

from __future__ import annotations

from collections import deque
from typing import Any

import aiosqlite

from .db import fetch_all


async def load_graph(conn: aiosqlite.Connection) -> dict[str, Any]:
    services = await fetch_all(conn, "SELECT * FROM services ORDER BY name")
    edges = await fetch_all(
        conn,
        "SELECT * FROM service_dependencies ORDER BY upstream_service_id, downstream_service_id",
    )
    return {"services": services, "edges": edges}


async def resolve_service(conn: aiosqlite.Connection, ref: str) -> dict[str, Any] | None:
    """Resolve a service by id first, then by name."""
    if not ref:
        return None
    rows = await fetch_all(
        conn,
        "SELECT * FROM services WHERE id = ? OR name = ? ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END LIMIT 1",
        (ref, ref, ref),
    )
    return rows[0] if rows else None


def compute_blast_radius(
    graph: dict[str, Any],
    service_id: str,
    max_hops: int = 3,
) -> dict[str, Any]:
    """Undirected BFS blast radius up to max_hops, plus directional views.

    service_dependencies(upstream_service_id, downstream_service_id) means the
    upstream service depends on / calls the downstream service.
    """
    services_by_id = {s["id"]: s for s in graph["services"]}
    if service_id not in services_by_id:
        return {
            "service_id": service_id,
            "max_hops": max_hops,
            "services": [],
            "service_ids": [],
            "upstream": [],
            "downstream": [],
            "edges": [],
            "downstream_count": 0,
            "upstream_count": 0,
        }

    forward: dict[str, list[str]] = {}
    reverse: dict[str, list[str]] = {}
    neighbor_edges: dict[str, list[dict[str, Any]]] = {}
    for edge in graph["edges"]:
        up = edge["upstream_service_id"]
        down = edge["downstream_service_id"]
        forward.setdefault(up, []).append(down)
        reverse.setdefault(down, []).append(up)
        neighbor_edges.setdefault(up, []).append(edge)
        neighbor_edges.setdefault(down, []).append(edge)

    # Undirected shortest hops for correlation/topology distance.
    distances: dict[str, int] = {service_id: 0}
    queue: deque[str] = deque([service_id])
    while queue:
        node = queue.popleft()
        if distances[node] >= max_hops:
            continue
        neighbors = set(forward.get(node, [])) | set(reverse.get(node, []))
        for neighbor in sorted(neighbors):
            if neighbor not in distances:
                distances[neighbor] = distances[node] + 1
                queue.append(neighbor)

    def directional(starts: dict[str, list[str]]) -> set[str]:
        seen: set[str] = set()
        q: deque[tuple[str, int]] = deque([(service_id, 0)])
        while q:
            node, depth = q.popleft()
            if depth >= max_hops:
                continue
            for nxt in starts.get(node, []):
                if nxt not in seen and nxt != service_id:
                    seen.add(nxt)
                    q.append((nxt, depth + 1))
        return seen

    downstream_set = directional(forward)
    upstream_set = directional(reverse)

    nodes = []
    for svc_id, dist in sorted(distances.items(), key=lambda item: (item[1], item[0])):
        svc = services_by_id.get(svc_id)
        if not svc:
            continue
        in_down = svc_id in downstream_set
        in_up = svc_id in upstream_set
        if svc_id == service_id:
            direction = "self"
        elif in_down and in_up:
            direction = "both"
        elif in_down:
            direction = "downstream"
        elif in_up:
            direction = "upstream"
        else:
            direction = "downstream" if dist > 0 else "self"
        nodes.append(
            {
                "id": svc_id,
                "name": svc["name"],
                "tier": svc["tier"],
                "distance": dist,
                "direction": direction,
            }
        )

    subgraph_edges = []
    seen_edges: set[tuple[str, str]] = set()
    for node in distances:
        for edge in neighbor_edges.get(node, []):
            key = (edge["upstream_service_id"], edge["downstream_service_id"])
            if key in seen_edges:
                continue
            if key[0] in distances and key[1] in distances:
                seen_edges.add(key)
                subgraph_edges.append(dict(edge))

    return {
        "service_id": service_id,
        "service_name": services_by_id[service_id]["name"],
        "max_hops": max_hops,
        "services": nodes,
        "service_ids": [n["id"] for n in nodes],
        "distances": distances,
        "upstream": sorted(upstream_set),
        "downstream": sorted(downstream_set),
        "edges": sorted(
            subgraph_edges,
            key=lambda e: (e["upstream_service_id"], e["downstream_service_id"]),
        ),
        "downstream_count": len(downstream_set),
        "upstream_count": len(upstream_set),
    }


async def get_blast_radius(
    conn: aiosqlite.Connection,
    service_id: str,
    max_hops: int = 3,
) -> dict[str, Any]:
    graph = await load_graph(conn)
    return compute_blast_radius(graph, service_id, max_hops)


def public_blast_radius(radius: dict[str, Any]) -> dict[str, Any]:
    """Strip internal distance map before returning over the API."""
    result = {k: v for k, v in radius.items() if k != "distances"}
    return result
