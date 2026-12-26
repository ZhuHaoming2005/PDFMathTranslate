# Architecture and maintenance

[Home](../README.md) · [HTTP API](api.md) · [Validation and reproduction](validation.md)

## Runtime boundaries

| Caller | Entry point and resources | Cancellation and output |
| --- | --- | --- |
| Local CLI and SDK | [DirectRunner](../src/pdftrans/sdk.py) loads the model on demand and reuses it and HTTP connections across sequential jobs. | Cooperative cancellation. Private temporary directories sit under the output directory. Exclusive creation preserves existing files. |
| Browser, `--server` and scripts | The [FastAPI factory](../src/pdftrans/server/app.py) injects services. One [JobManager](../src/pdftrans/runtime/job_manager.py) owns each workspace. | Persistent queue, cancellation, retries, downloads and expiry. Closing the browser leaves jobs running. |
| Server execution | [SingleWarmWorker](../src/pdftrans/runtime/worker_pool.py) keeps one model resident, can spawn children and processes one document at a time. | Each worker has separate pipes, a process group and a generation number. Only the manager publishes files. |

`import pdftrans` exposes the version and lazy SDK symbols. Resolving paths creates no directories. Help commands avoid configuration, databases and provider requests. Direct execution and the queue share engine and translation code and can share a disk cache. Each process owns its memory cache and quotas. Direct execution works independently of the service workspace and `state.db`.

For long input names, the engine uses a short working copy to leave room for suffixes. [Local output](../src/pdftrans/storage/outputs.py) and download names fit within 255 UTF-8 bytes, preserving complete characters and extensions. All outputs for a document share a stem and collision suffix.

Only `src/pdftrans/engine/babeldoc/` imports BabelDOC. Other packages use [domain models](../src/pdftrans/engine/models.py), normalized options, translation protocols and structured events. The frontend builds separately. The server hosts the compiled static files. The initial page loads submission and queue controls, then loads PDF.js when the reader opens.

## From upload to download

1. The [access checks](../src/pdftrans/server/auth.py) enforce shared mode and a member token for non-loopback binding. Browser writes require same-origin and CSRF checks. Members can submit, inspect and download jobs. Only local admins can cancel or retry. See [deployment](deployment.md).
2. The server streams one PDF and optional glossary into `inputs/<job_id>/`, computing SHA-256 as it writes. It records sizes, hashes and profile identity. The unique pair `(scope, Idempotency-Key)` identifies a submission. Matching PDF, glossary and normalized options return the existing job. A mismatch returns 409. Each state change and its numbered event snapshot share a SQLite transaction.
3. The scheduler picks the oldest eligible job. Before dispatch it rechecks the endpoint, model and revision to prevent silent rerouting. Each job gets a fresh engine configuration, main and term bridges, usage tracker, cancellation signal and working directory. HTTP requests read credentials from the process environment at send time.
4. The worker translates, checks each part and reopens all output PDFs. It returns job ID, attempt, worker generation, manifest, page map, warnings and usage. The manager rejects stale or mismatched results, preserves the first fatal main translation error and blocks publication after confirmed cancellation.
5. Only `running` jobs can publish. The manager atomically renames the staging directory on the same filesystem. It conditions the SQLite update on the previous state and sequence and commits the terminal state, manifest and numbered event together. A failed update removes the unreferenced directory. Notification happens after commit, so a failed notification leaves published files intact.
6. The manager signals release. The worker runs cleanup on its document thread and continues handling control messages. It acknowledges idle before accepting another job. The manager retries locked attempt files during garbage collection. If release takes over 120 seconds, the manager replaces the worker and preserves published results. Downloads check the committed manifest, file type, size and expiry. Full and Range reads hold leases with a short grace period. Batch ZIPs group currently available files by job ID.

The rename and database commit are separate operations. Downloads trust the database. Startup reconciles the database and filesystem in both directions.

