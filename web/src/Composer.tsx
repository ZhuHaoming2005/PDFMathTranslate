import { useRef, useState, type ChangeEvent } from "react";
import { useTranslation } from "react-i18next";
import {
  ArrowLeftRight,
  ChevronDown,
  FileText,
  Files,
  Columns2,
  Plus,
  X,
  Upload,
  BookOpen,
  Languages,
  ChevronRight,
  LoaderCircle,
} from "lucide-react";
import { api, formatSize, id, type Job, type Profiles, type System } from "./api";
import { languages } from "./i18n";
import { Callout, UploadIllustration } from "./shared";

interface Props {
  profiles: Profiles;
  system: System;
  admin: boolean;
  addProfile: () => void;
  accept: (job: Job) => void;
  error: (e: unknown) => void;
}

export function Composer({ profiles, system, admin, addProfile, accept, error }: Props) {
  const { t } = useTranslation();
  const { defaults } = system;
  const [items, setItems] = useState<{ file: File; key: string }[]>([]);
  const [dragging, setDragging] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [batch, setBatch] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const [from, setFrom] = useState(defaults.lang_in);
  const [to, setTo] = useState(defaults.lang_out);
  const [profile, setProfile] = useState("");
  const [term, setTerm] = useState(defaults.term_profile || "");
  const [mode, setMode] = useState("both");
  const [layout, setLayout] = useState("side_by_side");
  const [pages, setPages] = useState("");
  const [partSize, setPartSize] = useState("");
  const [minimum, setMinimum] = useState("5");
  const [selected, setSelected] = useState(false);
  const [first, setFirst] = useState(false);
  const [strict, setStrict] = useState(false);
  const [noCache, setNoCache] = useState(false);
  const [ocr, setOcr] = useState("auto");
  const [extract, setExtract] = useState(false);
  const [glossary, setGlossary] = useState<File>();
  const input = useRef<HTMLInputElement>(null);
  const csv = useRef<HTMLInputElement>(null);
  const names = Object.keys(profiles);
  const provider = profiles[profile] ? profile : defaults.profile || names[0];
  const current = profiles[provider];
  const choices = Array.from(new Set([...Object.keys(languages), from, to]));
  const llms = names.filter((name) =>
    ["openai_compatible", "anthropic", "azure_openai"].includes(profiles[name].provider),
  );

  function add(files: FileList | null) {
    if (!files || submitting) return;
    if (!items.length) setBatch("");
    const additions: typeof items = [];
    for (const file of files) {
      if (!file.name.toLowerCase().endsWith(".pdf") || !file.size) error(new Error("invalid_pdf"));
      else if (file.size > system.max_upload_bytes) error(new Error("upload_too_large"));
      else additions.push({ file, key: id() });
    }
    setItems((prev) => [...prev, ...additions]);
  }
  function selectFiles(e: ChangeEvent<HTMLInputElement>) {
    add(e.target.files);
    e.target.value = "";
  }
  async function submit() {
    if (submitting || !items.length || !current) return;
    setSubmitting(true);
    // Failed files remain in the form, even if just one entry from a batch
    // needs resubmitting. Keep the original group and each idempotency key.
    const batchId = batch || (items.length > 1 ? id() : "");
    setBatch(batchId);
    try {
      for (const item of items) {
        const body = new FormData();
        body.append("file", item.file);
        if (glossary) body.append("glossary", glossary);
        if (batchId) body.append("batch_id", batchId);
        body.append(
          "options",
          JSON.stringify({
            profile: provider,
            lang_in: from,
            lang_out: to,
            output: mode,
            dual_layout: layout,
            pages: pages.trim() || null,
            only_selected: !!pages.trim() && selected,
            pages_per_part: partSize ? Number(partSize) : null,
            min_text_length: Number(minimum || "5"),
            translation_first: first,
            ocr,
            extract_terms: extract,
            term_profile: extract ? term || null : null,
            no_cache: noCache,
            strict,
          }),
        );
        try {
          const job = await api<Job>("jobs", "POST", body, item.key);
          accept(job);
          setItems((prev) => prev.filter((i) => i.key !== item.key));
        } catch (e) {
          error(e);
        }
      }
    } finally {
      setSubmitting(false);
    }
  }
  const termProfile = term ? profiles[term] : current;
  return (
    <>
      <div className="page-heading">
        <h1>{t("title")}</h1>
        <p>{t("tagline")}</p>
      </div>
      {!current && <Callout admin={admin} open={addProfile} />}
      <section className="panel composer">
        <div
          className={"upload" + (dragging ? " dragging" : "")}
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragging(false);
          }}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            add(event.dataTransfer.files);
          }}
        >
          <input
            ref={input}
            type="file"
            hidden
            accept=".pdf,application/pdf"
            multiple
            onChange={selectFiles}
            data-testid="pdf-input"
          />
          {!items.length ? (
            <div className="upload-inner">
              <UploadIllustration />
              <h2>{t("drop")}</h2>
              <p>{t("multiple", { size: formatSize(system.max_upload_bytes) })}</p>
              <button className="secondary" onClick={() => input.current?.click()}>
                <Upload />
                {t("browse")}
              </button>
            </div>
          ) : (
            <div className="file-list">
              <div className="row spread">
                <strong>PDF · {items.length}</strong>
                <button className="link" disabled={submitting} onClick={() => setItems([])}>
                  {t("clear")}
                </button>
              </div>
              <ul>
                {items.map(({ key, file }) => (
                  <li key={key}>
                    <FileText />
                    <span>{file.name}</span>
                    <small>{formatSize(file.size)}</small>
                    <button
                      className="icon"
                      disabled={submitting}
                      onClick={() => setItems((prev) => prev.filter((x) => x.key !== key))}
                      aria-label={t("remove")}
                    >
                      <X />
                    </button>
                  </li>
                ))}
              </ul>
              <button className="secondary" disabled={submitting} onClick={() => input.current?.click()}>
                <Plus />
                {t("addMore")}
              </button>
            </div>
          )}
        </div>
        <form
          className="settings"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="language-pair">
            <label>
              {t("src")}
              <select value={from} onChange={(e) => setFrom(e.target.value)}>
                {choices.map((code) => (
                  <option key={code} value={code}>
                    {languages[code] || code}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="icon swap"
              onClick={() => {
                setTo(from);
                setFrom(to);
              }}
              aria-label={t("swap")}
            >
              <ArrowLeftRight />
            </button>
            <label>
              {t("dst")}
              <select value={to} onChange={(e) => setTo(e.target.value)}>
                {choices.map((code) => (
                  <option key={code} value={code}>
                    {languages[code] || code}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div>
            <div className="row spread">
              <label htmlFor="profile">{t("profile")}</label>
              {admin && (
                <button type="button" className="link" onClick={addProfile}>
                  <Plus />
                  {t("addProfile")}
                </button>
              )}
            </div>
            <select
              id="profile"
              value={provider || ""}
              disabled={!names.length}
              onChange={(e) => setProfile(e.target.value)}
            >
              {!names.length && <option value="">{t("firstRun")}</option>}
              {names.map((name) => (
                <option key={name} value={name}>
                  {name} · {profiles[name].model || profiles[name].provider}
                </option>
              ))}
            </select>
            {current && (
              <small className="endpoint">
                {t("endpointHint")} {current.endpoint}
              </small>
            )}
          </div>
          <fieldset>
            <legend>{t("output")}</legend>
            <div className="choices">
              {(
                [
                  ["mono", FileText],
                  ["dual", Columns2],
                  ["both", Files],
                ] as const
              ).map(([key, Icon]) => (
                <button type="button" key={key} aria-pressed={mode === key} onClick={() => setMode(key)}>
                  <Icon />
                  {t(key)}
                </button>
              ))}
            </div>
          </fieldset>
          <button
            type="button"
            className="toggle"
            onClick={() => setAdvanced(!advanced)}
            aria-expanded={advanced}
          >
            {advanced ? <ChevronDown /> : <ChevronRight />}
            {t("advanced")}
          </button>
          {advanced && (
            <div className="more">
              <div className="two">
                <label>
                  {t("pages")}
                  <input
                    value={pages}
                    placeholder={t("pageHint")}
                    onChange={(e) => setPages(e.target.value)}
                  />
                </label>
                <label>
                  OCR
                  <select value={ocr} onChange={(e) => setOcr(e.target.value)}>
                    {["auto", "off", "on"].map((value) => (
                      <option value={value} key={value}>
                        {t(value)}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <small>{t("ocrNote")}</small>
              {pages && (
                <label className="check">
                  <input
                    type="checkbox"
                    checked={selected}
                    onChange={(e) => setSelected(e.target.checked)}
                  />
                  {t("onlySelected")}
                </label>
              )}
              <div className="two">
                <label>
                  {t("pagesPerPart")}
                  <input
                    type="number"
                    min={1}
                    max={10000}
                    placeholder={t("noSplit")}
                    value={partSize}
                    onChange={(e) => setPartSize(e.target.value)}
                  />
                </label>
                <label>
                  {t("minLength")}
                  <input
                    type="number"
                    min={1}
                    max={10000}
                    value={minimum}
                    placeholder="5"
                    onChange={(e) => setMinimum(e.target.value)}
                  />
                </label>
              </div>
              {mode !== "mono" && (
                <div className="two align-end">
                  <label>
                    {t("dualLayout")}
                    <select value={layout} onChange={(e) => setLayout(e.target.value)}>
                      <option value="side_by_side">{t("side_by_side")}</option>
                      <option value="alternating">{t("alternating")}</option>
                    </select>
                  </label>
                  <label className="check field">
                    <input type="checkbox" checked={first} onChange={(e) => setFirst(e.target.checked)} />
                    {t("first")}
                  </label>
                </div>
              )}
              <div className="row wrap">
                <input
                  type="file"
                  ref={csv}
                  hidden
                  accept=".csv,text/csv"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file && (!file.size || !file.name.toLowerCase().endsWith(".csv")))
                      error(new Error("invalid_glossary"));
                    else if (file && file.size > system.max_glossary_bytes)
                      error(new Error("upload_too_large"));
                    else setGlossary(file);
                    e.target.value = "";
                  }}
                />
                <button type="button" className="secondary compact" onClick={() => csv.current?.click()}>
                  <BookOpen />
                  {glossary?.name || t("chooseGlossary")}
                </button>
                {glossary && (
                  <button
                    type="button"
                    className="icon"
                    aria-label={t("remove")}
                    onClick={() => setGlossary(undefined)}
                  >
                    <X />
                  </button>
                )}
                <label className="check">
                  <input
                    type="checkbox"
                    checked={extract}
                    onChange={(e) => setExtract(e.target.checked)}
                  />
                  {t("terms")}
                </label>
              </div>
              {extract && (
                <label>
                  {t("termProvider")}
                  <select value={term} onChange={(e) => setTerm(e.target.value)}>
                    <option value="">{t("same")}</option>
                    {llms.map((name) => (
                      <option key={name}>{name}</option>
                    ))}
                  </select>
                  <small className="endpoint">
                    {t("endpointHint")} {termProfile?.endpoint}
                  </small>
                </label>
              )}
              <div className="row wrap">
                <label className="check" title={t("strictTip")}>
                  <input type="checkbox" checked={strict} onChange={(e) => setStrict(e.target.checked)} />
                  {t("strict")}
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={noCache}
                    onChange={(e) => setNoCache(e.target.checked)}
                  />
                  {t("noCache")}
                </label>
              </div>
            </div>
          )}
          <button
            type="submit"
            className="action primary"
            disabled={
              submitting || !items.length || !current || (extract && !llms.includes(term || provider))
            }
          >
            {submitting ? <LoaderCircle className="spin" /> : <Languages />}
            {t(submitting ? "uploading" : "submit")}
            {items.length > 1 && ` (${items.length})`}
          </button>
        </form>
      </section>
    </>
  );
}
