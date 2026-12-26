import { expect, it } from "vitest";
import type { Job } from "./api";
import { mergePage, removeJob, refreshHistory, updateJob } from "./history";

it("keeps terminal jobs when a stale list arrives after the SSE event", () => {
  const latest = { id: "a", seq: 10, status: "completed" } as Job;
  expect(updateJob([latest], { ...latest, seq: 9, status: "running" })).toEqual([latest]);
  expect(updateJob([], latest)).toEqual([latest]);
});

it("refreshes the extra boundary row only when it is already displayed", () => {
  const rows = Array.from(
    { length: 101 },
    (_, i) => ({ id: String(i), seq: 1, created_at: 200 - i }) as Job,
  );
  const first = mergePage({ jobs: [] }, rows);
  expect(first.jobs).toHaveLength(100);
  const loaded = mergePage(first, rows.slice(100), first.before);
  const expired = { ...rows[100], seq: 2, expired: true };
  const page = [...rows.slice(0, 100), expired];
  const next = refreshHistory(loaded, page, new Set(rows.map((job) => job.id)));
  expect(next.jobs.at(-1)).toBe(expired);
  expect(next.before).toBeUndefined();
  expect(mergePage(next, rows).jobs.at(-1)).toBe(expired);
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
