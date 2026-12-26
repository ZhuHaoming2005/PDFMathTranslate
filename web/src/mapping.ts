import type { Job, View } from "./api";

export interface PageTarget {
  page: number;
  side: "left" | "right" | "full";
}

function comparisonPages(job: Job) {
  const useMono =
    job.page_map.some((m) => m.artifact_kind === "mono") ||
    (!job.page_map.length && job.manifest.some((a) => a.kind === "mono"));
  const kind = useMono ? "mono" : "dual";
  const entries = job.page_map.filter((m) => m.artifact_kind === kind);
  return { kind, entries } as const;
}

export function mappedViews(job: Job) {
  const { kind, entries } = comparisonPages(job);
  return {
    kind,
    original: entries.map((m) => ({ page: m.source_page, side: "full" as const })),
    translated: entries.map((m) => ({ page: m.artifact_page, side: m.side })),
  } as const;
}

export function reviewIndex(job: Job) {
  return new Map(comparisonPages(job).entries.map((item, index) => [item.source_page, index + 1]));
}

export function reviewTargets(index: ReadonlyMap<number, number>, warning: Job["warnings"][number]) {
  const pages = new Set(warning.pages);
  for (const id of warning.paragraphs) {
    const match = /^\d+:(\d+):\d+$/.exec(id);
    if (match) pages.add(Number(match[1]));
  }
  // Unlike a view switch, review must never jump to a neighbouring retained page.
  const targets = [];
  for (const page of pages) {
    const position = index.get(page);
    if (position) targets.push({ page, index: position });
  }
  return targets.sort((a, b) => a.index - b.index);
}

// Estimate unseen sheets with the first page. Reading a page refines its own
// dimensions without prefetching every page in a range-loaded document.
export function pageOffsets(
  count: number,
  width: number,
  fallback: number,
  measured: Map<number, number>,
) {
  const offsets = [0];
  for (let i = 0; i < count; i++) {
    offsets.push(offsets[i] + Math.max(1, Math.round(width * (measured.get(i) ?? fallback))) + 16);
  }
  return offsets;
}

export function pagePosition(offsets: number[], top: number) {
  let low = 0,
    high = offsets.length - 1;
  if (!high || top <= 0) return 0;
  if (top >= offsets[high]) return high;
  while (low + 1 < high) {
    const mid = Math.floor((low + high) / 2);
    if (offsets[mid] <= top) low = mid;
    else high = mid;
  }
  return low + (top - offsets[low]) / (offsets[high] - offsets[low]);
}

export function pageTop(offsets: number[], position: number) {
  const last = offsets.length - 1;
  if (position >= last) return offsets[last];
  const page = Math.floor(Math.max(0, position));
  return offsets[page] + (offsets[page + 1] - offsets[page]) * Math.max(0, position - page);
}

export function visibleRange(offsets: number[], position: number, height: number, overscan = 1) {
  const count = offsets.length - 1;
  const top = Math.max(0, Math.min(position, offsets[count] - height));
  const first = Math.max(0, Math.floor(pagePosition(offsets, top)) - overscan);
  return { first, last: Math.min(count, Math.ceil(pagePosition(offsets, top + height)) + overscan) };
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
