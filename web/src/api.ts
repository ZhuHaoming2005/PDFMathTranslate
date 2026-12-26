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
  warnings: {
    code: string;
    detail: string;
    paragraphs: string[];
    pages?: number[];
    page_count?: number;
    page_ranges?: [number, number][];
  }[];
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
      profile_revision?: string;
    },
  ) {
    super(body.detail);
  }
}

async function request(route: string, method: string, data?: unknown, key?: string, tag?: string) {
  const headers = new Headers();
  if (csrf) headers.set("X-CSRF-Token", csrf);
  if (key) headers.set("Idempotency-Key", key);
  if (tag) headers.set("If-None-Match", tag);
  let body: FormData | string | undefined;
  if (data instanceof FormData) body = data;
  else if (data !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(data);
  }
  const response = await fetch(path(route), { method, headers, body, credentials: "same-origin" });
  if (!response.ok && !(tag && response.status === 304)) {
    const parsed = await response.json().catch(() => ({ detail: "network_error" }));
    if (response.status === 401 && route !== "session")
      window.dispatchEvent(new Event("session-expired"));
    throw new ApiError(response.status, parsed);
  }
  return response;
}

export async function api<T>(route: string, method = "GET", data?: unknown, key?: string): Promise<T> {
  const response = await request(route, method, data, key);
  if (response.status === 204) return undefined as T;
  return response.json();
}

// Validators belong to the mounted view that owns the last successful response.
export async function conditionalGet<T>(
  route: string,
  tag?: string,
): Promise<{ data: T; tag?: string } | undefined> {
  const response = await request(route, "GET", undefined, undefined, tag);
  if (response.status === 304) return;
  return { data: await response.json(), tag: response.headers.get("ETag") ?? undefined };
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

export function id() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}
