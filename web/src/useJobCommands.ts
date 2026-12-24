import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, id, type Job } from "./api";

/** Preserve unacknowledged retry keys even when the user filters jobs or switches tabs. */
export function useJobCommands(accept: (job: Job) => void, error: (e: unknown) => void) {
  const { t } = useTranslation();
  const keys = useRef(new Map<string, string>());
  const [pending, setPending] = useState<ReadonlySet<string>>(() => new Set());

  async function retry(jobId: string): Promise<Job | undefined> {
    const route = `jobs/${jobId}/retry`;
    const key = keys.current.get(jobId) ?? id();
    keys.current.set(jobId, key);
    try {
      return await api<Job>(route, "POST", undefined, key);
    } catch (e) {
      if (!(e instanceof ApiError) || e.message !== "profile_changed") throw e;
      const { previous, current } = e.body;
      if (confirm(`${t("confirmRetry")}\n${JSON.stringify(previous)}\n→ ${JSON.stringify(current)}`))
        return api<Job>(route + "?confirm_change=true", "POST", undefined, key);
    }
  }

  async function command(jobId: string, action: "retry" | "cancel") {
    if (pending.has(jobId)) return;
    setPending((prev) => new Set(prev).add(jobId));
    try {
      const result =
        action === "retry" ? await retry(jobId) : await api<Job>(`jobs/${jobId}/cancel`, "POST");
      keys.current.delete(jobId);
      if (result) accept(result);
    } catch (e) {
      error(e);
    } finally {
      setPending((prev) => {
        const next = new Set(prev);
        next.delete(jobId);
        return next;
      });
    }
  }

  return { pending, command };
}
