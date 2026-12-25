# pdfTrans 3.0 refactoring review

This review follows the final refactoring design, revision 3. It records findings, repairs and ways to check them. See [validation](validation.md) for environments, installation and performance.

## Code review

The [translation pipeline](../src/pdftrans/translators/pipeline.py) separates cache lookup, dispatch checks, request construction and response validation. The [worker](../src/pdftrans/runtime/worker_pool.py) tracks progress, usage and terminal state per attempt. The [job manager](../src/pdftrans/runtime/job_manager.py) handles control replies, document events and publication separately. Batch and term reuse share tracking file rules. The CLI and service share usage summaries and output naming.

| Area | Findings and checks |
| --- | --- |
| Repeated emphasis and blank output | [Style tests](../tests/unit/test_styles.py) cover unchanged words, separate bold spans, different native tags on identical text and conflicting boundaries. [Output tests](../tests/unit/test_verifier.py) inspect translated regions for mono, alternating, side-by-side and 90° or 270° rotations. |
| Cache validity | [Cross-connection tests](../tests/unit/test_cache.py) cover replacement within one generation, eviction and deferred counters. [Batch](../tests/unit/test_accepted.py) and [term](../tests/unit/test_terms.py) checks share a bounded reader that rejects ambiguous fields. |
| Context limit | [Before and after](measurements/tokens-context.json), lowering only the outgoing limit used to cause four extra individual calls. Looking up accepted batches first reused both batches with matching text and pixels. |
| Duplicate submissions | [API](../tests/integration/test_api.py) and [concurrent retry](../tests/integration/test_recovery.py) tests check single submission. The [browser test](../web/e2e/workspace.spec.ts) confirms a model change and retries after a 503 following server commit. |
| Isolation | [Control tests](../tests/unit/test_worker_pool.py) cover slow profile tests, terminal state before cleanup acknowledgement and pipe closure on startup failure. Event replay recovers missed notifications. |
| Accounting and delivery | [Adapter tests](../tests/contract/test_adapters.py) cover malformed usage and incomplete replies. [Local output tests](../tests/unit/test_sdk.py) check long Chinese filenames and group collisions. Archive cleanup also runs on response header failure. |

## Rich-text loss

[styles.pdf](../tests/fixtures/styles.pdf) repeats one phrase five times. Four occurrences use color and one uses black bold italic. Adding a prefix to the original can hide the problem because the engine may reuse the original glyphs. The [fixed test translation](../tests/fixtures/rich_text.py) replaces the phrase with an eight-character Chinese translation and checks rendering, copying and search.

[Before repair](measurements/rich-before.png), all five occurrences became regular black text despite a strict result of seven translated paragraphs, zero failures and zero warnings. The [comparison](measurements/rich-comparison.json) used two v3 packages with identical inputs, a local DeepL simulator, disabled caching and translation-first bilingual SDK output. Both versions found five exact matches. Only the repaired version preserved weight, slant and color across all 40 characters while keeping surrounding text regular. At 144 dpi both original halves matched the input pixel for pixel. The repaired SDK and browser downloads also matched across the whole page.

Poppler rendered the browser download below. The Chinese translation is on the left and the English source on the right. From top to bottom the phrases use red bold, blue italic, purple bold, red regular and black bold italic.

![Five emphasis styles and an inline formula in a bilingual PDF](measurements/rich-text.png)

The [synchronized reader](measurements/rich-reader.png) always shows the uploaded source on the left. It crops the translated region on the right using the page map, regardless of output order.