| Location | Lifetime and recovery |
| --- | --- |
| `inputs/<job_id>/` | Originals and glossaries support retries and reading. Startup checks queued inputs. The worker rechecks hashes in chunks before translation. |
| `work/<job_id>/<attempt>/` | Engine scratch data and OCR copies. Removed on completion, forced termination or startup recovery. |
| `captures/<job_id>/<attempt>/` | Engine stage records can contain document text. They follow the same cleanup rules. |
| `staging/<job_id>/<attempt>/` | Candidate output files. Removed on cancellation or failed verification. |
| `artifacts/<job_id>/<version>/` | Only committed, unexpired versions survive. Orphans are removed. Missing committed files trigger `artifacts_missing`. |
| `state.db` | SQLite WAL. Abandoned `running` and `cancelling` jobs become `interrupted` to avoid repeat charges. Only valid `queued` jobs resume. History, events and usage survive file expiry. |

The [state database](../src/pdftrans/storage/state_db.py) uses `PRAGMA user_version`. Version 1 creates jobs and events, 2 backfills the batch index, 3 indexes expiry times and 4 indexes unexpired jobs. Newer schemas are rejected. TOML has an independent `schema_version`.

Startup reads up to 64 unexpired records at a time by immutable job ID before applying changes. Expiry, snapshot and event updates share a transaction. This retains older jobs without a cleanup date and skips expired history. Periodic cleanup queries due jobs, checks renewed leases and commits expiry under the publication lock. File deletion happens outside the lock, with retries on later passes.

Manual deletion requires a terminal job, an idle acknowledgement for its attempt and no outstanding file lease or renewal window. The manager removes the job and its events in one transaction before removing files. A cleanup lock serializes this with automatic expiry. The streaming ZIP writer leases complete sets of outputs before sending headers, writes file data in 1 MiB chunks and releases leases after each job or on disconnect.

## How pdfTrans verifies a PDF

The adapter keeps engine orchestration in the package root. [Native hooks](../src/pdftrans/engine/babeldoc/compatibility/native.py), stage records, cache evidence and MuPDF internals live in `compatibility/`. Text alignment, style hints and verification live in `rich_text/`. The native adapter checks the pinned BabelDOC version before using its private APIs. Without the per-part cleanup hook it skips the optional tracking hook. Strict verification still requires native captures.

[Placeholder validation](../src/pdftrans/translators/validation.py) matches unordered sibling spans by style, parent and enclosed formulas and child styles. Repeated IDs must retain the required number of nonempty spans within each matching structure. Batch row IDs must stay in order.

The engine's `finish` event marks the end of file generation. The [verifier](../src/pdftrans/engine/babeldoc/verifier.py) reads each part's `translation.json.zst`, classifies `pages[].paragraphs[].translation_outcome` and checks page coverage. Python 3.14 uses `compression.zstd`. Earlier supported versions use `backports.zstd`. IDs follow `part:source_page:paragraph` with zero-based parts and one-based source pages. Cancellation checks run while reading parts, tallying pages and reopening outputs.

| Evidence | Normal mode | Strict mode |
| --- | --- | --- |
| Fatal main error such as 401, 403 or 404 | Fail with the first code and no output | Same |
| Successful paragraph fallback after batch rejection | Complete and record fallback and retry usage separately | Same |
| Some paragraphs marked `Failed` | Complete with `partial_failure`, count and IDs | Fail |
| Every required paragraph verifiably failed | `translation_failed` and no output | Same |
| Short text or formulas skipped normally | Count as `skipped` | Same |
| Unchanged proper names | Count as `skipped` and record `unchanged_ids` | Same |
| Unchanged responses and no translated paragraphs | Warn with `translation_unchanged` | Fail |
| Unknown structure, missing records or incomplete parts | `verification_incomplete` with `failed: null` | `verification_unavailable` and no output |
| Engine reports lost formulas | Warn with `formula_lost` | Fail |
| Changed printed quantities or repeated counts within a paragraph | Warn with `number_changed` | Fail |
| Possible number localization, addition, omission or unit conversion | Warn with `number_review` | Same |
| Insufficient evidence of translated text in the saved target region | Warn with `artifact_unverified` | Fail with `verification_unavailable` |
| Expected emphasis missing or drawing instructions cannot be matched | Report affected IDs with `style_lost` | Fail |
| Term extraction fails but main translation succeeds | Complete with `term_extraction_failed` | Same |
| Valid empty term array | Complete without requiring a glossary file | Same |

