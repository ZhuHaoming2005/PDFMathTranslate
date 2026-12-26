import type { Job } from "./api";

export function updateJob(jobs: Job[], next: Job): Job[] {
  const found = jobs.find((j) => j.id === next.id);
  if (!found) return [next, ...jobs];
  return next.seq > found.seq ? jobs.map((j) => (j.id === next.id ? next : j)) : jobs;
}

export interface HistoryPage {
  jobs: Job[];
  before?: string;
}

export const pageSize = 100;

export function removeJob(previous: HistoryPage, id: string): HistoryPage {
  const jobs = previous.jobs.filter((job) => job.id !== id);
  return { jobs, before: previous.before === id ? jobs.at(-1)?.id : previous.before };
}

// A fresh first page only proves absence within the range it covers. Retain
// older pages and jobs added after the refresh started.
export function refreshHistory(previous: HistoryPage, incoming: Job[], known: Set<string>): HistoryPage {
  const latest = new Set(incoming.map((job) => job.id));
  const boundary = incoming[pageSize];
  const jobs = previous.jobs.filter(
    (job) =>
      !known.has(job.id) ||
      latest.has(job.id) ||
      (boundary &&
        (job.created_at < boundary.created_at ||
          (job.created_at === boundary.created_at && job.id < boundary.id))),
  );
  const before =
    previous.before && jobs.some((job) => job.id === previous.before) ? previous.before : undefined;
  return mergePage({ jobs, before }, incoming);
}

export function mergePage(previous: HistoryPage, incoming: Job[], before?: string): HistoryPage {
  // The extra row detects whether there is another page. Keep the furthest cursor
  // when a background refresh overlaps jobs that have already been loaded.
  if (before && before !== previous.before) return previous;
  const index = new Map(previous.jobs.map((job) => [job.id, job]));
  const next = incoming[pageSize];
  const overlap = next && index.has(next.id);
  // The extra row is also part of the response validator. If it is already
  // visible, apply its updates before a later poll can return 304.
  const page = incoming.slice(0, overlap ? pageSize + 1 : pageSize);
  for (const job of page) {
    const known = index.get(job.id);
    if (!known || known.seq < job.seq) index.set(job.id, job);
  }
  const jobs = [...index.values()].sort(
    (a, b) => b.created_at - a.created_at || b.id.localeCompare(a.id),
  );
  return {
    jobs,
    before: !before && overlap ? previous.before : next ? incoming[pageSize - 1].id : undefined,
  };
}