| Trigger | Repair | Evidence |
| --- | --- | --- |
| Missing embedded standard bold or italic font | Embed a working-copy font, inspect direct and CID descriptors and recover missing character widths from the original. | [Encoding cases](../tests/unit/test_styles.py) cover standard, WinAnsi, MacRoman and custom ligatures. [36 pages](measurements/font-metrics.json) matched in text, positions and pixels. |
| A box splits a styled word | Extend a single-line body box when the text layer proves the cut. Allow label spacing after a colon. Keep columns, tables and adjacent boxes separate. | [Tests](../tests/unit/test_layout.py) cover both ends and negative cases. [Measurements](measurements/layout.json) show two fixes in the fixture and one cut through `Keywords:` among 647 boxes in ten papers. |
| Spaces disappear near emphasis or merged glyphs | Restore only when source characters, unique paragraph alignment and same-line spacing agree. Keep native placeholders. | [Engine tests](../tests/babeldoc_bridge/test_engine.py) check headings and black `energy` across three academic pages. [Paper samples](measurements/real-phrases.json) cover italic affiliations and keyword labels. |
| MT lacks markup or paragraphs exceed 40 placeholders | Fill only missing spans per part and recover colors per occurrence. | Two lines of 48 spans use reversed colors. A [reordered cached run](measurements/style-cache.json) checks 36 phrases across two pages. |
| Providers reinterpret or rewrite tags | Use XML for DeepL and HTML for Google, Azure MT and Bing. Verify IDs, order, content, formulas and batch IDs. | [Protocol](../tests/contract/test_adapters.py) and [pipeline](../tests/contract/test_pipeline.py) tests cover quoting, spacing, damage, cache and usage. |
| Missing CJK bold italic or leaked bold into body text | Match glyphs and coordinates, prefer same-family faces, then use shear or same-color strokes. Preserve characters with `ToUnicode`. | Five exact searches, color, extraction, weight, bounding boxes and pixels. Check compatibility characters and 36 phrases across two pages. Whitespace alone cannot establish a regular style. |
| Reversed, alternating or dual-only output | Use `page_map` to select the target page or form and verify the source is unchanged. | [Browser tests](../web/e2e/workspace.spec.ts) check PDF.js canvas and download. Native tests compare source pixels. |
| Irrecoverable markup or unmatched drawing operations | Reject damaged responses. Record failed fallbacks in `failed_ids` and style failures in `style_issues` with `style_lost`. | Normal mode reports affected paragraphs. Strict mode fails with no output manifest. |

Retranslate old sources to apply the repairs. A new key version isolates earlier cache entries. Use `ocr=auto` for PDFs with text. Forced OCR disables rich text. Scans rarely encode weight and color as text properties. Exact typefaces, complex vertical text, decorations, arbitrary transforms and individual spacing remain outside the verified scope.

The [two translation paths](measurements/rich-routes.json) differed in italic font choice and retained two spaces (batch LLM) or one (individual MT) before a formula whose source fragment starts with a space. Both differences persisted with caching disabled. Both PDFs retained all five styles and superscript 2. Text matched after whitespace normalization. Within each of the [nine adapters](measurements/protocol-cache.json), initial and cached text and pixels matched.

## Design checklist

