import { createRoot } from "react-dom/client";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Globe2, LogOut, X, Users, LoaderCircle, RefreshCw } from "lucide-react";
import "./i18n";
import "./style.css";
import {
  api,
  ApiError,
  conditionalGet,
  active,
  session,
  path,
  type Job,
  type Profiles,
  type System,
  type Session,
  type ProviderList,
} from "./api";
import { updateJob, mergePage, refreshHistory, removeJob, pageSize, type HistoryPage } from "./history";
import { ConfirmationProvider } from "./shared";
import { Composer } from "./Composer";
import { Jobs } from "./Jobs";
import { useJobCommands } from "./useJobCommands";
import { ProfileEditor, ProfilePage, CachePage } from "./Profiles";

function Locale() {
  const { i18n } = useTranslation();
  return (
    <button className="locale" onClick={() => i18n.changeLanguage(i18n.language === "en" ? "zh" : "en")}>
      <Globe2 />
      {i18n.language === "en" ? "中文" : "EN"}
    </button>
  );
}

function Logo() {
  return (
    <div className="brand">
      <img alt="" width={35} height={35} src="./mark.svg" />
      <span>
        pdf<span>Trans</span>
      </span>
    </div>
  );
}

function Login({
  loggedIn,
  disconnected,
}: {
  loggedIn: (state: Session) => void;
  disconnected: boolean;
}) {
  const { t } = useTranslation();
  const [problem, setProblem] = useState("");
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    try {
      loggedIn(await session(String(new FormData(e.currentTarget).get("token"))));
    } catch (e) {
      setProblem(t(e instanceof ApiError && e.code === 429 ? "login_rate_limited" : "invalid"));
    }
  }
  return (
    <main className="login">
      <div className="panel stack">
        <div className="row spread">
          <Logo />
          <Locale />
        </div>
        {disconnected ? (
          <>
            <p>{t("network_error")}</p>
            <button className="secondary" onClick={() => location.reload()}>
              <RefreshCw />
              {t("refresh")}
            </button>
          </>
        ) : (
          <form className="stack" onSubmit={submit}>
            <h2>{t("signIn")}</h2>
            <label>
              {t("token")}
              <input required type="password" name="token" autoComplete="current-password" />
            </label>
            {problem && (
              <p role="alert" className="problem">
                {problem}
              </p>
            )}
            <button className="action">{t("signIn")}</button>
          </form>
        )}
      </div>
    </main>
  );
}

