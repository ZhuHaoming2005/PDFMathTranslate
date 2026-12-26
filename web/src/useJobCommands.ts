import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useConfirm } from "./shared";
import { api, ApiError, id, type Job } from "./api";

/** Preserve unacknowledged retry keys even when the user filters jobs or switches tabs. */
export function useJobCommands(
  accept: (job: Job) => void,
  error: (e: unknown) => void,
  remove: (id: string) => void,
  notify: (message: string) => void,
) {
  const { t } = useTranslation();
  const confirm = useConfirm();
  const keys = useRef(new Map<string, string>());
  const [pending, setPending] = useState<ReadonlySet<string>>(() => new Set());

  async function retry(jobId: string): Promise<Job | undefined> {
    const route = `jobs/${jobId}/retry`;
    const key = keys.current.get(jobId) ?? id();
    keys.current.set(jobId, key);
    let query = "";
    for (;;) {
      try {
        return await api<Job>(route + query, "POST", undefined, key);
      } catch (e) {
        if (!(e instanceof ApiError) || e.message !== "profile_changed") throw e;
        const { previous, current, profile_revision } = e.body;
        if (!profile_revision) throw e;
        const changes = JSON.stringify(previous) + "\n→ " + JSON.stringify(current);
        if (!(await confirm(t("confirmRetry") + "\n" + changes))) return;
        query =
          "?" +
          new URLSearchParams({
            confirm_change: "true",
            expected_profile_revision: profile_revision,
          });
      }
    }
  }

  async function command(jobId: string, action: "retry" | "cancel" | "delete", filename?: string) {
    if (pending.has(jobId)) return;
    setPending((prev) => new Set(prev).add(jobId));
    try {
      if (action === "delete") {
        if (!(await confirm(t("confirmDeleteJob", { name: filename }), t("delete")))) return;
        try {
          const result = await api<{ cleanup_pending: boolean } | undefined>(`jobs/${jobId}`, "DELETE");
          if (result?.cleanup_pending) notify(t("cleanupPending"));
        } catch (e) {
          if (!(e instanceof ApiError && e.code === 404)) throw e;
        }
        keys.current.delete(jobId);
        remove(jobId);
        return;
      }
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

  return { pending, command, remove, accept };
}
