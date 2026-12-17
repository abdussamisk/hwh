import type {
  ChangeInfo,
  FeedbackResponse,
  HealthInfo,
  HindsightHealth,
  Incident,
  IncidentDetail,
  IncidentStatus,
  PipelineMetrics,
  ReflectResponse,
  RiskResult,
  ServiceItem,
  Topology,
} from "./types";

const API_BASE = "/api/v1";
const KEY_STORAGE = "slapp_api_key";

export function getApiKey(): string {
  try {
    return window.localStorage.getItem(KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

export function setApiKey(value: string): void {
  try {
    if (value) window.localStorage.setItem(KEY_STORAGE, value);
    else window.localStorage.removeItem(KEY_STORAGE);
  } catch {
    // localStorage may be unavailable in private mode; ignore.
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  if (init?.body) headers.set("Content-Type", "application/json");
  const key = getApiKey();
  if (key) headers.set("Authorization", `Bearer ${key}`);
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch (error) {
    throw new ApiError(0, `Network error: ${(error as Error).message}`);
  }
  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = { detail: text };
    }
  }
  if (!response.ok) {
    const detail =
      payload && typeof payload === "object" && "detail" in payload
        ? typeof (payload as { detail: unknown }).detail === "string"
          ? (payload as { detail: string }).detail
          : JSON.stringify((payload as { detail: unknown }).detail)
        : `HTTP ${response.status}`;
    throw new ApiError(response.status, detail);
  }
  return payload as T;
}

export function streamUrl(): string {
  const key = getApiKey();
  return key
    ? `${API_BASE}/stream/incidents?api_key=${encodeURIComponent(key)}`
    : `${API_BASE}/stream/incidents`;
}

export const api = {
  health: () => apiFetch<HealthInfo>("/health"),
  metrics: () => apiFetch<PipelineMetrics>("/metrics/pipeline"),
  incidents: (params: { status?: string; min_risk?: number; service?: string; limit?: number }) => {
    const query = new URLSearchParams();
    if (params.status) query.set("status", params.status);
    if (params.min_risk !== undefined) query.set("min_risk", String(params.min_risk));
    if (params.service) query.set("service", params.service);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    const qs = query.toString();
    return apiFetch<{ items: Incident[]; total: number }>(`/incidents${qs ? `?${qs}` : ""}`);
  },
  incident: (id: string) => apiFetch<IncidentDetail>(`/incidents/${encodeURIComponent(id)}`),
  investigate: (id: string) =>
    apiFetch<{ ai_status: string; job_id: string; already_queued: boolean }>(
      `/incidents/${encodeURIComponent(id)}/investigate`,
      { method: "POST" },
    ),
  feedback: (
    id: string,
    body: { confirmed_change_id?: string | null; status?: IncidentStatus; notes?: string },
  ) =>
    apiFetch<FeedbackResponse>(`/incidents/${encodeURIComponent(id)}/feedback`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  changes: (params?: {
    service?: string;
    change_type?: string;
    status?: string;
    limit?: number;
    offset?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.service) query.set("service", params.service);
    if (params?.change_type) query.set("change_type", params.change_type);
    if (params?.status) query.set("status", params.status);
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    if (params?.offset !== undefined) query.set("offset", String(params.offset));
    const qs = query.toString();
    return apiFetch<{ items: ChangeInfo[]; total: number }>(`/changes${qs ? `?${qs}` : ""}`);
  },
  topology: () => apiFetch<Topology>("/topology"),
  services: () => apiFetch<{ items: ServiceItem[]; total: number }>("/services"),
  evaluateRisk: (body: {
    service: string;
    change_type: string;
    changed_components: string[];
    environment: string;
  }) =>
    apiFetch<RiskResult>("/risk/evaluate", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  memoryHealth: (live = false) =>
    apiFetch<HindsightHealth>(`/memory/health${live ? "?live=true" : ""}`),
  reflectHistory: (body: {
    query: string;
    service?: string;
    environment?: string;
    budget?: "low" | "mid" | "high";
  }) =>
    apiFetch<ReflectResponse>("/memory/reflect", {
      method: "POST",
      body: JSON.stringify(body),
    }),
};
