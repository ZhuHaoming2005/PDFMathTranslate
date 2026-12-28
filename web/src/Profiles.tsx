import { useEffect, useId, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Plus, Pencil, Trash2, Zap, Globe, Database, LoaderCircle } from "lucide-react";
import { api, ApiError, formatSize, type Profile, type Profiles, type ProviderList } from "./api";
import { Dialog, useConfirm } from "./shared";

const providerNames: Record<string, string> = {
  openai_compatible: "OpenAI Compatible",
  deepl: "DeepL",
  anthropic: "Anthropic",
  azure_openai: "Azure OpenAI",
  qwen_mt: "Qwen-MT",
  azure_mt: "Azure Translator",
  tencent_mt: "Tencent MT",
  google: "Google Cloud Translation",
  bing: "Microsoft Translator (Bing)",
};

export function ProfileEditor({
  profiles,
  providers,
  name,
  close,
  save,
  error,
}: {
  profiles: Profiles;
  providers: ProviderList;
  name: string;
  close: () => void;
  save: () => void;
  error: (e: unknown) => void;
}) {
  const { t } = useTranslation();
  const confirm = useConfirm();
  const contextHint = useId();
  const existing = profiles[name];
  const [provider, setProvider] = useState(existing?.provider || "openai_compatible");
  const [preset, setPreset] = useState(existing ? existing.preset || "" : "openai");
  const [keyAction, setKeyAction] = useState(existing ? "keep" : "replace");
  const [thinking, setThinking] = useState(existing?.options.thinking_mode || "");
  const [saving, setSaving] = useState(false);
  const [issue, setIssue] = useState("");
  const defaults = providers.presets[preset];
  const protocol = providers.providers.find((p) => p.id === provider);
  const useOld = existing && provider === existing.provider && (existing.preset || "") === preset;
  const endpoint = useOld ? existing.endpoint : defaults?.endpoint || protocol?.endpoint || "";
  const model = useOld ? existing.model : defaults?.model || "";
  const hasModel = ["openai_compatible", "anthropic", "azure_openai", "qwen_mt"].includes(provider);
  const deepseek = preset === "deepseek";
  const levels = defaults?.reasoning_levels ?? protocol?.reasoning_levels ?? [];
  const savedEffort = useOld ? existing.options.reasoning_effort : null;
  const isLLM = protocol?.llm;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    if (!existing && Object.hasOwn(profiles, String(fields.get("name")))) {
      setIssue(t("profile_exists"));
      return;
    }
    const { has_api_key: _hasKey, llm: _llm, ...previous } = existing || ({} as Profile);
    const api_key = String(fields.get("key") || "").trim();
    const action = keyAction === "replace" && !api_key ? "clear" : keyAction;
    const target = String(fields.get("endpoint")).trim().replace(/\/+$/, "");
    if (
      action === "keep" &&
      existing?.has_api_key &&
      existing.endpoint !== target &&
      !(await confirm(t("confirmKeyReuse", { endpoint: target })))
    )
      return;
    const optionalNumber = (key: string) => (fields.get(key) ? Number(fields.get(key)) : null);
    const body = {
      default: fields.has("default"),
      key: { action, api_key: action === "replace" ? api_key : null },
      profile: {
        ...previous,
        provider,
        preset: preset || null,
        endpoint: target,
        model: String(fields.get("model") || "").trim(),
        qps: Number(fields.get("qps")),
        concurrency: Number(fields.get("concurrency")),
        timeout_sec: Number(fields.get("timeout_sec")),
        retry_limit: Number(fields.get("retry_limit")),
        retry_budget_sec: Number(fields.get("retry_budget_sec")),
        quota_group: fields.get("quota_group") || null,
        options: {
          json_mode: fields.has("json_mode"),
          compact_json: fields.has("compact_json"),
          thinking_mode: fields.get("thinking") || null,
          reasoning_effort: fields.get("effort") || null,
          region: fields.get("region") || null,
          api_version: fields.get("api_version") || null,
          context_tokens: optionalNumber("context_tokens"),
          max_tokens: optionalNumber("max_tokens"),
          temperature: optionalNumber("temperature"),
          http2: fields.has("http2"),
        },
      },
    };
    setSaving(true);
    try {
      await api("profiles/" + encodeURIComponent(name || String(fields.get("name"))), "PUT", body);
      save();
      close();
    } catch (e) {
      const fields = e instanceof ApiError ? e.body.errors?.map((item) => item.field).join(", ") : "";
      setIssue(
        [t(e instanceof Error ? e.message : "invalid_request"), fields].filter(Boolean).join(" · "),
      );
      error(e);
    } finally {
      setSaving(false);
    }
  }
  return (
    <Dialog explicitClose={!existing} title={t(existing ? "editProfile" : "addProfile")} close={close}>
      <form className="stack" onSubmit={submit}>
        <p className="muted">{t("providerHelp")}</p>
        <div className="two">
          <label>
            {t("name")}
            <input
              name="name"
              defaultValue={name}
              disabled={!!existing}
              pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}"
              placeholder="research"
              required
            />
          </label>
          <label>
            {t("providerType")}
            <select
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value);
                setPreset("");
                setThinking("");
              }}
            >
              {providers.providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {providerNames[p.id]}
                </option>
              ))}
            </select>
          </label>
        </div>
        {provider === "openai_compatible" && (
          <label>
            {t("preset")}
            <select
              value={preset}
              onChange={(e) => {
                setPreset(e.target.value);
                setThinking("");
              }}
            >
              <option value="">{t("custom")}</option>
              {Object.keys(providers.presets).map((p) => (
                <option value={p} key={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="stack" key={provider + preset}>
          <label>
            {t("endpoint")}
            <input
              name="endpoint"
              defaultValue={endpoint}
              type="url"
              required
              placeholder="https://example.org/v1"
            />
          </label>
          {(hasModel || provider === "deepl") && (
            <label>
              {t(provider === "deepl" ? "modelType" : "model")}
              <input
                name="model"
                defaultValue={model}
                required={hasModel}
                placeholder={provider === "deepl" ? t("inherit") : undefined}
              />
            </label>
          )}
          {["azure_mt", "tencent_mt", "bing"].includes(provider) && (
            <label>
              {t("region")}
              <input
                name="region"
                defaultValue={useOld ? existing.options.region || "" : ""}
                placeholder={provider === "tencent_mt" ? "ap-guangzhou" : "eastasia"}
              />
            </label>
          )}
          {["azure_openai", "anthropic"].includes(provider) && (
            <label>
              {t("apiVersion")}
              <input
                name="api_version"
                defaultValue={useOld ? existing.options.api_version || "" : ""}
                placeholder={provider === "anthropic" ? "2023-06-01" : "2024-10-21"}
              />
            </label>
          )}
          {existing && (
            <label>
              {t("key")}
              <select value={keyAction} onChange={(e) => setKeyAction(e.target.value)}>
                <option value="keep">{t("keep")}</option>
                <option value="replace">{t("replace")}</option>
                <option value="clear">{t("clearKey")}</option>
              </select>
            </label>
          )}
          {keyAction === "replace" && (
            <label>
              {t("key")}
              <input name="key" autoComplete="off" type="password" required={!!existing} />
              <small>{t("keyStorage")}</small>
            </label>
          )}
          {levels.length > 0 && (
            <div className={deepseek ? "two" : "stack"}>
              {deepseek && (
                <label>
                  {t("thinking")}
                  <select name="thinking" value={thinking} onChange={(e) => setThinking(e.target.value)}>
                    <option value="">{t("inherit")}</option>
                    <option value="enabled">{t("on")}</option>
                    <option value="disabled">{t("off")}</option>
                  </select>
                </label>
              )}
              {(!deepseek || thinking !== "disabled") && (
                <label>
                  {t("effort")}
                  <select name="effort" defaultValue={savedEffort || ""}>
                    <option value="">{t("inherit")}</option>
                    {savedEffort && !levels.includes(savedEffort) && <option>{savedEffort}</option>}
                    {levels.map((level) => (
                      <option key={level} value={level}>
                        {level}
                      </option>
                    ))}
                  </select>
                  {!deepseek && <small>{t("effortHint")}</small>}
                </label>
              )}
            </div>
          )}
        </div>
        <div className="three">
          <label>
            {t("qps")}
            <input
              type="number"
              name="qps"
              min="0.01"
              max={10000}
              step="any"
              defaultValue={existing?.qps || 4}
              required
            />
          </label>
          <label>
            {t("concurrency")}
            <input
              type="number"
              name="concurrency"
              min={1}
              max={256}
              defaultValue={existing?.concurrency || 4}
              required
            />
          </label>
          <label>
            {t("timeoutLabel")}
            <input
              type="number"
              name="timeout_sec"
              min="0.1"
              max={1800}
              step="any"
              defaultValue={existing?.timeout_sec || 60}
              required
            />
          </label>
        </div>
        <details className="advanced-provider">
          <summary className="toggle">{t("providerAdvanced")}</summary>
          <div className="stack" key={provider + preset}>
            <div className="two">
              <label>
                {t("retryLimit")}
                <input
                  type="number"
                  name="retry_limit"
                  min={0}
                  max={10}
                  defaultValue={existing?.retry_limit ?? 2}
                  required
                />
              </label>
              <label>
                {t("retryBudget")}
                <input
                  type="number"
                  name="retry_budget_sec"
                  min={0.01}
                  max={3600}
                  step="any"
                  defaultValue={existing?.retry_budget_sec ?? 180}
                  required
                />
              </label>
            </div>
            <div className="two">
              <label>
                {t("quotaGroup")}
                <input
                  name="quota_group"
                  defaultValue={useOld ? existing.quota_group || "" : ""}
                  placeholder={t("auto")}
                />
              </label>
              <div>
                <label>
                  {t("contextTokens")}
                  <input
                    type="number"
                    name="context_tokens"
                    aria-describedby={contextHint}
                    min={1}
                    max={10000000}
                    defaultValue={useOld ? (existing.options.context_tokens ?? "") : ""}
                    placeholder={t("inherit")}
                  />
                </label>
                <small id={contextHint}>{t("contextBudget")}</small>
              </div>
            </div>
            {isLLM && (
              <div className="two">
                <label>
                  {t("maxTokens")}
                  <input
                    type="number"
                    name="max_tokens"
                    min={1}
                    max={1000000}
                    defaultValue={useOld ? (existing.options.max_tokens ?? "") : ""}
                    placeholder={t("inherit")}
                  />
                </label>
                <label>
                  {t("temperature")}
                  <input
                    type="number"
                    name="temperature"
                    min={0}
                    max={2}
                    step="any"
                    defaultValue={useOld ? (existing.options.temperature ?? "") : ""}
                    placeholder={t("inherit")}
                  />
                </label>
              </div>
            )}
            {isLLM && (
              <label className="check">
                <input
                  type="checkbox"
                  name="compact_json"
                  defaultChecked={useOld && existing.options.compact_json}
                />
                {t("compactJson")}
              </label>
            )}
            <label className="check">
              <input
                type="checkbox"
                name="http2"
                defaultChecked={useOld ? existing.options.http2 : true}
              />
              {t("http2")}
            </label>
          </div>
        </details>
        <div className="row wrap">
          <label className="check">
            <input type="checkbox" name="default" defaultChecked={!Object.keys(profiles).length} />
            {t("makeDefault")}
          </label>
          {["openai_compatible", "azure_openai"].includes(provider) && defaults?.json_mode !== false && (
            <label className="check">
              <input type="checkbox" name="json_mode" defaultChecked={!!existing?.options.json_mode} />
              {t("jsonMode")}
            </label>
          )}
        </div>
        {issue && (
          <div role="alert" className="problem">
            {issue}
          </div>
        )}
        <footer className="row end">
          {existing && (
            <button type="button" className="secondary" onClick={close}>
              {t("cancel")}
            </button>
          )}
          <button className="action" disabled={saving}>
            {t("save")}
          </button>
        </footer>
      </form>
    </Dialog>
  );
}

export function ProfilePage({
  profiles,
  edit,
  refresh,
  primary,
  error,
}: {
  profiles: Profiles;
  edit: (name: string) => void;
  refresh: () => void;
  primary: string | null;
  error: (e: unknown) => void;
}) {
  const { t } = useTranslation();
  const confirm = useConfirm();
  const [busy, setBusy] = useState("");
  const [results, setResults] = useState<Record<string, string>>({});
  async function test(name: string) {
    setBusy(name);
    try {
      const result = await api<{ error: string | null; elapsed_ms: number }>(
        `profiles/${name}/test`,
        "POST",
      );
      setResults((prev) => ({
        ...prev,
        [name]: result.error ? t(result.error) : `${t("tested")} · ${result.elapsed_ms} ms`,
      }));
    } catch (e) {
      error(e);
    } finally {
      setBusy("");
    }
  }
  async function remove(name: string) {
    if (await confirm(t("confirmDelete"), t("delete"))) {
      try {
        await api("profiles/" + name, "DELETE");
        refresh();
      } catch (e) {
        error(e);
      }
    }
  }
  return (
    <>
      <div className="page-heading row spread wrap">
        <div>
          <h1>{t("profiles")}</h1>
          <p>{t("providerHelp")}</p>
        </div>
        <button className="action" onClick={() => edit("")}>
          <Plus />
          {t("addProfile")}
        </button>
      </div>
      {!Object.keys(profiles).length && (
        <div className="panel empty">
          <Globe />
          <h3>{t("firstRun")}</h3>
          <p>{t("firstRunHelp")}</p>
        </div>
      )}
      {Object.entries(profiles).map(([name, profile]) => (
        <section className="panel provider-row" key={name}>
          <div className="grow">
            <div className="row">
              <h2>{name}</h2>
              {primary === name && <small className="tag">{t("default")}</small>}
            </div>
            <p>
              {profile.model || profile.provider} · {profile.endpoint}
            </p>
            <small>
              {t(profile.has_api_key ? "hasKey" : "noKey")} · {profile.qps} QPS · {t("concurrency")}{" "}
              {profile.concurrency}
            </small>
          </div>
          {results[name] && <small role="status">{results[name]}</small>}
          <div className="row">
            <button className="secondary compact" disabled={!!busy} onClick={() => test(name)}>
              {busy === name ? <LoaderCircle className="spin" /> : <Zap />}
              {t("test")}
            </button>
            <button className="icon" aria-label={t("edit")} onClick={() => edit(name)}>
              <Pencil />
            </button>
            <button className="icon" aria-label={t("delete")} onClick={() => remove(name)}>
              <Trash2 />
            </button>
          </div>
        </section>
      ))}
    </>
  );
}

export function CachePage({ error }: { error: (e: unknown) => void }) {
  const { t } = useTranslation();
  const confirm = useConfirm();
  const [stats, setStats] = useState<Record<string, number>>();
  const [waiting, setWaiting] = useState(false);
  async function refresh(action?: "clear" | "vacuum") {
    if (action === "clear" && !(await confirm(t("confirmClear")))) return;
    setWaiting(true);
    try {
      if (action) await api("cache/" + action, "POST");
      setStats(await api("cache"));
    } catch (e) {
      error(e);
    } finally {
      setWaiting(false);
    }
  }
  useEffect(() => {
    void refresh();
  }, []);
  return (
    <>
      <div className="page-heading">
        <h1>{t("cache")}</h1>
        <p>{t("cacheHelp")}</p>
      </div>
      <section className="panel cache">
        <div className="row spread">
          <Database />
          <button className="link" disabled={waiting} onClick={() => refresh()}>
            {t("refresh")}
          </button>
        </div>
        {stats && (
          <div className="metrics">
            {(["entries", "bytes", "file_bytes", "target_bytes"] as const).map((key, i) => (
              <div key={key}>
                <small>{t(["entries", "bytes", "file", "target"][i])}</small>
                <strong>{key === "entries" ? stats[key] : formatSize(stats[key])}</strong>
              </div>
            ))}
          </div>
        )}
        <div className="row wrap">
          <button className="secondary" disabled={waiting} onClick={() => refresh("vacuum")}>
            {t("vacuum")}
          </button>
          <button className="secondary danger" disabled={waiting} onClick={() => refresh("clear")}>
            {t("clearCache")}
          </button>
        </div>
      </section>
    </>
  );
}
