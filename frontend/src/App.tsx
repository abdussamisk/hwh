import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, getApiKey, setApiKey, streamUrl } from "./api";
import { ChangesView } from "./components/ChangesView";
import { HistoricalReflectPanel } from "./components/HistoricalReflectPanel";
import type { IncidentFilters } from "./components/IncidentFeed";
import { IncidentsView } from "./components/IncidentsView";
import { InvestigationsView } from "./components/InvestigationsView";
import { OverviewView } from "./components/OverviewView";
import { PreDeployChecker } from "./components/PreDeployChecker";
import { SettingsPipelineView } from "./components/SettingsPipelineView";
import { Sidebar } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import type {
  ChangeInfo,
  FeedbackResponse,
  HealthInfo,
  Incident,
  IncidentDetail,
  IncidentStatus,
  LiveNotification,
  NavSection,
  PipelineMetrics,
  ServiceItem,
  Topology,
} from "./types";

const SSE_EVENTS = ["incident_created", "incident_updated", "ai_completed", "ai_failed"] as const;

export default function App() {
  const [section, setSection] = useState<NavSection>("overview");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [globalSearch, setGlobalSearch] = useState("");
  const [environmentScope, setEnvironmentScope] = useState("");

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<PipelineMetrics | null>(null);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [incidentsTotal, setIncidentsTotal] = useState(0);
  const [incidentsLoading, setIncidentsLoading] = useState(true);
  const [incidentsError, setIncidentsError] = useState<string | null>(null);
  const [changes, setChanges] = useState<ChangeInfo[]>([]);
  const [filters, setFilters] = useState<IncidentFilters>({
    status: "open,investigating",
    minRisk: 0,
    service: "",
  });
  const [services, setServices] = useState<ServiceItem[]>([]);
  const [topology, setTopology] = useState<Topology | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<IncidentDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [sseStatus, setSseStatus] = useState<"connecting" | "connected" | "reconnecting">(
    "connecting",
  );
  const [lastEvent, setLastEvent] = useState<string>("Waiting for live events…");
  const [notifications, setNotifications] = useState<LiveNotification[]>([]);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [feedbackResult, setFeedbackResult] = useState<FeedbackResponse | null>(null);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  const [apiKeyInput, setApiKeyInput] = useState<string>(() => getApiKey());
  const [apiKeyVersion, setApiKeyVersion] = useState(0);

  const filtersRef = useRef(filters);
  filtersRef.current = filters;
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;

  const loadHealth = useCallback(async () => {
    try {
      const data = await api.health();
      setHealth(data);
      setHealthError(null);
    } catch (error) {
      setHealthError((error as Error).message);
    }
  }, []);

  const loadMetrics = useCallback(async () => {
    try {
      setMetrics(await api.metrics());
    } catch {
      // Metrics are non-critical for rendering; keep last known values.
    }
  }, []);

  const loadTopology = useCallback(async () => {
    try {
      setTopology(await api.topology());
    } catch {
      // Topology enrichment is optional for blast-radius rendering.
    }
  }, []);

  const loadServices = useCallback(async () => {
    try {
      const data = await api.services();
      setServices(data.items);
    } catch {
      // Service list powers filters and datalist suggestions.
    }
  }, []);

  const loadChanges = useCallback(async () => {
    try {
      const data = await api.changes({ limit: 200 });
      setChanges(data.items);
    } catch {
      // Keep last known changes if transient error occurs.
    }
  }, []);

  const loadIncidents = useCallback(async (silent = false) => {
    if (!silent) setIncidentsLoading(true);
    try {
      const current = filtersRef.current;
      const data = await api.incidents({
        status: current.status || undefined,
        min_risk: current.minRisk,
        service: current.service || undefined,
        limit: 100,
      });
      setIncidents(data.items);
      setIncidentsTotal(data.total);
      setIncidentsError(null);
      if (!selectedRef.current && data.items.length > 0) {
        setSelectedId(data.items[0].id);
      }
    } catch (error) {
      setIncidentsError((error as Error).message);
    } finally {
      if (!silent) setIncidentsLoading(false);
    }
  }, []);

  const loadDetail = useCallback(async (id: string, silent = false) => {
    if (!silent) setDetailLoading(true);
    try {
      const data = await api.incident(id);
      setDetail(data);
      setDetailError(null);
    } catch (error) {
      if (!silent) setDetail(null);
      setDetailError((error as Error).message);
    } finally {
      if (!silent) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
    void loadMetrics();
    void loadTopology();
    void loadServices();
    void loadChanges();
    const healthTimer = window.setInterval(() => void loadHealth(), 10_000);
    const metricsTimer = window.setInterval(() => void loadMetrics(), 3_000);
    return () => {
      window.clearInterval(healthTimer);
      window.clearInterval(metricsTimer);
    };
  }, [loadHealth, loadMetrics, loadTopology, loadServices, loadChanges, apiKeyVersion]);

  useEffect(() => {
    void loadIncidents();
  }, [filters, apiKeyVersion, loadIncidents]);

  useEffect(() => {
    setFeedbackResult(null);
    setFeedbackError(null);
    setActionError(null);
    if (selectedId) void loadDetail(selectedId);
    else setDetail(null);
  }, [selectedId, apiKeyVersion, loadDetail]);

  // Live SSE subscription.
  useEffect(() => {
    let closed = false;
    let refreshTimer: number | null = null;
    const eventSource = new EventSource(streamUrl());
    setSseStatus("connecting");

    const scheduleRefresh = () => {
      if (refreshTimer !== null) return;
      refreshTimer = window.setTimeout(() => {
        refreshTimer = null;
        void loadIncidents(true);
        void loadMetrics();
        void loadTopology();
        void loadServices();
        void loadChanges();
        const id = selectedRef.current;
        if (id) void loadDetail(id, true);
      }, 150);
    };

    eventSource.onopen = () => {
      if (!closed) setSseStatus("connected");
    };
    eventSource.onerror = () => {
      if (!closed) setSseStatus("reconnecting");
    };

    const listeners: Array<{ name: string; handler: (event: Event) => void }> = [];
    for (const name of SSE_EVENTS) {
      const handler = (event: Event) => {
        const now = new Date().toISOString();
        try {
          const data = JSON.parse((event as MessageEvent).data) as Record<string, unknown>;
          const incId = String(data.incident_id ?? data.id ?? "");
          const title = String(data.title ?? data.root_cause_hypothesis ?? data.reason ?? "");
          setLastEvent(`${name}${incId ? ` · ${incId}` : ""} · ${new Date().toLocaleTimeString()}`);
          setNotifications((prev) => [
            {
              id: `${now}-${Math.random().toString(36).slice(2, 7)}`,
              event: name,
              incidentId: incId || undefined,
              summary: title ? `${incId ? `${incId}: ` : ""}${title}` : incId || "Pipeline update",
              timestamp: now,
              read: false,
            },
            ...prev.slice(0, 19),
          ]);
        } catch {
          setLastEvent(`${name} · ${new Date().toLocaleTimeString()}`);
        }
        scheduleRefresh();
      };
      eventSource.addEventListener(name, handler);
      listeners.push({ name, handler });
    }

    return () => {
      closed = true;
      if (refreshTimer !== null) window.clearTimeout(refreshTimer);
      for (const listener of listeners) {
        eventSource.removeEventListener(listener.name, listener.handler);
      }
      eventSource.close();
    };
  }, [apiKeyVersion, loadDetail, loadIncidents, loadMetrics, loadTopology, loadServices, loadChanges]);

  async function handleInvestigate() {
    if (!selectedId) return;
    setActionBusy("investigate");
    setActionError(null);
    try {
      await api.investigate(selectedId);
      await loadDetail(selectedId, true);
      await loadIncidents(true);
      void loadMetrics();
    } catch (error) {
      setActionError((error as Error).message);
    } finally {
      setActionBusy(null);
    }
  }

  async function handleFeedback(body: {
    confirmed_change_id?: string | null;
    status?: IncidentStatus;
    notes?: string;
  }) {
    if (!selectedId) return;
    setActionBusy("feedback");
    setFeedbackError(null);
    try {
      const response = await api.feedback(selectedId, body);
      setFeedbackResult(response);
      await loadDetail(selectedId, true);
      await loadIncidents(true);
      void loadMetrics();
    } catch (error) {
      setFeedbackError((error as Error).message);
    } finally {
      setActionBusy(null);
    }
  }

  function applyApiKey() {
    setApiKey(apiKeyInput.trim());
    setApiKeyVersion((value) => value + 1);
  }

  function openIncident(id: string) {
    setSelectedId(id);
    setSection("incidents");
  }

  const environments = useMemo(() => {
    const envs = new Set<string>(["production", "staging"]);
    for (const ch of changes) {
      if (ch.environment) envs.add(ch.environment);
    }
    return Array.from(envs);
  }, [changes]);

  const activeIncidentCount = useMemo(
    () => incidents.filter((i) => i.status === "open" || i.status === "investigating").length,
    [incidents],
  );
  const failedBuildCount = useMemo(
    () => changes.filter((c) => c.change_type === "build_failure" || c.status === "failed").length,
    [changes],
  );
  const investigationCount = useMemo(
    () => incidents.filter((i) => i.ai_status !== "not_needed").length,
    [incidents],
  );
  const showHindsight = metrics?.hindsight !== undefined || section === "hindsight";
  const hindsightConfigured = Boolean(metrics?.hindsight?.configured);

  return (
    <div className="console-shell">
      <Sidebar
        active={section}
        open={sidebarOpen}
        activeIncidentCount={activeIncidentCount}
        failedBuildCount={failedBuildCount}
        investigationCount={investigationCount}
        showHindsight={showHindsight}
        hindsightConfigured={hindsightConfigured}
        health={health}
        metrics={metrics}
        onSelect={setSection}
        onClose={() => setSidebarOpen(false)}
      />

      <div className="console-main">
        <TopBar
          section={section}
          environment={environmentScope}
          environments={environments}
          search={globalSearch}
          incidents={incidents}
          changes={changes}
          health={health}
          sseStatus={sseStatus}
          lastEvent={lastEvent}
          notifications={notifications}
          hasApiKey={Boolean(getApiKey())}
          onMenuOpen={() => setSidebarOpen(true)}
          onEnvironmentChange={setEnvironmentScope}
          onSearchChange={setGlobalSearch}
          onSelectIncident={openIncident}
          onNavigate={setSection}
          onMarkNotificationsRead={() =>
            setNotifications((prev) => prev.map((n) => ({ ...n, read: true })))
          }
        />

        <main className="content-body">
          {section === "overview" ? (
            <OverviewView
              incidents={incidents}
              changes={changes}
              services={services}
              health={health}
              metrics={metrics}
              onSelectIncident={openIncident}
              onNavigate={setSection}
            />
          ) : section === "incidents" ? (
            <IncidentsView
              incidents={incidents}
              total={incidentsTotal}
              filters={filters}
              services={services.map((svc) => svc.id)}
              search={globalSearch}
              selectedId={selectedId}
              detail={detail}
              topology={topology}
              loading={incidentsLoading}
              detailLoading={detailLoading}
              error={incidentsError}
              detailError={detailError}
              actionError={actionError}
              actionBusy={actionBusy}
              feedbackResult={feedbackResult}
              feedbackError={feedbackError}
              onFiltersChange={setFilters}
              onSelect={setSelectedId}
              onRefresh={() => {
                void loadIncidents();
                void loadServices();
                void loadTopology();
                void loadChanges();
              }}
              onInvestigate={() => void handleInvestigate()}
              onConfirmChange={(changeId) => void handleFeedback({ confirmed_change_id: changeId })}
              onFeedback={(body) => void handleFeedback(body)}
            />
          ) : section === "deployments" || section === "builds" || section === "infra" ? (
            <ChangesView
              mode={section}
              changes={changes}
              incidents={incidents}
              services={services}
              search={globalSearch}
              environment={environmentScope}
              onSelectIncident={openIncident}
              onRefresh={() => void loadChanges()}
            />
          ) : section === "risk" ? (
            <PreDeployChecker services={services} onSelectIncident={openIncident} />
          ) : section === "investigations" ? (
            <InvestigationsView
              incidents={incidents}
              selectedId={selectedId}
              detail={detail}
              search={globalSearch}
              actionBusy={actionBusy}
              onSelectIncident={setSelectedId}
              onOpenFullIncident={openIncident}
              onInvestigate={() => void handleInvestigate()}
            />
          ) : section === "hindsight" ? (
            <HistoricalReflectPanel services={services} />
          ) : (
            <SettingsPipelineView
              health={health}
              healthError={healthError}
              metrics={metrics}
              apiKeyInput={apiKeyInput}
              onApiKeyInputChange={setApiKeyInput}
              onApplyApiKey={applyApiKey}
              onRefreshHealth={() => {
                void loadHealth();
                void loadMetrics();
              }}
            />
          )}
        </main>

        <footer className="console-footer">
          <span>
            SLAPP · Deterministic-first telemetry correlation · zero AI on ingestion hot path ·
            single selective SLAPP Investigator
          </span>
          <span className="mono">
            {health ? `SQLite ${health.db_mode.toUpperCase()} · v${health.version}` : "Connecting…"}
          </span>
        </footer>
      </div>
    </div>
  );
}
