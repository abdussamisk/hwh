import { useState } from "react";
import type {
  ChangeInfo,
  HealthInfo,
  Incident,
  LiveNotification,
  NavSection,
} from "../types";
import { formatTime, humanize } from "../utils";
import { IconBell, IconMenu, IconSearch, IconSettings } from "./Icons";

interface Props {
  section: NavSection;
  environment: string;
  environments: string[];
  search: string;
  incidents: Incident[];
  changes: ChangeInfo[];
  health: HealthInfo | null;
  sseStatus: "connecting" | "connected" | "reconnecting";
  lastEvent: string;
  notifications: LiveNotification[];
  hasApiKey: boolean;
  onMenuOpen: () => void;
  onEnvironmentChange: (env: string) => void;
  onSearchChange: (q: string) => void;
  onSelectIncident: (id: string) => void;
  onNavigate: (section: NavSection) => void;
  onMarkNotificationsRead: () => void;
}

const SECTION_TITLES: Record<NavSection, string> = {
  overview: "Overview",
  incidents: "Incidents",
  deployments: "Deployments",
  builds: "Build Failures",
  infra: "Infrastructure & Config Changes",
  risk: "Pre-Deploy Risk Assessment",
  investigations: "AI Investigations",
  hindsight: "Hindsight Memory",
  settings: "Settings & Pipeline",
};

