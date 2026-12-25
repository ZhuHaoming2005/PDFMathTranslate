import { describe, expect, it } from "vitest";
import { mergePage, removeJob, refreshHistory, updateJob, type Job } from "./api";
import { mappedViews, pageForView, visibleRange, pageOffsets, pageTop, pagePosition } from "./mapping";

describe("virtual reader", () => {
  it("uses the mono mapping and selected original pages", () => {
    const job = {
      manifest: [{ kind: "mono" }, { kind: "dual" }],
      page_map: [
        { artifact_kind: "mono", source_page: 4, artifact_page: 1, side: "full" },
        { artifact_kind: "dual", source_page: 4, artifact_page: 2, side: "full" },
      ],
    } as Job;
    const result = mappedViews(job);
    expect(result.original).toEqual([{ page: 4, side: "full" }]);
    expect(result.translated).toEqual([{ page: 1, side: "full" }]);
  });
  it("cropped dual fallback is disabled without a mapping", () => {
    const job = {
      manifest: [{ kind: "dual" }],
      page_map: [{ artifact_kind: "dual", source_page: 9, artifact_page: 3, side: "right" }],
    } as Job;
    expect(mappedViews(job).translated).toEqual([{ page: 3, side: "right" }]);
    expect(mappedViews({ ...job, page_map: [] }).original).toHaveLength(0);
  });
  it("anchors each pane to the same page fraction across orientation and zoom changes", () => {
    const sizes = new Map([
      [1, 0.5],
      [2, 2],
    ]);
    const left = pageOffsets(4, 600, 1.25, sizes);
    const right = pageOffsets(4, 430, 1.25, sizes);
    expect(left).toEqual([0, 766, 1082, 2298, 3064]);
    expect(visibleRange(left, 766, 320, 0)).toEqual({ first: 1, last: 3 });
    for (const position of [0, 1, 1.25, 2.7, 3, 3.9]) {
      const logical = pagePosition(left, pageTop(left, position));
      expect(pagePosition(right, pageTop(right, logical))).toBeCloseTo(position);
    }
    expect(pagePosition(left, -15)).toBe(0);
    expect(pagePosition(left, 4000)).toBe(4);
  });
  it("bounds both ends and overscans one page", () => {
    expect(visibleRange(pageOffsets(1000, 884, 1, new Map()), 0, 800, 0)).toEqual({ first: 0, last: 1 });
    expect(visibleRange(pageOffsets(1000, 884, 1, new Map()), 0, 800)).toEqual({ first: 0, last: 2 });
    expect(visibleRange(pageOffsets(1000, 884, 1, new Map()), 900, 800)).toEqual({ first: 0, last: 3 });
    expect(visibleRange(pageOffsets(1000, 884, 1, new Map()), 899100, 800)).toEqual({
      first: 998,
      last: 1000,
    });
    expect(visibleRange(pageOffsets(12, 884, 1, new Map()), -1500, 800)).toEqual({ first: 0, last: 2 });
    expect(visibleRange(pageOffsets(12, 884, 1, new Map()), 19900, 800)).toEqual({ first: 10, last: 12 });
    expect(visibleRange(pageOffsets(0, 884, 1, new Map()), 3000, 800)).toEqual({ first: 0, last: 0 });
  });
});
it("keeps terminal jobs when a stale list arrives after the SSE event", () => {
  const latest = { id: "a", seq: 10, status: "completed" } as Job;
  expect(updateJob([latest], { ...latest, seq: 9, status: "running" })).toEqual([latest]);
  expect(updateJob([], latest)).toEqual([latest]);
});

it("preserves the source page across selected, alternating and dual-only views", () => {
  const job = {
    manifest: [{ kind: "dual" }],
    options: { dual_layout: "alternating" },
    page_map: [
      { source_page: 2, artifact_kind: "dual", artifact_page: 2, side: "full" },
      { source_page: 5, artifact_kind: "dual", artifact_page: 4, side: "full" },
    ],
  } as Job;
  expect(pageForView(job, "compare", 2, "source")).toBe(5);
  expect(pageForView(job, "compare", 2, "dual")).toBe(3);
  expect(pageForView(job, "dual", 3, "source")).toBe(5);
  expect(pageForView(job, "dual", 4, "compare")).toBe(2);
  expect(pageForView(job, "source", 3, "compare")).toBe(2);
  expect(pageForView(job, "source", 8, "dual")).toBe(3);
  expect(pageForView({ ...job, page_map: [] }, "source", 5, "dual")).toBe(1);
});

it("keeps paged job history stable across a refresh and a concurrent event", () => {
  const rows = Array.from(
    { length: 130 },
    (_, i) => ({ id: String(200 - i), seq: 1, created_at: 200 - i }) as Job,
  );
  const first = mergePage({ jobs: [] }, rows.slice(0, 101));
  expect(first.jobs).toHaveLength(100);
  expect(first.before).toBe("101");
  const fresh = { ...rows[0], seq: 2, status: "completed" as const };
  const older = mergePage(
    { ...first, jobs: updateJob(first.jobs, fresh) },
    rows.slice(100),
    first.before,
  );
  expect(older.before).toBeUndefined();
  const refreshed = mergePage(older, rows.slice(0, 101));
  expect(refreshed.jobs).toHaveLength(130);
  expect(refreshed.jobs[0].seq).toBe(2);
  expect(refreshed.before).toBeUndefined();
  expect(first.jobs[0].seq).toBe(1);
});

it("replaces a deleted cursor and reconciles other clients' deletions without dropping newer jobs", () => {
  const rows = Array.from(
    { length: 130 },
    (_, i) => ({ id: String(200 - i), seq: 1, created_at: 200 - i }) as Job,
  );
  const first = mergePage({ jobs: [] }, rows);
  const trimmed = removeJob(first, first.before!);
  expect(trimmed.before).toBe("102");
  const recent = { ...rows[0], id: "new", created_at: 201 };
  const incoming = rows.filter((row) => row !== rows[1] && row !== rows[99]);
  const latest = refreshHistory(
    { jobs: [recent, ...trimmed.jobs], before: trimmed.before },
    incoming,
    new Set(trimmed.jobs.map((job) => job.id)),
  );
  expect(latest.jobs[0]).toBe(recent);
  expect(latest.jobs).not.toContain(rows[1]);
  expect(latest.jobs).not.toContain(rows[99]);
  expect(latest.before).toBe("99");
});
