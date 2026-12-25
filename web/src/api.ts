export type Status =
  "queued" | "running" | "cancelling" | "completed" | "failed" | "interrupted" | "cancelled";
export type Kind = "mono" | "dual" | "glossary";
export type View = "compare" | "source" | "mono" | "dual";
export interface Mapping {
  source_page: number;
  artifact_kind: "mono" | "dual";
  artifact_page: number;
  side: "full" | "left" | "right";
}
export interface Usage {
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  characters: number;
}
export interface Job {
  id: string;
  filename: string;
  status: Status;
  batch_id: string | null;
  seq: number;
  progress: number;
  stage: string;
  options: {
    lang_in: string;
    lang_out: string;
    profile: string;
    term_profile: string | null;
    dual_layout: string;
    pages: string | null;
  };
  created_at: number;
  expires_at: number | null;
  expired: boolean;
  artifacts_missing: boolean;
  input_manifest: { filename: string; size: number }[];
  manifest: { kind: Kind; filename: string; size: number; pages: number | null }[];
  page_map: Mapping[];
  summary: {
    translated: number;
    skipped: number;
    failed: number | null;
    unknown: number;
    verified: boolean;
  };
  usage: Record<"main" | "term" | "fallback" | "retry", Usage> & {
    unknown_usage: number;
    cache_hits: number;
  };
  warnings: { code: string; detail: string; paragraphs: string[] }[];
  error: string | null;
}
export interface Profile {
  llm: boolean;
  provider: string;
  preset: string | null;
  endpoint: string;
  model: string;
  model_revision: string | null;
  has_api_key: boolean;
  qps: number;
  concurrency: number;
  timeout_sec: number;
  retry_limit: number;
  retry_budget_sec: number;
  quota_group: string | null;
  options: {
    json_mode: boolean;
    compact_json: boolean;
    thinking_mode: string | null;
    reasoning_effort: string | null;
    region: string | null;
    api_version: string | null;
    context_tokens: number | null;
    max_tokens: number | null;
    temperature: number | null;
    http2: boolean;
  };
}
export type Profiles = Record<string, Profile>;
export interface ProviderList {
  providers: { id: string; llm: boolean; endpoint: string | null }[];
  presets: Record<
    string,
    { endpoint: string; model: string; key_env: string | null; json_mode: boolean }
  >;
}
export interface System {
  version: string;
  defaults: { lang_in: string; lang_out: string; profile: string | null; term_profile: string | null };
  worker: {
    ready: boolean;
    idle: boolean;
    generation: number;
    error: string | null;
    providers: string[];
  };
  max_upload_bytes: number;
  max_glossary_bytes: number;
}
export interface Session {
  role: "admin" | "member";
  csrf: string;
  shared: boolean;
  requires_login: boolean;
}

export const path = (route: string) => new URL("api/v1/" + route, document.baseURI).href;
export const artifact = (job: Job, kind: Kind | "source", inline = false) =>
  path(`jobs/${job.id}/artifacts/${kind}` + (inline ? "?inline=true" : ""));
export const active = (job: Job) => ["queued", "running", "cancelling"].includes(job.status);
export const formatSize = (bytes: number) =>
  bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + " MB" : Math.max(1, Math.ceil(bytes / 1024)) + " KB";

let csrf = "";

export class ApiError extends Error {
  constructor(
    public code: number,
    public body: {
      detail: string;
      errors?: { field: string; code: string }[];
      previous?: object;
      current?: object;
    },
  ) {
    super(body.detail);
  }
}

export async function api<T>(route: string, method = "GET", data?: unknown, key?: string): Promise<T> {
  const headers = new Headers();
  if (csrf) headers.set("X-CSRF-Token", csrf);
  if (key) headers.set("Idempotency-Key", key);
  let body: FormData | string | undefined;
  if (data instanceof FormData) body = data;
  else if (data !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(data);
  }
  const response = await fetch(path(route), { method, headers, body, credentials: "same-origin" });
  if (!response.ok) {
    const parsed = await response.json().catch(() => ({ detail: "network_error" }));
    if (response.status === 401 && route !== "session")
      window.dispatchEvent(new Event("session-expired"));
    throw new ApiError(response.status, parsed);
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export async function session(token?: string) {
  let user: Session;
  if (token !== undefined) user = await api<Session>("session", "POST", { token });
  else {
    user = await api<Session>("session");
    if (!user.csrf) user = await api<Session>("session", "POST", { token: "" });
  }
  csrf = user.csrf;
  return user;
}

export function updateJob(jobs: Job[], next: Job): Job[] {
  const found = jobs.find((j) => j.id === next.id);
  if (!found) return [next, ...jobs];
  return next.seq > found.seq ? jobs.map((j) => (j.id === next.id ? next : j)) : jobs;
}

export interface HistoryPage {
  jobs: Job[];
  before?: string;
}

export const pageSize = 100;

export function removeJob(previous: HistoryPage, id: string): HistoryPage {
  const jobs = previous.jobs.filter((job) => job.id !== id);
  return { jobs, before: previous.before === id ? jobs.at(-1)?.id : previous.before };
}

// A fresh first page only proves absence within the range it covers. Retain
// older pages and jobs added after the refresh started.
export function refreshHistory(previous: HistoryPage, incoming: Job[], known: Set<string>): HistoryPage {
  const latest = new Set(incoming.map((job) => job.id));
  const boundary = incoming[pageSize];
  const jobs = previous.jobs.filter(
    (job) =>
      !known.has(job.id) ||
      latest.has(job.id) ||
      (boundary &&
        (job.created_at < boundary.created_at ||
          (job.created_at === boundary.created_at && job.id < boundary.id))),
  );
  const before =
    previous.before && jobs.some((job) => job.id === previous.before) ? previous.before : undefined;
  return mergePage({ jobs, before }, incoming);
}

export function mergePage(previous: HistoryPage, incoming: Job[], before?: string): HistoryPage {
  // The extra row detects whether there is another page. Keep the furthest cursor
  // when a background refresh overlaps jobs that have already been loaded.
  if (before && before !== previous.before) return previous;
  const index = new Map(previous.jobs.map((job) => [job.id, job]));
  const next = incoming[pageSize];
  const overlap = next && index.has(next.id);
  const page = incoming.slice(0, pageSize);
  for (const job of page) {
    const known = index.get(job.id);
    if (!known || known.seq < job.seq) index.set(job.id, job);
  }
  const jobs = [...index.values()].sort(
    (a, b) => b.created_at - a.created_at || b.id.localeCompare(a.id),
  );
  return {
    jobs,
    before: !before && overlap ? previous.before : next ? page.at(-1)?.id : undefined,
  };
}

export function id() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}
