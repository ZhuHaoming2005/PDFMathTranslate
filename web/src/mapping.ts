import type { Job, View } from "./api";

export interface PageTarget {
  page: number;
  side: "left" | "right" | "full";
}

export function mappedViews(job: Job) {
  const useMono =
    job.page_map.some((m) => m.artifact_kind === "mono") ||
    (!job.page_map.length && job.manifest.some((a) => a.kind === "mono"));
  const kind = useMono ? "mono" : "dual";
  const entries = job.page_map.filter((m) => m.artifact_kind === kind);
  return {
    kind,
    original: entries.map((m) => ({ page: m.source_page, side: "full" as const })),
    translated: entries.map((m) => ({ page: m.artifact_page, side: m.side })),
  } as const;
}

export function visibleRange(
  length: number,
  position: number,
  height: number,
  stride: number,
  overscan = 1,
) {
  // Elastic scrolling and a zoom change can briefly report a position outside the document.
  const top = Math.max(0, Math.min(position, length * stride - height));
  const first = Math.max(0, Math.floor(top / stride) - overscan);
  return { first, last: Math.min(length, Math.ceil((top + height) / stride) + overscan) };
}

/** Resolve one-based view positions via source pages, including both pages of a dual pair. */
export function pageForView(job: Job, previous: View, page: number, next: View) {
  if (previous === next) return page;
  const comparable = mappedViews(job);
  const alternating = job.options.dual_layout === "alternating";
  let source: number | undefined;
  if (previous === "source") source = page;
  else if (previous === "compare") source = comparable.original[page - 1]?.page;
  else
    source = job.page_map.find(
      (m) =>
        m.artifact_kind === previous &&
        (alternating && previous === "dual"
          ? Math.ceil(m.artifact_page / 2) === Math.ceil(page / 2)
          : m.artifact_page === page),
    )?.source_page;
  if (!source) return 1;
  if (next === "source") return source;
  const kind = next === "compare" ? comparable.kind : next;
  const entries = job.page_map.filter((m) => m.artifact_kind === kind);
  if (!entries.length) return 1;
  // The full original may be showing an omitted page. Prefer the next retained page.
  const target = entries.find((m) => m.source_page >= source) ?? entries[entries.length - 1];
  if (next === "compare") return entries.indexOf(target) + 1;
  if (next === "dual" && alternating) return 2 * Math.ceil(target.artifact_page / 2) - 1;
  return target.artifact_page;
}
