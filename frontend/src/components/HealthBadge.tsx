import type { HealthInfo } from "../types";

interface Props {
  health: HealthInfo | null;
  error: string | null;
  onRefresh: () => void;
}

export function HealthBadge({ health, error, onRefresh }: Props) {
  return (
    <div className="health-badge">
      <div className="health-main">
        <span
          className={`dot ${
            !health ? "dot-bad" : health.db_mode === "wal" && health.status === "ok" ? "dot-ok" : "dot-warn"
          }`}
        />
        <div>
          <div className="health-title">
            {health ? `API ${health.status.toUpperCase()}` : "API unreachable"}
          </div>
          <div className="health-sub">
            {health
              ? `SQLite ${health.db_mode.toUpperCase()} · ${health.table_count} tables · v${health.version} · up ${Math.floor(
                  health.uptime_seconds,
                )}s`
              : error ?? "Connecting to backend…"}
          </div>
        </div>
      </div>
      <button type="button" className="btn btn-ghost btn-sm" onClick={onRefresh} title="Re-check health">
        Refresh
      </button>
    </div>
  );
}
