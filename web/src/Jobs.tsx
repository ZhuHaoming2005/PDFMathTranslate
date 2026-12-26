import { lazy, Suspense, useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import {
  BookOpen,
  Download,
  FileArchive,
  FileText,
  Inbox,
  RotateCcw,
  ChevronRight,
  AlertTriangle,
  CircleStop,
  Trash2,
} from "lucide-react";
import { active, api, ApiError, artifact, conditionalGet, formatSize, path, type Job } from "./api";
import { Dialog } from "./shared";
import { preference, savePreference } from "./preferences";
import { JobWarnings, WarningText } from "./JobWarnings";
import type { useJobCommands } from "./useJobCommands";

const Reader = lazy(() => import("./Reader"));
const visible = (job: Job) => job.status === "completed" && !job.artifacts_missing && !job.expired;

function UsageTable({ usage }: { usage: Job["usage"] }) {
  const { t } = useTranslation();
  const rows = ["main", "term", "fallback", "retry"] as const;
  const fields = ["calls", "prompt_tokens", "completion_tokens", "total_tokens", "characters"] as const;
  const total = (field: keyof Job["usage"]["main"]) =>
    rows.reduce((sum, row) => sum + usage[row][field], 0);
  return (
    <>
      <h3>{t("usage")}</h3>
      <div className="scroll-x">
        <table>
          <thead>
            <tr>
              <th></th>
              {["calls", "input", "outTokens", "total", "characters"].map((k) => (
                <th key={k}>{t(k)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((key) => {
              const u = usage[key];
              return (
                <tr key={key}>
                  <th>{t(key === "retry" ? "retries" : key)}</th>
                  {fields.map((field) => (
                    <td key={field}>{u[field]}</td>
                  ))}
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr>
              <th>{t("usageTotals")}</th>
              {fields.map((field) => (
                <td key={field}>{total(field)}</td>
              ))}
            </tr>
          </tfoot>
        </table>
      </div>
      <small>
        {t("cacheHits")} {usage.cache_hits} · {t("cachedTokens")} {total("cached_tokens")} ·{" "}
        {t("unconfirmed")} {usage.unknown_usage}
      </small>
    </>
  );
}

interface Batch {
  batch_id: string;
  total: number;
  statuses: Partial<Record<Job["status"], number>>;
  available: number;
  with_warnings: number;
  usage: Job["usage"];
}

function BatchDetails({ id, close }: { id: string; close: () => void }) {
  const { t } = useTranslation();
  const [batch, setBatch] = useState<Batch>();
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let disposed = false;
    let timer: number;
    async function load() {
      try {
        const latest = await api<Batch>(`batches/${id}`);
        if (disposed) return;
        setBatch(latest);
        setProblem("");
        if (latest.statuses.queued || latest.statuses.running || latest.statuses.cancelling)
          timer = window.setTimeout(load, 3000);
      } catch (e) {
        if (!disposed) setProblem(e instanceof ApiError ? e.message : "network_error");
      }
    }
    void load();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [id]);
  return (
    <Dialog title={t("batch")} close={close}>
      <div className="stack">
        {problem && (
          <p className="problem" role="alert">
            {t(problem)}
          </p>
        )}
        {!batch && !problem && <p>{t("loading")}…</p>}
        {batch && (
          <>
            <div className="row spread wrap">
              <strong>
                {t("jobs")} · {batch.total}
              </strong>
              <small>
                {t("warnings")} · {batch.with_warnings}
              </small>
            </div>
            <div className="row wrap">
              {Object.entries(batch.statuses).map(([status, count]) => (
                <span key={status} className={"status " + status}>
                  {t(status)} · {count}
                </span>
              ))}
            </div>
            <UsageTable usage={batch.usage} />
            {!!batch.available && (
              <a className="secondary" href={path(`batches/${id}/archive`)} download>
                <FileArchive />
                {t("archive")} ({batch.available})
              </a>
            )}
          </>
        )}
      </div>
    </Dialog>
  );
}

function JobDetails({ job, review }: { job: Job; review: (page: number) => void }) {
  const { t } = useTranslation();
  return (
    <div className="stack">
      <div className="row spread wrap">
        <span className={"status " + job.status}>{t(job.status)}</span>
        <small>
          {job.options.lang_in} → {job.options.lang_out} · {job.options.profile}
        </small>
      </div>
      {job.error && <p className="problem">{t(job.error)}</p>}
      <div className="metrics">
        <div>
          <small>{t("translated")}</small>
          <strong>{job.summary.translated}</strong>
        </div>
        <div>
          <small>{t("skipped")}</small>
          <strong>{job.summary.skipped}</strong>
        </div>
        <div>
          <small>{t("failedCount")}</small>
          <strong>{job.summary.failed ?? "—"}</strong>
        </div>
        <div>
          <small>{t("unknown")}</small>
          <strong>{job.summary.unknown}</strong>
        </div>
      </div>
      <JobWarnings job={job} review={visible(job) ? review : undefined} />
      <UsageTable usage={job.usage} />
      {visible(job) && (
        <div className="row wrap">
          {job.manifest.map((item) => (
            <a className="secondary compact" key={item.kind} href={artifact(job, item.kind)} download>
              <Download />
              {t(item.kind)} · {formatSize(item.size)}
            </a>
          ))}
        </div>
      )}
      {job.expires_at && (
        <small>
          {t("keepUntil")} {new Date(job.expires_at * 1000).toLocaleString()}
        </small>
      )}
    </div>
  );
}

export function Jobs({
  jobs,
  admin,
  commands,
}: {
  jobs: Job[];
  admin: boolean;
  commands: ReturnType<typeof useJobCommands>;
}) {
  const { t } = useTranslation();
  const { pending, command, remove, accept } = commands;
  const [filter, setFilter] = useState("all");
  const [lowBandwidth, setLowBandwidth] = useState(() => preference("reader-low-bandwidth") === "1");
  const [group, setGroup] = useState("");
  const [selection, setSelection] = useState<{ id: string; mode: "details" | "reader"; page?: number }>();
  const focused = jobs.find((job) => job.id === selection?.id);
  const reading = selection?.mode === "reader";
  // Progress events already contain live usage. Request full diagnostics only at completion.
  const terminal = focused && !active(focused) ? focused : undefined;
  const [snapshot, setSnapshot] = useState<Job>();
  const [failed, setFailed] = useState(false);
  const selected = !terminal
    ? focused
    : snapshot?.id === terminal.id && snapshot.seq >= terminal.seq
      ? snapshot
      : undefined;
  const terminalId = terminal?.id;
  useEffect(() => {
    if (!terminalId) {
      setSnapshot(undefined);
      return;
    }
    let live = true;
    let pending = false;
    let tag: string | undefined;
    setFailed(false);
    const refresh = async () => {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const result = await conditionalGet<Job>(`jobs/${terminalId}`, tag);
        if (!live) return;
        setFailed(false);
        if (!result) return;
        tag = result.tag;
        const job = result.data;
        setSnapshot((prev) => (prev?.id === job.id && prev.seq >= job.seq ? prev : job));
        // Expiry can affect a selected historical row outside the polled first
        // page. Update its controls without retaining a full mapping in the list.
        if (terminal && job.seq > terminal.seq && (job.expired || job.artifacts_missing))
          accept({
            ...terminal,
            seq: job.seq,
            expired: job.expired,
            artifacts_missing: job.artifacts_missing,
          });
      } catch (e) {
        if (!live) return;
        if (e instanceof ApiError && e.code === 404) remove(terminalId);
        else setFailed(true);
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = setInterval(refresh, 12000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      live = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [terminalId, terminal, remove, accept]);
  const items = jobs.filter(
    (job) => filter === "all" || (filter === "active" ? active(job) : job.status === filter),
  );
  const batches = new Set<string>();
  const available = new Set(jobs.filter(visible).map((job) => job.batch_id));
  return (
    <section className="jobs">
      <div className="row spread wrap jobs-heading">
        <h2>
          {t("jobs")} <small className="count">{jobs.length}</small>
        </h2>
        <label className="check" title={t("lowBandwidthHint")}>
          <input
            type="checkbox"
            checked={lowBandwidth}
            onChange={(event) => {
              const checked = event.currentTarget.checked;
              setLowBandwidth(checked);
              savePreference("reader-low-bandwidth", checked ? "1" : "0");
            }}
          />
          {t("lowBandwidth")}
        </label>
        <div className="filters">
          {["all", "active", "completed", "failed"].map((value) => (
            <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>
              {t(value)}
            </button>
          ))}
        </div>
      </div>
      {!items.length ? (
        <div className="panel empty">
          <Inbox />
          <h3>{t(jobs.length ? "none" : "empty")}</h3>
          {!jobs.length && <p>{t("emptyHint")}</p>}
        </div>
      ) : (
        <div className="panel job-list">
          {items.map((job) => {
            const batch = job.batch_id;
            const showBatch = batch && !batches.has(batch);
            const zip = showBatch && available.has(batch);
            if (batch) batches.add(batch);
            return (
              <article key={job.id} className="job" data-status={job.status}>
                <div className="file-icon">
                  <FileText />
                </div>
                <div className="grow">
                  <button
                    className="filename"
                    onClick={() => setSelection({ id: job.id, mode: "details" })}
                  >
                    {job.filename}
                  </button>
                  <small>
                    {job.options.lang_in} → {job.options.lang_out} · {job.options.profile} ·{" "}
                    {new Date(job.created_at * 1000).toLocaleString()}
                  </small>
                  {showBatch && (
                    <button className="batch link" onClick={() => setGroup(batch)}>
                      {t("batch")} · {batch.slice(0, 8)}
                    </button>
                  )}
                  {active(job) && (
                    <div className="progress">
                      <progress value={job.progress} max={100} />
                      <small>
                        {job.stage && t(job.stage)} {Math.floor(job.progress)}%
                      </small>
                    </div>
                  )}
                  {job.error && <small className="problem">{t(job.error)}</small>}
                  {job.warnings.map((w, i) => (
                    <small className="warn-text" key={w.code + i}>
                      <AlertTriangle />
                      <WarningText warning={w} />
                    </small>
                  ))}
                </div>
                <span className={"status " + job.status}>
                  {t(job.expired ? "expired" : job.artifacts_missing ? "artifacts_missing" : job.status)}
                </span>
                <div className="row job-controls">
                  {zip && (
                    <a
                      className="icon"
                      href={path(`batches/${batch}/archive`)}
                      download
                      title={t("archive")}
                      aria-label={t("archive")}
                    >
                      <FileArchive />
                    </a>
                  )}
                  {visible(job) && (
                    <>
                      <button
                        className="secondary compact"
                        onClick={() => setSelection({ id: job.id, mode: "reader" })}
                      >
                        <BookOpen />
                        {t("preview")}
                      </button>
                      {job.manifest.map((item) => (
                        <a className="link" key={item.kind} href={artifact(job, item.kind)} download>
                          <Download />
                          {t(item.kind)}
                        </a>
                      ))}
                    </>
                  )}
                  {admin && !active(job) && !job.expired && (
                    <button
                      className="icon"
                      title={t("retry")}
                      aria-label={t("retry")}
                      disabled={pending.has(job.id)}
                      onClick={() => command(job.id, "retry")}
                    >
                      <RotateCcw />
                    </button>
                  )}
                  {admin && active(job) && (
                    <button
                      className="link danger"
                      disabled={pending.has(job.id) || job.status === "cancelling"}
                      onClick={() => command(job.id, "cancel")}
                    >
                      <CircleStop />
                      {t("cancel")}
                    </button>
                  )}
                  {admin && !active(job) && (
                    <button
                      className="icon danger"
                      aria-label={t("deleteJob")}
                      disabled={pending.has(job.id)}
                      onClick={() => command(job.id, "delete", job.filename)}
                    >
                      <Trash2 />
                    </button>
                  )}
                  <button
                    className="icon"
                    aria-label={t("details")}
                    onClick={() => setSelection({ id: job.id, mode: "details" })}
                  >
                    <ChevronRight />
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
      {group && <BatchDetails id={group} close={() => setGroup("")} />}
      {focused && (
        <Dialog title={focused.filename} close={() => setSelection(undefined)} wide={reading}>
          {!selected ? (
            <div className="empty">{t(failed ? "network_error" : "loading")}</div>
          ) : !reading ? (
            <JobDetails
              job={selected}
              review={(page) => setSelection({ id: selected.id, mode: "reader", page })}
            />
          ) : !visible(selected) ? (
            <div className="empty">{t(selected.expired ? "expired" : "artifacts_missing")}</div>
          ) : (
            <Suspense fallback={<div className="empty">{t("loading")}…</div>}>
              <Reader
                key={selected.id}
                job={selected}
                startPage={selection?.page}
                lowBandwidth={lowBandwidth}
              />
            </Suspense>
          )}
        </Dialog>
      )}
    </section>
  );
}
