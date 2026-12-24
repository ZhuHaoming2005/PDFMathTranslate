import { describe, expect, it } from "vitest";
import { mergePage, updateJob, type Job } from "./api";
import { mappedViews, pageForView, visibleRange } from "./mapping";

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
  it("bounds both ends and overscans one page", () => {
    expect(visibleRange(1000, 0, 800, 900, 0)).toEqual({ first: 0, last: 1 });
    expect(visibleRange(1000, 0, 800, 900)).toEqual({ first: 0, last: 2 });
    expect(visibleRange(1000, 900, 800, 900)).toEqual({ first: 0, last: 3 });
    expect(visibleRange(1000, 899100, 800, 900)).toEqual({ first: 998, last: 1000 });
    expect(visibleRange(12, -1500, 800, 900)).toEqual({ first: 0, last: 2 });
    expect(visibleRange(12, 19900, 800, 900)).toEqual({ first: 10, last: 12 });
    expect(visibleRange(0, 3000, 800, 900)).toEqual({ first: 0, last: 0 });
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