export function TopBar({
  section,
  environment,
  environments,
  search,
  incidents,
  changes,
  health,
  sseStatus,
  lastEvent,
  notifications,
  hasApiKey,
  onMenuOpen,
  onEnvironmentChange,
  onSearchChange,
  onSelectIncident,
  onNavigate,
  onMarkNotificationsRead,
}: Props) {
  const [searchFocused, setSearchFocused] = useState(false);
  const [notifOpen, setNotifOpen] = useState(false);

  const q = search.trim().toLowerCase();
  const matchedIncidents = q
    ? incidents
        .filter(
          (inc) =>
            inc.id.toLowerCase().includes(q) ||
            inc.title.toLowerCase().includes(q) ||
            inc.primary_service_name.toLowerCase().includes(q) ||
            inc.primary_service_id.toLowerCase().includes(q),
        )
        .slice(0, 5)
    : [];
  const matchedChanges = q
    ? changes
        .filter(
          (ch) =>
            ch.id.toLowerCase().includes(q) ||
            ch.service_name.toLowerCase().includes(q) ||
            ch.commit_sha.toLowerCase().includes(q) ||
            ch.diff_summary.toLowerCase().includes(q),
        )
        .slice(0, 4)
    : [];

  const unreadCount = notifications.filter((n) => !n.read).length;

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button
          type="button"
          className="mobile-menu-btn"
          onClick={onMenuOpen}
          aria-label="Open navigation"
        >
          <IconMenu />
        </button>
        <div className="topbar-crumb">
          <span className="topbar-section">{SECTION_TITLES[section]}</span>
          <span className="topbar-divider">/</span>
          <select
            className="topbar-env-select"
            aria-label="Environment scope"
            value={environment}
            onChange={(event) => onEnvironmentChange(event.target.value)}
          >
            <option value="">All environments</option>
            {environments.map((env) => (
              <option key={env} value={env}>
                {env}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="topbar-center">
        <div className="search-box">
          <IconSearch width={14} height={14} className="muted" />
          <input
            type="search"
            value={search}
            placeholder="Search incident ID, service, commit SHA…"
            onFocus={() => setSearchFocused(true)}
            onBlur={() => window.setTimeout(() => setSearchFocused(false), 160)}
            onChange={(event) => onSearchChange(event.target.value)}
          />
          {search ? (
            <button
              type="button"
              className="search-clear"
              onClick={() => onSearchChange("")}
              aria-label="Clear search"
            >
              Clear
            </button>
          ) : null}
        </div>
        {searchFocused && q && (matchedIncidents.length > 0 || matchedChanges.length > 0) ? (
          <div className="search-popover" role="listbox">
            {matchedIncidents.length > 0 ? (
              <>
                <div className="search-group-title">Incidents</div>
                {matchedIncidents.map((inc) => (
                  <button
                    key={inc.id}
                    type="button"
                    className="search-hit"
                    onMouseDown={() => {
                      onSelectIncident(inc.id);
                      setSearchFocused(false);
                    }}
                  >
                    <span>
                      <strong>{inc.primary_service_name}</strong> · {inc.title}
                    </span>
                    <span className="mono small muted">{inc.id}</span>
                  </button>
                ))}
              </>
            ) : null}
            {matchedChanges.length > 0 ? (
              <>
                <div className="search-group-title">Changes</div>
                {matchedChanges.map((ch) => (
                  <button
                    key={ch.id}
                    type="button"
                    className="search-hit"
                    onMouseDown={() => {
                      onNavigate(
                        ch.change_type === "deploy"
                          ? "deployments"
                          : ch.change_type === "build_failure"
                            ? "builds"
                            : "infra",
                      );
                      setSearchFocused(false);
                    }}
                  >
                    <span>
                      <strong>{ch.service_name}</strong> · {humanize(ch.change_type)}
                    </span>
                    <span className="mono small muted">{ch.commit_sha || ch.id}</span>
                  </button>
                ))}
              </>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="topbar-right">
        <div
          className={`status-pill ${
            sseStatus === "connected" ? "status-pill-ok" : "status-pill-warn"
          }`}
          title={lastEvent}
        >
          <span className={`dot ${sseStatus === "connected" ? "dot-ok" : "dot-warn"}`} />
          <span>SSE {sseStatus === "connected" ? "Live" : humanize(sseStatus)}</span>
        </div>

        <div
          className={`status-pill ${
            !health
              ? "status-pill-bad"
              : health.status === "ok"
                ? "status-pill-ok"
                : "status-pill-warn"
          }`}
          title={
            health
              ? `SQLite ${health.db_mode.toUpperCase()} · ${health.table_count} tables · v${health.version}`
              : "Backend unreachable"
          }
        >
          <span
            className={`dot ${
              !health ? "dot-bad" : health.status === "ok" ? "dot-ok" : "dot-warn"
            }`}
          />
          <span>{health ? `API ${health.status}` : "API offline"}</span>
        </div>

        <button
          type="button"
          className="icon-btn"
          aria-label="Live SSE notifications"
          onClick={() => {
            const next = !notifOpen;
            setNotifOpen(next);
            if (next) onMarkNotificationsRead();
          }}
        >
          <IconBell width={14} height={14} />
          {unreadCount > 0 ? <span className="notif-count">{unreadCount}</span> : null}
        </button>

        <button
          type="button"
          className="icon-btn"
          title={hasApiKey ? "API key configured" : "Configure API key & pipeline settings"}
          onClick={() => onNavigate("settings")}
        >
          <IconSettings width={14} height={14} />
          {hasApiKey ? <span className="dot dot-ok" /> : null}
        </button>

        {notifOpen ? (
          <div className="notif-popover">
            <div className="notif-head">
              <span>Live Stream Events</span>
              <button
                type="button"
                className="link-btn small"
                onClick={() => setNotifOpen(false)}
              >
                Close
              </button>
            </div>
            <div className="notif-list">
              {notifications.length === 0 ? (
                <div className="empty-inline">
                  No live SSE events received in this session yet.
                </div>
              ) : (
                notifications.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="notif-item"
                    onClick={() => {
                      if (item.incidentId) onSelectIncident(item.incidentId);
                      setNotifOpen(false);
                    }}
                  >
                    <div className="small">
                      <strong>{humanize(item.event)}</strong>{" "}
                      <span className="muted">· {formatTime(item.timestamp)}</span>
                    </div>
                    <div className="small secondary">{item.summary}</div>
                  </button>
                ))
              )}
            </div>
          </div>
        ) : null}
      </div>
    </header>
  );
}
