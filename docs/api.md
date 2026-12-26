# HTTP API

[Home](../README.md) · [Deployment and access](deployment.md) · [Configuration](configuration.md)

The server defaults to `http://127.0.0.1:7860`. Paths below are relative to `/api/v1`. Open `/docs` on a running server for the OpenAPI reference. The API access rules also cover `/docs`, `/redoc` and `/openapi.json`. Access depends on the connection, configured tokens and browser session.

## Submit and track a job

Configure a `research` profile on the server and set `PDFTRANS_TOKEN` on the client. Local scripts can omit the Authorization header when loopback login is disabled.

```sh
base=http://127.0.0.1:7860/api/v1
curl --fail-with-body "$base/jobs" \
  -H "Authorization: Bearer $PDFTRANS_TOKEN" \
  -H 'Idempotency-Key: example-paper-1' \
  -F 'file=@paper.pdf;type=application/pdf' \
  -F 'batch_id=examples' \
  -F 'options={"profile":"research","lang_in":"en","lang_out":"zh-CN","pages":"1,3-5","output":"both","strict":true}'
```

A successful submission returns HTTP 202 and the full job snapshot, including `id`, `seq`, `status`, `options`, `profiles`, `input_manifest`, `usage`, `warnings`, `summary`, `manifest` and `page_map`. Save the returned `id` in the shell variable `job`. The first two commands below show how to start or resume a progress stream. Use the last one after the translated PDF is available.

```sh
curl -N -H "Authorization: Bearer $PDFTRANS_TOKEN" "$base/jobs/$job/events"
curl -H "Authorization: Bearer $PDFTRANS_TOKEN" -H 'Last-Event-ID: 2' \
  -N "$base/jobs/$job/events"
curl --fail-with-body -H "Authorization: Bearer $PDFTRANS_TOKEN" \
  "$base/jobs/$job/artifacts/mono" -o translated.pdf
```

### Upload fields and options

- Each multipart request contains one PDF (`file`) and optionally a CSV (`glossary`), a JSON string (`options`) and a `batch_id`. Default limits are 256 MiB for the PDF and 4 MiB for the glossary. Batch IDs allow up to 100 ASCII letters, digits, underscores and hyphens.
- The optional `Idempotency-Key` accepts up to 200 characters. Within the same role scope, resubmitting the same key, PDF, glossary and normalized options returns the existing job. A conflicting submission returns 409. Generate a random key per document and reuse it for network retries.
- `options` accepts `profile`, `lang_in`, `lang_out`, `pages`, `only_selected`, `output`, `dual_layout`, `translation_first`, `ocr`, `strict`, `no_cache`, `extract_terms`, `term_profile`, `pages_per_part` and `min_text_length`. Omitted languages and profiles inherit server defaults. Only configured profile names are accepted.
- `output` accepts `mono`, `dual` or `both`. `dual_layout` accepts `side_by_side` or `alternating`. `ocr` accepts `off`, `auto` or `on`.
- Page ranges support `1,3-5,8-` and `-3`. Set `only_selected` to omit other pages. The server sorts and merges duplicate, overlapping and adjacent bounded ranges. `3,1-2,3` and `1-3` produce the same request digest. Open ranges such as `8-` retain their start until the PDF can be checked.

### Events and states

Each server-sent event (SSE) carries a full snapshot in `data` and an increasing per-job sequence number in `id`. Start at the latest snapshot or send `Last-Event-ID` to resume. FastAPI sends a keepalive comment after 15 idle seconds. The CLI reconnects once after a dropped stream using the last accepted sequence, then polls the existing job if needed. If a write stalls for more than ten seconds, the server closes the stream. Reconnect to continue. Closing the browser leaves jobs running.

Jobs typically progress from `queued` to `running` and then `completed` or `failed`. Queued jobs can be cancelled immediately. Running jobs pass through `cancelling`. An unexpected execution failure can leave a job `interrupted`. The server never automatically repeats work that already started.

## Routes

