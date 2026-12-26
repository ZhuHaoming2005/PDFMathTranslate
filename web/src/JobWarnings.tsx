import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { BookOpen, ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from "lucide-react";
import type { Job } from "./api";
import { reviewIndex, reviewTargets } from "./mapping";

type Warning = Job["warnings"][number];

export function WarningText({ warning }: { warning: Warning }) {
  const { t, i18n } = useTranslation();
  const { page_ranges: ranges, page_count: count = 0, detail } = warning;
  let text = detail;
  if (ranges?.length) {
    const artifact = detail.split(":", 1)[0];
    const kind = artifact === "mono" || artifact === "dual" ? t(artifact) : "";
    const preview = ranges.map(([a, b]) => (a === b ? String(a) : a + "–" + b));
    if (ranges.reduce((sum, [a, b]) => sum + b - a + 1, 0) < count) preview.push("…");
    const isPageList = [
      "sparse_text",
      "untranslated_scans",
      "links_incomplete",
      "artifact_unverified",
    ].includes(warning.code);
    text = [kind || (isPageList ? "" : detail), preview.join(i18n.language === "zh" ? "、" : ", ")]
      .filter(Boolean)
      .join(" · ");
  }
  return (
    <>
      {t(warning.code)} {text}
      {count > 2 && <> · {t("warningPages", { count })}</>}
    </>
  );
}

function Paragraphs({ ids }: { ids: string[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  if (!ids.length) return null;
  if (ids.length <= 4) return <p>{ids.join(" · ")}</p>;
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{t("warningParagraphs", { count: ids.length })}</summary>
      {open && <p>{ids.join(" · ")}</p>}
    </details>
  );
}

const reviewSize = 20;

function ReviewPages({
  index,
  warning,
  review,
}: {
  index: ReadonlyMap<number, number>;
  warning: Warning;
  review: (page: number) => void;
}) {
  const { t } = useTranslation();
  const targets = useMemo(() => reviewTargets(index, warning), [index, warning]);
  const [offset, setOffset] = useState(0);
  if (!targets.length) return null;
  const last = Math.floor((targets.length - 1) / reviewSize) * reviewSize;
  const start = Math.min(offset, last);
  const end = Math.min(start + reviewSize, targets.length);
  return (
    <>
      {last > 0 && (
        <div className="row review-nav">
          <button
            className="icon"
            aria-label={t("firstGroup")}
            disabled={!start}
            onClick={() => setOffset(0)}
          >
            <ChevronsLeft />
          </button>
          <button
            className="icon"
            aria-label={t("previousGroup")}
            disabled={!start}
            onClick={() => setOffset(start - reviewSize)}
          >
            <ChevronLeft />
          </button>
          <small aria-live="polite">
            {start + 1}–{end} / {targets.length}
          </small>
          <button
            className="icon"
            aria-label={t("nextGroup")}
            disabled={start === last}
            onClick={() => setOffset(end)}
          >
            <ChevronRight />
          </button>
          <button
            className="icon"
            aria-label={t("lastGroup")}
            disabled={start === last}
            onClick={() => setOffset(last)}
          >
            <ChevronsRight />
          </button>
        </div>
      )}
      <div className="row wrap review-pages" key={start}>
        {targets.slice(start, end).map(({ page, index }) => (
          <button className="secondary compact" key={page} onClick={() => review(index)}>
            <BookOpen />
            {t("reviewPage", { page })}
          </button>
        ))}
      </div>
    </>
  );
}

export function JobWarnings({ job, review }: { job: Job; review?: (page: number) => void }) {
  const enabled = !!review && job.warnings.length > 0;
  const index = useMemo(() => (enabled ? reviewIndex(job) : null), [job, enabled]);
  return job.warnings.map((warning, i) => (
    <div className="warning" key={warning.code + i}>
      <strong>
        <WarningText warning={warning} />
      </strong>
      <Paragraphs ids={warning.paragraphs} />
      {index && review && <ReviewPages index={index} warning={warning} review={review} />}
    </div>
  ));
}
