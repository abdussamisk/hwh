export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatSeconds(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  if (minutes < 60) return `${minutes}m ${rest}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function formatAge(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const seconds = Math.max(0, (Date.now() - date.getTime()) / 1000);
  return `${formatSeconds(seconds)} ago`;
}

export function shortSha(sha: string): string {
  if (!sha) return "—";
  return sha.length > 10 ? sha.slice(0, 10) : sha;
}

export function humanize(value: string): string {
  return value.replace(/_/g, " ");
}

export function riskClass(score: number): string {
  if (score >= 70) return "risk-critical";
  if (score >= 35) return "risk-warn";
  return "risk-ok";
}

export function severityClass(severity: string): string {
  return `sev sev-${severity}`;
}

export function statusClass(status: string): string {
  return `status status-${status}`;
}