| Method and path | Behavior |
| --- | --- |
| `GET /system` | Version, defaults, upload limits, worker readiness, generation and actual execution providers |
| `GET /providers` | Adapters, presets and configuration JSON Schema. Set `include_schema=false` to omit the schema. |
| `GET /profiles` | Approved profiles and `has_api_key`. Credentials and variable names are omitted. |
| `GET /jobs?limit=100` | Newest first by creation time and ID. Limit 500. Filter by `batch_id` and pass the last ID as `before_id` to page through older records. Include its `created_at` as `before_created_at` to keep the cursor valid even if that job is deleted. Set `compact=true` to leave page mappings, paragraph IDs and issue lists empty. Fetch individual jobs for the full details. |
| `POST /jobs` | Submit one PDF. |
| `GET /jobs/{job_id}` | Details, paragraph checks and itemized usage |
| `DELETE /jobs/{job_id}` | Local admin. Delete a terminal job and its files. Returns 204 on completion or 202 with `{"cleanup_pending": true}` if the server must retry file cleanup. |
| `GET /jobs/{job_id}/events` | SSE stream |
| `POST /jobs/{job_id}/cancel` | Local admin. Request cancellation or return the current terminal snapshot. |
| `POST /jobs/{job_id}/retry` | Local admin. Copy the input, resolve credentials again and create a job with `retry_of`. Supports `Idempotency-Key`. |
| `GET /jobs/{job_id}/artifacts/{kind}` or `HEAD /jobs/{job_id}/artifacts/{kind}` | Retrieve a valid committed `source`, `mono`, `dual` or `glossary` file. PDFs support `?inline=true` and Range. |
| `GET /batches/{batch_id}` | Total jobs, counts by status, downloads, warnings and itemized usage across the whole batch, including retries. |
| `GET /batches/{batch_id}/archive` | Streamed, uncompressed ZIP of available completed outputs, grouped by job ID. Jobs that expire during selection are skipped. Returns 404 if no output remains. |
| `PUT /profiles/{name}` | Local admin. Create or fully replace a profile. |
| `DELETE /profiles/{name}` | Local admin. Remove a profile. |
| `POST /profiles/{name}/test` | Local admin. Send a short, potentially billable request using the worker's quota. |
| `GET /cache` | Local admin. Read cache statistics. |
| `POST /cache/clear` | Local admin. Clear the cache and await memory invalidation. |
| `POST /cache/vacuum` | Local admin. Reclaim database space while the worker is idle. |

### Interpreting results

For validation failures, a 422 response may include an `errors` array with `field` and `code` for up to ten issues. Submitted values are omitted.

`GET /jobs` and `GET /jobs/{job_id}` return an `ETag`. While the same view is open, send that value in `If-None-Match` on the next GET of the same URL. On 304 keep the previous data and skip JSON parsing. On 200 replace both the snapshot and the tag. A deleted detail returns 404. Tags are scoped to the workspace instance, role, path and query, including filters and cursors. Responses retain `Cache-Control: no-store`. Keep the tag only with its view and discard it at logout.

A `null` value in `summary.failed` means verification was incomplete. Inspect `summary.failed_ids` and `warnings` for failed paragraphs or missing evidence. `usage` separates `main`, `term`, `fallback` and `retry` requests and includes `unknown_usage` and `cache_hits`. Missing provider token or character counts prevent an accurate cost calculation.

`cache_hits` counts local callbacks satisfied by reuse. A batch counts once, regardless of paragraph count. The provider's `cached_tokens` is a separate metric. With `no_cache=true`, local translation and term reuse stop, but the provider may still report cached input. See [reading usage](tokens.md#reading-usage).

`summary.style_issues`, `summary.formula_issues` and `summary.unchanged_ids` identify paragraphs with missing styles, missing formulas and unchanged responses. For example, `0:3:8` means part zero, source page three, paragraph eight. Unchanged proper names count as `skipped`. Unchanged responses with no translated paragraphs trigger `translation_unchanged`. Normal mode may return files with warnings such as `style_lost` or `formula_lost`. Strict mode returns `failed` with an empty output manifest in these cases. Forced `ocr=on` disables rich-text translation and its checks.

