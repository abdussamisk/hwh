import type { HealthInfo, NavSection, PipelineMetrics } from "../types";
import {
  IconBuildFail,
  IconClose,
  IconDeploy,
  IconIncident,
  IconInfra,
  IconInvestigator,
  IconMemory,
  IconOverview,
  IconRisk,
  IconSettings,
} from "./Icons";

interface Props {
  active: NavSection;
  open: boolean;
  activeIncidentCount: number;
  failedBuildCount: number;
  investigationCount: number;
  showHindsight: boolean;
  hindsightConfigured: boolean;
  health: HealthInfo | null;
  metrics: PipelineMetrics | null;
  onSelect: (section: NavSection) => void;
  onClose: () => void;
}

export function Sidebar({
  active,
  open,
  activeIncidentCount,
  failedBuildCount,
  investigationCount,
  showHindsight,
  hindsightConfigured,
  health,
  metrics,
  onSelect,
  onClose,
}: Props) {
  function pick(section: NavSection) {
    onSelect(section);
    onClose();
  }

  return (
    <>
      {open ? <div className="sidebar-backdrop" onClick={onClose} /> : null}
      <aside className={`sidebar ${open ? "sidebar-open" : ""}`} aria-label="Primary navigation">
        <div className="sidebar-brand">
          <div className="brand-lockup">
            <div className="brand-mark">SL</div>
            <div>
              <div className="brand-name">SLAPP</div>
              <div className="brand-sub">Incident Intelligence</div>
            </div>
          </div>
          <button
            type="button"
            className="sidebar-close"
            onClick={onClose}
            aria-label="Close navigation"
          >
            <IconClose width={14} height={14} />
          </button>
        </div>

        <nav className="sidebar-nav">
          <div>
            <div className="nav-group-label">Operations</div>
            <div className="nav-list">
              <button
                type="button"
                className={`nav-item ${active === "overview" ? "nav-item-active" : ""}`}
                onClick={() => pick("overview")}
              >
                <IconOverview />
                <span>Overview</span>
              </button>
              <button
                type="button"
                className={`nav-item ${active === "incidents" ? "nav-item-active" : ""}`}
                onClick={() => pick("incidents")}
              >
                <IconIncident />
                <span>Incidents</span>
                {activeIncidentCount > 0 ? (
                  <span className="nav-badge">{activeIncidentCount}</span>
                ) : null}
              </button>
              <button
                type="button"
                className={`nav-item ${active === "investigations" ? "nav-item-active" : ""}`}
                onClick={() => pick("investigations")}
              >
                <IconInvestigator />
                <span>AI Investigations</span>
                {investigationCount > 0 ? (
                  <span className="nav-badge nav-badge-neutral">{investigationCount}</span>
                ) : null}
              </button>
            </div>
          </div>

          <div>
            <div className="nav-group-label">Changes &amp; Builds</div>
            <div className="nav-list">
              <button
                type="button"
                className={`nav-item ${active === "deployments" ? "nav-item-active" : ""}`}
                onClick={() => pick("deployments")}
              >
                <IconDeploy />
                <span>Deployments</span>
              </button>
              <button
                type="button"
                className={`nav-item ${active === "builds" ? "nav-item-active" : ""}`}
                onClick={() => pick("builds")}
              >
                <IconBuildFail />
                <span>Build Failures</span>
                {failedBuildCount > 0 ? (
                  <span className="nav-badge nav-badge-neutral">{failedBuildCount}</span>
                ) : null}
              </button>
              <button
                type="button"
                className={`nav-item ${active === "infra" ? "nav-item-active" : ""}`}
                onClick={() => pick("infra")}
              >
                <IconInfra />
                <span>Infrastructure Changes</span>
              </button>
            </div>
          </div>

          <div>
            <div className="nav-group-label">Prevention &amp; Memory</div>
            <div className="nav-list">
              <button
                type="button"
                className={`nav-item ${active === "risk" ? "nav-item-active" : ""}`}
                onClick={() => pick("risk")}
              >
                <IconRisk />
                <span>Risk Assessment</span>
              </button>
              {showHindsight ? (
                <button
                  type="button"
                  className={`nav-item ${active === "hindsight" ? "nav-item-active" : ""}`}
                  onClick={() => pick("hindsight")}
                >
                  <IconMemory />
                  <span>Hindsight Memory</span>
                  <span
                    className={`dot ${hindsightConfigured ? "dot-ok" : ""}`}
                    style={{ marginLeft: "auto" }}
                    title={hindsightConfigured ? "Hindsight active" : "Hindsight disabled"}
                  />
                </button>
              ) : null}
            </div>
          </div>

          <div>
            <div className="nav-group-label">System</div>
            <div className="nav-list">
              <button
                type="button"
                className={`nav-item ${active === "settings" ? "nav-item-active" : ""}`}
                onClick={() => pick("settings")}
              >
                <IconSettings />
                <span>Settings &amp; Pipeline</span>
              </button>
            </div>
          </div>
        </nav>

        <div className="sidebar-footer">
          <div className="sidebar-status-row">
            <span>Database</span>
            <span className="mono">
              {health ? `SQLite ${health.db_mode.toUpperCase()}` : "connecting"}
            </span>
          </div>
          <div className="sidebar-status-row">
            <span>Hot-path AI calls</span>
            <span className="mono">{metrics ? metrics.hot_path_ai_calls : 0}</span>
          </div>
        </div>
      </aside>
    </>
  );
}