function Workspace({ user, logout }: { user: Session; logout: () => void }) {
  const { t } = useTranslation();
  const [tab, setTab] = useState("workspace");
  const [profiles, setProfiles] = useState<Profiles>({});
  const [system, setSystem] = useState<System>();
  const [providers, setProviders] = useState<ProviderList>();
  const [history, setHistory] = useState<HistoryPage>({ jobs: [] });
  const { jobs, before } = history;
  const [loadingMore, setLoadingMore] = useState(false);
  const [editing, setEditing] = useState<string>();
  const [message, setMessage] = useState("");
  const admin = user.role === "admin";
  const error = useCallback(
    (e: unknown) =>
      setMessage(
        t(
          e instanceof ApiError || (e instanceof Error && !(e instanceof TypeError))
            ? e.message
            : "network_error",
        ),
      ),
    [t],
  );
  // Ignore pre-deletion responses without retaining deleted job IDs.
  const revision = useRef(0);
  const listTag = useRef<string | undefined>(undefined);
  const currentJobs = useRef(jobs);
  useEffect(() => {
    currentJobs.current = jobs;
  }, [jobs]);
  const remove = useCallback((id: string) => {
    revision.current++;
    listTag.current = undefined;
    setHistory((prev) => removeJob(prev, id));
  }, []);
  const accept = useCallback(
    (job: Job) => setHistory((prev) => ({ ...prev, jobs: updateJob(prev.jobs, job) })),
    [],
  );
  const commands = useJobCommands(accept, error, remove, setMessage);
  async function loadMore() {
    if (!before || loadingMore) return;
    setLoadingMore(true);
    try {
      const query = new URLSearchParams({
        limit: String(pageSize + 1),
        compact: "true",
        before_id: before,
      });
      const cursor = jobs.find((job) => job.id === before);
      if (cursor) query.set("before_created_at", String(cursor.created_at));
      const page = await api<Job[]>("jobs?" + query);
      setHistory((prev) => mergePage(prev, page, before));
    } catch (e) {
      error(e);
    } finally {
      setLoadingMore(false);
    }
  }
  const refresh = useCallback(async () => {
    const start = ++revision.current;
    const previousJobs = currentJobs.current;
    try {
      const [status, configs, list] = await Promise.all([
        api<System>("system"),
        api<Profiles>("profiles"),
        conditionalGet<Job[]>(`jobs?limit=${pageSize + 1}&compact=true`, listTag.current),
      ]);
      if (revision.current !== start) return;
      setSystem(status);
      setProfiles(configs);
      if (list) {
        const known = new Set(previousJobs.map((job) => job.id));
        listTag.current = list.tag;
        setHistory((prev) => refreshHistory(prev, list.data, known));
      }
    } catch (e) {
      if (revision.current === start) error(e);
    }
  }, [error]);
  useEffect(() => {
    void refresh();
    const refreshVisible = () => {
      if (!document.hidden) void refresh();
    };
    const timer = setInterval(refreshVisible, 12000);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [refresh]);
  useEffect(() => {
    if (!admin || editing === undefined || providers) return;
    let active = true;
    api<ProviderList>("providers?include_schema=false").then(
      (schema) => {
        if (active) setProviders(schema);
      },
      (e) => {
        if (active) {
          setEditing(undefined);
          error(e);
        }
      },
    );
    return () => {
      active = false;
    };
  }, [admin, editing, providers, error]);
  const worker = system?.worker;
  const running = jobs.some((job) => job.status === "running" || job.status === "cancelling");
  useEffect(() => {
    if (!worker || (worker.ready && (worker.idle || running))) return;
    const timer = setInterval(() => {
      if (!document.hidden) api<System>("system").then(setSystem).catch(error);
    }, 1800);
    return () => clearInterval(timer);
  }, [worker, running, error]);

  // Leave browser connection capacity for REST and PDF byte ranges. Queued jobs are
  // covered by list refresh and subscribe as soon as a running job becomes terminal.
  const watching = jobs
    .filter(active)
    .sort((a, b) => a.created_at - b.created_at)
    .slice(0, 2)
    .map((j) => j.id)
    .join(",");
  useEffect(() => {
    let live = true;
    const streams = watching
      .split(",")
      .filter(Boolean)
      .map((jobId) => {
        const stream = new EventSource(path(`jobs/${jobId}/events`));
        stream.onmessage = (e) => {
          if (!live) return;
          const snapshot: Job = JSON.parse(e.data);
          accept(snapshot);
          if (!active(snapshot)) {
            stream.close();
            void refresh();
          }
        };
        stream.onerror = () => {
          // EventSource hides HTTP status. A REST check routes an expired session to login.
          void api<Job>(`jobs/${jobId}`)
            .then((snapshot) => {
              if (!live) return;
              accept(snapshot);
              if (!active(snapshot)) stream.close();
            })
            .catch((e) => {
              if (!live) return;
              if (e instanceof ApiError && e.code === 404) {
                stream.close();
                remove(jobId);
              } else error(e);
            });
        };
        return stream;
      });
    return () => {
      live = false;
      streams.forEach((stream) => stream.close());
    };
  }, [watching, accept, refresh, error, remove]);
  useEffect(() => {
    if (!message) return;
    const timer = setTimeout(() => setMessage(""), 6000);
    return () => clearTimeout(timer);
  }, [message]);

  const state = worker?.error
    ? "offline"
    : !worker?.ready
      ? "starting"
      : running
        ? "busy"
        : worker.idle
          ? "ready"
          : "processing";
  return (
    <>
      <header className="top">
        <div className="frame top-inner">
          <Logo />
          <nav>
            {(admin ? ["workspace", "profiles", "cache"] : ["workspace"]).map((value) => (
              <button
                key={value}
                aria-current={tab === value ? "page" : undefined}
                onClick={() => setTab(value)}
              >
                {t(value)}
              </button>
            ))}
          </nav>
          <div className="row utilities">
            <span className={"engine " + state} title={worker?.providers.join(", ")}>
              <i />
              {t(state)}
            </span>
            <Locale />
            {user.requires_login && (
              <button className="icon" title={t("logout")} aria-label={t("logout")} onClick={logout}>
                <LogOut />
              </button>
            )}
          </div>
        </div>
      </header>
      <main className="frame">
        {user.shared && (
          <div className="shared">
            <Users /> {t(user.role)} · {t("shared")}
          </div>
        )}
        {worker?.error && (
          <p className="warning" role="alert">
            {t("model_unavailable")}
          </p>
        )}
        {!system ? (
          <div className="empty">
            <LoaderCircle className="spin" />
            <button className="link" onClick={refresh}>
              {t("refresh")}
            </button>
          </div>
        ) : (
          <>
            {tab === "workspace" && (
              <>
                <Composer
                  system={system}
                  profiles={profiles}
                  admin={admin}
                  addProfile={() => setEditing("")}
                  accept={accept}
                  error={error}
                />
                <Jobs jobs={jobs} admin={admin} commands={commands} />
                {before && (
                  <button className="secondary history-more" disabled={loadingMore} onClick={loadMore}>
                    {loadingMore ? t("loading") : t("loadMore")}
                  </button>
                )}
              </>
            )}
            {admin && tab === "profiles" && (
              <ProfilePage
                profiles={profiles}
                primary={system.defaults.profile}
                edit={setEditing}
                refresh={refresh}
                error={error}
              />
            )}
            {admin && tab === "cache" && <CachePage error={error} />}
            {editing !== undefined && !providers && (
              <div role="status" className="toast">
                {t("loading")}…
              </div>
            )}
            {editing !== undefined && providers && (
              <ProfileEditor
                profiles={profiles}
                name={editing}
                providers={providers}
                close={() => setEditing(undefined)}
                save={refresh}
                error={error}
              />
            )}
            <footer className="bottom">pdfTrans {system.version}</footer>
          </>
        )}
      </main>
      {message && (
        <aside className="toast" role="alert">
          {message}
          <button className="icon" onClick={() => setMessage("")}>
            <X />
          </button>
        </aside>
      )}
    </>
  );
}

function App() {
  const [user, setUser] = useState<Session | null>();
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    session()
      .then(setUser)
      .catch((e) => {
        setOffline(!(e instanceof ApiError && [401, 403].includes(e.code)));
        setUser(null);
      });
    const expired = () => setUser(null);
    window.addEventListener("session-expired", expired);
    return () => window.removeEventListener("session-expired", expired);
  }, []);
  if (user === undefined)
    return (
      <main className="login">
        <Logo />
      </main>
    );
  if (!user) return <Login loggedIn={setUser} disconnected={offline} />;
  return (
    <ConfirmationProvider>
      <Workspace
        user={user}
        logout={async () => {
          await api("session", "DELETE");
          setUser(null);
        }}
      />
    </ConfirmationProvider>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