The native adapter requests `styles`, `translation` and `typesetting` stage files only. The separate batch and term tracking files still provide cache evidence. The stage records must cover exactly the selected source pages even if the output retains all pages. Local page numbers start at zero in each part. The verifier maps them back using the part size. Out-of-range or duplicate pages, missing or duplicate paragraph IDs on a page, and contradictory outcomes make verification incomplete. Paragraph IDs can repeat on different pages.

Numeric review compares printed values and repeated counts within one paragraph. It ignores style IDs and formula placeholders. Decimal separators, scientific notation and common English and Chinese magnitude words are normalized. Length, mass, volume and time are compared in base units. Equivalent conversions across units still request human review. A valid conversion cannot hide an independent substitution in the same paragraph. Warnings record only paragraph IDs. The local translation cache checks both individual and batch responses before reuse and admission.

Strict mode checks execution, specific structural properties and file integrity. Review meaning, terminology and complex layouts manually. See [OCR](configuration.md#ocr) for image-only pages.

### Rich text and fonts

1. [Font preprocessing](../src/pdftrans/engine/babeldoc/compatibility/fonts.py) embeds missing standard bold or italic fonts in a working copy, preserving encoding, glyph differences and widths. It checks descriptors and glyph flags for embedded fonts. [Layout repair](../src/pdftrans/engine/babeldoc/rich_text/layout.py) considers horizontal text on unrotated, uncropped pages. A single body box cutting through a word can extend to a line boundary only when the text layer shows an uninterrupted line with one box. Tables, formulas, columns and multiline boxes retain the engine's layout.
2. [Style hints](../src/pdftrans/engine/babeldoc/rich_text/hints.py) read `styles.json.zst` per part and recover missing markers from character positions for MT, merged glyphs and paragraphs exceeding 40 placeholders. The bridge checks spaces around markers. It restores missing spaces only for a unique whole-paragraph match with ordinary same-line English word spacing. It releases the text layer after indexing. Repeated text can share a translation while keeping local weight and color. Native tags return to the engine intact. Supplemental tags serve translation and validation only.
3. [Markup adapters](../src/pdftrans/translators/adapters/markup.py) use XML for DeepL and inline HTML for Google, Azure MT and Bing. [Validation](../src/pdftrans/translators/validation.py) requires stable batch row IDs and order. Within a paragraph, sibling spans and formulas can move. Each marker must keep its ID, count and enclosing style. The validator preserves nonempty spans and restores the original quoting and spacing before handing the text to the engine.
4. [Typesetting checks](../src/pdftrans/engine/babeldoc/rich_text/styles.py) release translation data per part and read `typesetting.json.zst` on demand. Adjacent font subsets with the same style count together. Separated spans count individually. A source body style must survive at least once. Comparison includes unchanged words. Repairs affect only identifiable translated glyphs. Identical source and target strings with different native tag boundaries use separate hints. Conflicts produce `style_lost`.
5. [Font subsets](../src/pdftrans/engine/babeldoc/compatibility/subsets.py) use matching faces when available and build `ToUnicode` maps for copying and searching. Missing faces can use same-color strokes or shear while retaining one searchable text layer. This depends on BabelDOC 0.8.2 horizontal CID drawing instructions. Unknown operators, vertical writing and ambiguous glyphs are left alone. Forced OCR disables this path.

[Page selection](../src/pdftrans/engine/babeldoc/selection.py) identifies parts containing selected pages. BabelDOC 0.8.2 can fail when asked to retain an entirely unselected part. In that case pdfTrans generates selected pages, restores unselected pages from the original and reopens the result for verification. Unselected pages stay out of provider requests.

`page_map` records the location of the translated side. Full output includes retained pages. Selected-only output follows source order. Mono maps directly, side-by-side uses `left` or `right`, and alternating uses `translation_first` to choose page parity. The verifier checks counts, blank pages and original-side content and repairs bookmarks. The reader crops the translated half when needed and preserves the source page across view changes. The reader measures each visible sheet and synchronizes panes by page and fractional offset, including across changes in orientation. Uncertain maps disable synchronization.

The verifier reopens the saved result and checks each reliable target region independently. It compares up to eight short in-memory fragments from translated runs with painted text in reading order and tests local contrast in bounded rendered clips. A page number alone, invisible OCR text or graphics on the source side cannot establish a visible translation. Clearly blank targets produce `blank_artifact_page`. Ambiguous text or geometry triggers review. This sampling checks for visible output and cannot prove every glyph survived. Blank pages, formula pages and unselected pages without translation records need no translated text.

When restoring gaps in split output, the worker retains the source resource map through the last insertion. [Internal navigation](../src/pdftrans/engine/babeldoc/links.py) is repaired after the final page order is known, including in unsplit output. [Raw annotation arrays](../src/pdftrans/engine/babeldoc/compatibility/annotations.py) retain null coordinates, zoom and fit modes for direct and resolved named destinations. A missing horizontal position in a side-by-side XYZ target anchors to the clicked pane. Links to intentionally omitted pages are dropped. The repair retains matching annotations, restores HTTP, HTTPS and mail links, reuses page transforms and checks cancellation in small groups. Unresolved pages are reported in `links_incomplete`. The repair uses source geometry and cannot relocate a link to follow a reflowed word. Unsupported actions and arbitrary annotations have no preservation guarantee.

## Concurrency, failures and reconnection

The worker reserves one thread for documents and two for connection tests and cache operations. Tests share the document quota. State, progress and usage belong to each attempt. Before returning a result the worker takes a locked snapshot of usage and the first fatal error and sends it first.

The worker and async SDK [progress buffer](../src/pdftrans/runtime/progress.py) merges consecutive updates for the same stage and holds up to 64 entries. An empty-to-nonempty transition triggers a notification. Final results travel separately. Database transactions and event sequences make terminal states replayable.

Each workspace keeps immutable compact job snapshots keyed by job ID and event sequence, bounded by 512 entries and 4 MiB of serialized data. List queries read ordered keys, load missing rows in groups under the writer lock and project JSON after releasing it. Updates and deletion evict older entries. Detail and event requests still use full snapshots. File leases use the live database row without constructing page mappings, then recheck expiry, publication and file size.

The workspace polls the list and any open terminal detail with separate conditional GETs. An unchanged ordered sequence of job IDs and versions avoids snapshot loading and serialization. A changed response gets its validator from the actual rows returned. Changing the query, role or workspace invalidates the validator. A detail remains independently refreshable even after it leaves the first page.

- Main and term bridges have independent counters. Capability checks send no requests. Presets describe protocol differences. Adapters prepare payloads without credentials. Clients reuse `httpx.Client` instances by connection settings and add authentication to a fresh request at send time.
- Terms, main translation, fallback, retries and profile tests share one quota manager per worker. Each attempt obtains a rate token and concurrency permit, briefly locks to check cancellation and fatal errors, then registers the request. Network I/O runs outside the lock. Backoff releases the permit. HTTP 429 pauses the group. Reported usage counts even when validation fails. Unconfirmed requests after timeout or forced termination remain separate.
- Unix uses a separate session and process group. Windows uses a Job Object with `KILL_ON_JOB_CLOSE`. After three seconds of cancellation grace, the manager terminates the process tree and discards the pipes. The replacement uses a new generation and pipes. Its model load time is measured separately. Workers monitor the parent and terminate the job tree on unexpected server exit. SDK cancellation waits for engine or network calls to return.
- The [event bus](../src/pdftrans/runtime/event_bus.py) subscribes before fetching the snapshot. SSE IDs increase per job. Slow consumers retain only a wake-up signal and read ordered events from the database. Periodic checks recover missed signals. A write timeout closes the stream. Send `Last-Event-ID` on reconnect. The remote CLI follows the stream from the submission sequence. After a disconnect, it resumes once from the latest valid sequence before polling the same job.

## Caching and upgrades

The [two-tier cache](../src/pdftrans/storage/cache.py) uses 32-byte SHA-256 keys covering provider identity, language pair, translation path, source, glossary context, final prompt and payload. Profile tests and `no_cache` jobs bypass it. Treat stored translations and terms according to the source document's data policy.

Memory reads check SQLite `PRAGMA data_version`. Changes, evictions and clears by other connections trigger a fresh database lookup. Batch references detect replacements even within the same generation. Deferred counters check both key and translation. A failed statistics write never triggers retranslation.

[Manual glossaries](../src/pdftrans/engine/babeldoc/config_mapper.py) serve two purposes. Submission, idempotency and preflight checks use the entire CSV digest. For LLM calls, BabelDOC places matching terms in the prompt. Main, fallback and term requests each hash their complete effective input. Editing an unused row preserves reuse. Changing a visible glossary name, order or translation invalidates affected requests. Plain MT receives only text and retains the full glossary digest.

The first individual miss in a process registers its generation and key. Other callers wait outside the lock without holding network slots, within their own time budgets. They read only committed results from the current generation. Writes require nonempty, complete, structurally valid text within size limits and intact markers. If the leader fails or cancels, one remaining caller can try again. If capacity prevents a successful write, callers proceed independently to avoid serial waits.

[Paragraph acceptance](../src/pdftrans/engine/babeldoc/compatibility/accepted.py) checks `translate_tracking.json` against requests, responses, row IDs, fallbacks and placeholders before reusing batches. These records determine reuse eligibility only. Batch keys include context and supplemental styles. Entries preserve accepted row order. Fallback rows reference successfully stored individual keys and translation digests.

Each fallback requires its own record linking both callbacks within the same pipeline, part and generation. Checks cover native and augmented input, single prompt, valid response and final paragraph. On read, every reference must exist in the current generation with the expected digest. The reader rebuilds row IDs and rechecks markers. Any unproven row forces a fresh batch request. The current document supplies color, glyphs and position. See [token usage](tokens.md) and [fallback tests](../tests/unit/test_recovered.py).

When a native request repeats within a part, every occurrence must match in generation, effective key, marked translation and engine output. Tracking file and `multi_paragraph_id` distinguish groups. Each group must match its row IDs and source and target digests. Store one copy only when the group count matches the call count and all groups pass. Conflicts, duplicate IDs or missing groups prevent reuse.

BabelDOC 0.8.2 deletes its working directory after each part. The [part configuration](../src/pdftrans/engine/babeldoc/compatibility/native.py) checks records in place before normal engine cleanup. Later parts can reuse accepted translations with the same generation and complete key. Each later part must pass independent acceptance. Cross-job storage requires complete stage records, translated content, verified output and no warnings. A cache clear invalidates previous generations even within a job.

[Automatic term extraction](../src/pdftrans/engine/babeldoc/compatibility/terms.py) uses a separate key prefix. Each part checks requests, responses and source text in `term_extractor_tracking.json`. Nonempty pairs must have a source occurrence and match both `term_extractor_freq.json` and the selected `auto_extractor_glossary.csv`. These files accumulate terms across parts, so a glossary alone cannot prove extraction succeeded. Cross-job storage checks every pair against the delivered CSV. Empty lists require exact tracking evidence. HTTP 401, truncation, malformed responses and warnings prevent new term entries.

The memory LRU holds 512 entries. See [disk management](configuration.md#results-privacy-and-disk-use) for capacity and maintenance. Clearing advances persistent `cache_epoch`. Writes and batched hit counters check the generation in the write transaction. The server waits for worker invalidation. Explicit `VACUUM` runs only while idle. Even if the caller times out, dispatch waits for completion or worker replacement.

Before upgrading BabelDOC, retest native wheel stage capture, paragraph structure, callbacks, page mapping, fonts, OCR, asset identity and process cleanup. The current release excludes legacy options and configuration, implicit free endpoints, arbitrary external commands, plugin loading, Workflow, URL imports and parallel document workers.