| Design item | Result | Evidence |
| --- | --- | --- |
| 1.1 Dependency rules | Locked rebuilds and independent wheel resolution across 15 platform/version combinations. Documented the macOS 14 OpenCV exception and updated transitive chardet to 7.8.0. | [Matrix](measurements/platforms.json), [lock](../uv.lock) |
| 1.2 Versions | Pinned BabelDOC 0.8.2. Declared PyMuPDF, ONNX Runtime and Starlette directly. Recorded installed versions, imports and providers. | [Project](../pyproject.toml), [installation](measurements/installed.json), [frontend lock](../web/package-lock.json) |
| 1.3 Resources | Separated resolution, native execution, disk, idle and peak memory. Checked imports and help for side effects. | [Isolation](../tests/unit/test_imports.py), [platforms](validation.md#platforms-and-delivery) |
| 2.1 Outcomes | Covered main and term 401, batch fallback, partial failure, malformed and empty replies, valid skips, invisible metadata, non-text content and unchanged output. | [Verifier](../src/pdftrans/engine/babeldoc/verifier.py), [matrix](architecture.md#how-pdftrans-verifies-a-pdf) |
| 2.2 Paragraphs and parts | Checked compressed records for page coverage, paragraphs and formulas. Unknown, conflicting, corrupt or missing evidence yields an unknown failure count or strict rejection. | [Captures](../src/pdftrans/engine/babeldoc/compatibility/captures.py), [tests](../tests/unit/test_verifier.py) |
| 2.2 Directories and pages | Separated work, captures, staging and publication. Verified selection, retention, bilingual order, empty parts and dual-only output. Fixed bookmarks after removing parent sections. | [Selection](../src/pdftrans/engine/babeldoc/selection.py), [workspace](../src/pdftrans/storage/workspace.py) |
| 3.1 Layers | Isolated BabelDOC imports. Shared configuration, pipeline and result models. The service owns workspace and state. | [Tests](../tests/unit/test_imports.py), [architecture](architecture.md) |
| 3.2 Publication | Recheck input hashes before execution. Only the manager publishes staged outputs after job, attempt and generation checks. Dispatch waits for idle. | [Manager](../src/pdftrans/runtime/job_manager.py), [recovery](../tests/integration/test_recovery.py) |
| 4.1 Identity | `pdftrans` package, import and CLI. Display name pdfTrans. Removed v2 compatibility. The review did not register or publish packages. | [Entry point](../src/pdftrans/__main__.py), [usage](../README.md) |
| 4.2 Builds | Migrated or merged six entry points and removed DirectML. Manual workflows build and verify. Publishing requires a matching tag. | [Migration](validation.md#build-migration-and-release) |
| 4.3 Repository | Separated Python, frontend, scripts and tests. Preserved three legacy PDFs and compared installed package files. | [Distribution checks](../scripts/check_dist.py), [fixtures](measurements/historical.json) |
| 5.1 Profiles | Atomic TOML updates and explicit key reference changes. Nine adapters and ten presets passed local protocol tests. Each adapter ran strict rich-text translation. | [Configuration](configuration.md), [tests](../tests/contract/test_adapters.py), [outputs](measurements/style-adapters.json) |
| 5.2 Bridges and OCR | Separate main and term metering, zero-request capability checks, ordinary and LLM callbacks, formulas, paired tags, three OCR modes and native offline ZIP. | [Bridge](../src/pdftrans/engine/babeldoc/bridge.py), [offline checks](../scripts/check_offline.py) |
| 5.3 Concurrency | One resident model. Retries reacquire permits after backoff. Preserve first fatal error and separate unconfirmed usage. Time cancellation and restart separately. | [Quota](../src/pdftrans/translators/quota.py), [worker tests](../tests/integration/test_worker.py) |
| 5.4 Service | Single-file jobs, batch summaries and ZIP, idempotency, event replay, timeouts, Range leases, expiry and retries. Normalize bounded page ranges before hashing. | [API](api.md), [tests](../tests/integration/test_api.py) |
| 5.4 Direct execution | Independent local runs, group naming, cooperative stream closure, bounded progress and separate final results. | [SDK tests](../tests/unit/test_sdk.py), [CLI](../src/pdftrans/cli/main.py) |
| 5.5 Sharing | Explicit authentication outside loopback. Browser session, Origin and CSRF checks. Script bearer tokens. Separate member and local admin permissions. | [Access checks](../src/pdftrans/server/auth.py), [deployment](deployment.md) |
| 5.6 Cache and disk | Hash effective requests and merge concurrent individual calls. Verify fallback references, accepted batches, active terms and exported glossaries. Test full bypass, cross-process generations, deferred writes, eviction and idle maintenance. | [Cache](../src/pdftrans/storage/cache.py), [acceptance](../tests/unit/test_accepted.py), [fallback](../tests/unit/test_recovered.py), [terms](../tests/unit/test_terms.py), [usage](tokens.md) |
| 5.7 Reader and distribution | Lazy PDF.js, document and canvas cleanup, mapped synchronization with independent fallback. Static manifest covers worker and four offline resource groups. | [Reader](../web/src/Reader.tsx), [build hook](../scripts/build_hook.py), [large PDF](../web/e2e/reader.spec.ts) |

## Phases and limits of the evidence

| Phase | Coverage | Experiments |
| --- | --- | --- |
| 0. Baseline | Six build paths, dependencies, import isolation, installation, assets and memory. Thirty runs each for legacy, minimal and current versions. | 2. [Cold start](measurements/cold-current.json), [residency](measurements/residency-current.json) |
| 1. Native engine | Actual layout model, typesetting and PDF writer. Outcomes, artifacts, formulas, styles, bookmarks, selection, OCR, terminology and usage. | 1. [Engine cases](../tests/babeldoc_bridge/test_engine.py), [evidence errors](measurements/evidence.json) |
| 2. Sequential execution | Ten papers in one worker and five cancellation or failure points. Model loads, requests, process trees, hits and temporary files. | 2–3. [Papers](measurements/verified-papers.json), [cache](measurements/cache-current.json), [quota](measurements/quota.json) |
| 3. Recovery and packaging | State commits, replay, idempotency, atomic publication and cleanup. Browser downloads against direct and rebuilt wheel installations. | 3–4. [Recovery cases](../tests/integration/test_recovery.py), [regression](measurements/review.json) |
| 4. Delivery | Local protocol simulation, 40-page synchronized scrolling, offline restore, Linux x86-64 container and Windows cross-packaging. | 4. [Reader](measurements/reader-review.json), [container](measurements/container-current.json), [offline](measurements/offline.json), [platforms](validation.md#platforms-and-delivery) |

- The recorded local runs used Linux x86-64. Windows archive inspection cannot establish windowless native startup. Use the [Windows checks](../scripts/check_windows.py) on the target host. Distinguish dependency resolution from execution on ARM64 Linux and macOS.
- Loopback simulators supplied translations. Live model availability, account permissions, charges and semantic quality remain unverified. Strict checks cover execution and structure.
- Design section 5.1 defers external CLI translators, Workflow, third-party plugins, URL imports and multiple workers. The old free endpoints and dedicated ClaudeCode and Xinference adapters were removed.