Each output entry has `kind`, `filename`, `size` and `pages`. The mapping `{"source_page":3,"artifact_kind":"dual","artifact_page":2,"side":"right"}` places the translation of source page three on the right of bilingual page two. The reader offers independent views when it cannot synchronize pages reliably. A valid `Range: bytes=0-131071` request returns 206. An unsatisfiable range returns 416. Downloads hold a file lease that extends briefly after each read.

`summary.number_issues` identifies paragraphs with changed numbers or repeated counts. Strict mode rejects these with `number_changed`. `summary.number_reviews` lists possible conversions, localized forms, additions or omissions that need a human decision. They generate `number_review` in either mode. Numeric checks compare quantities within each paragraph. They cannot verify mathematical equivalence or detect every change in meaning.

Warnings can carry one-based source `pages` and paragraph IDs in `paragraphs`. A warning with pages includes `page_count` and `page_ranges` in both the full job and compact list. The preview contains up to four inclusive `[first, last]` pairs, for example `[[1, 9], [15, 15]]`. If their lengths sum to less than `page_count`, the preview is truncated. Fetch the full job for the complete `pages` and `paragraphs` arrays. The reader links warnings only to exact, mapped source pages.

`mapping_unavailable` disables synchronization for the affected output. The remaining pages still undergo text checks. If the expected translation cannot be confirmed in the saved target region, normal mode reports `artifact_unverified` and `summary.verified=false`. Strict mode fails with `verification_unavailable`. A definitely empty target on a page requiring text fails in both modes.

### Deleting a job

Use **Delete job** in the workspace or call `DELETE /jobs/{job_id}`. A 409 response means the job is active (`job_active`) or the worker, a reader, a download or a retry still holds its files (`job_busy`). Close previews and allow 30 seconds after the last download or range request before trying again.

Deletion removes the record, its events, usage and idempotency binding. It also removes this job's input, glossary and output files. Batch totals reflect the remaining jobs. Previously downloaded copies, other jobs and shared translation cache entries are independent. Reusing a deleted job's key can create new paid work.

### Retrying safely

Generate a new `Idempotency-Key` for each intentional retranslation. If the response is lost, repeat the request with the same source job ID and key. A committed retry returns the existing job even after the original expires. A new retry requires a valid original. Reusing an upload key or a retry key for another job returns 409. Without a key, each successful retry creates a job.

The job captures the main and active term profile identities, presets, generation options and context limits. A change before dispatch stops the job with `profile_changed`. Credentials, quotas, timeouts, retries and HTTP transport settings remain live.

Retry returns 409 with `previous`, `current` and an opaque `profile_revision` when the settings differ or the original snapshot is incomplete. After reviewing `current`, repeat the request with the same `Idempotency-Key` and `?confirm_change=true&expected_profile_revision=<profile_revision>`. A missing or stale revision requires fresh confirmation. If settings change again, display the latest 409 before proceeding. A request already committed under that key returns its existing job, even after a later profile edit. The browser keeps pending keys until a reload. After reloading, check job history first.

Missing resources return 404, expired files 410, oversized requests 413 and invalid parameters 422.

## Sessions and profile updates

For a browser session, send `{"token":"…"}` to `POST /session` with a same-origin `Origin` header. Use an empty string for local access without login. The server sets an HttpOnly cookie and returns `role`, `csrf` and `shared`. Send the origin, cookie and `X-CSRF-Token` on subsequent writes. Use `GET /session` to inspect the session and `DELETE /session` to sign out. Events, downloads and API calls share the same access rules. Scripts should send `Authorization: Bearer …` and keep tokens out of query strings.

A local administrator can send the following body to `PUT /profiles/research`. Use `replace` with a variable name, `{"action":"keep"}` to preserve the reference or `{"action":"clear"}` to remove it. Keep credential fields out of `profile`.

```json
{
  "default": true,
  "profile": {
    "provider": "openai_compatible",
    "preset": "deepseek",
    "options": {"thinking_mode": "disabled"}
  },
  "key": {"action": "replace", "api_key_env": "DEEPSEEK_API_KEY"}
}
```
