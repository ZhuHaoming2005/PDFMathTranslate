# Validation results and reproduction

[Home](../README.md) · [Design review](refactoring-audit.md) · [Architecture](architecture.md) · [Raw records](measurements/)

These measurements describe the Linux x86-64 runs on December 23–24, 2026 UTC. The shared Debian 13 host had glibc 2.41, an AMD EPYC 9V74, a four-core CPU quota and a 16 GiB memory limit. The main environment used CPython 3.14.11, BabelDOC 0.8.2, PyMuPDF 1.28.2 and ONNX Runtime 1.32.0. For current branch results, see [GitHub Actions](https://github.com/ZhuHaoming2005/PDFMathTranslate/actions/workflows/python-test.yml).

**Scope.** Native tests exercised layout detection, translation callbacks, typesetting, font handling and PDF saving. Deterministic local HTTP simulators supplied translations. Most cases marked the original text and retained placeholders. Rich-text cases replaced phrases with fixed Chinese translations. Other scenarios changed quotes, removed tags or simulated billing, failures and latency. Usage was reconciled with the simulator. No commercial service received documents. Semantic quality, live pricing and remote availability remain unmeasured.

## Regression results

The [review record](measurements/review.json) identifies the wheel by SHA-256 `d3c8d6d7bb0fa7e83ba6acdf806fb98ced972b8785cf4237564a1c59c2d4dcca`. The runs below enabled `--engine --soak` and treated `DeprecationWarning` as an error. The [previous record](measurements/regression.json) covers 421 tests and its own builds. Historical benchmarks below use the versions in their linked records.

| Python | Default | Native engine | Soak and recovery | Passed | Failed or skipped |
| --- | ---: | ---: | ---: | ---: | ---: |
| 3.12.14 | 426 | 70 | 8 | 504 | 0 |
| 3.13.18 | 426 | 70 | 8 | 504 | 0 |
| 3.14.11 | 426 | 70 | 8 | 504 | 0 |

The 83 additional cases covered [rich text, blank translations, cache consistency, retries, isolation, usage and delivery](refactoring-audit.md#code-review). Two cases strengthened during the 3.13 run passed separately on that interpreter and count once each. They covered reuse after lowering the request limit for intact batches and batches containing an individual fallback.

Each of three soak runs used three historical documents and seven synthetic short ones. Each loaded the layout model once, sent 44 simulated requests, translated 60 paragraphs and skipped 11 with no failures or warnings. The runs overlapped on a shared machine. Separate benchmarks below measure performance.

Each interpreter also ran 3,120 interleaved cache operations across 12 threads and four SQLite connections, checking integrity, generation, memory values and capacity. Thirty-two simultaneous writers used the same long filename and directory. Each recovered its own mono PDF, bilingual PDF and glossary. These checks are outside the pytest totals.

Ruff, Pyright, the TypeScript build, Prettier and six Vitest cases passed. Under the same Ruff `C901` threshold the number of over-complex runtime functions fell from 18 to zero. Pyright resolved return types for `translate`, `DirectRunner.run` and `translate_stream` outside the repository for both installed wheels.

A clean copy excluded ignored files, virtual environments, builds and frontend dependencies. With a warm package cache, `uv sync --offline --locked` enabled the version command before the web build. A distribution build correctly reported missing static files. The 3.14.11 default run passed 426 tests and skipped the 78 opt-in ones. After `npm ci --offline`, formatting checks, frontend tests and build, direct and source-rebuilt wheels matched the workspace build byte for byte.

## Platforms and delivery

| Platform | Evidence in this review |
| --- | --- |
| Linux x86-64 | Native Python 3.12, 3.13 and 3.14. Engine and browser on the host. Debian 12 with glibc 2.36 in Docker. Actual layout sessions used `CPUExecutionProvider`. |
| Windows x64 | Binary resolution, embedded runtime assembly and ZIP inspection on Linux. Native startup, windowless operation, process trees and ONNX providers require Windows CI. |
| Linux ARM64 | Binary resolution targeting glibc 2.36. ARM64 CI exercises native execution. |
| macOS ARM64 | Separate wheel resolution for macOS 14 and 15. No local installation or assumption about CoreML. CI targets macOS 15. Version 14 needs a separate native runner. |
| Other targets | No support commitment for Intel macOS, native Windows ARM64, Python 3.11 or 3.15. |

The [binary resolution matrix](measurements/platforms.json) covers three Python versions and five system targets. `scripts/check_platforms.py` resolves public wheel metadata with `--only-binary=:all:` independently and compares it with `uv.lock`. macOS 14 ARM64 pins headless OpenCV 5.0.0.93 because 5.1.0.95 requires macOS 15 on this architecture. Remove the Darwin 23 constraint once a compatible wheel passes native regression tests.

BabelDOC is pinned to 0.8.2. Upgrades require engine and stage format tests. ONNX Runtime, PyMuPDF and Starlette are direct dependencies. Python 3.12 and 3.13 add `backports.zstd`. DirectML is excluded. `pdftrans doctor` distinguishes providers available in the runtime from providers used by the model session.

## Installation and disk use

| Metric | Measurement |
| --- | --- |
| Runtime dependencies | 14 direct declarations, 13 active on 3.14. Development tools counted separately. Legacy baseline had 26. |
| Legacy environment | 128 packages, 1,104,161,578 logical bytes excluding `__pycache__` |
| Clean v3 environments | 79 packages, 772,378,288 bytes direct and 772,378,331 rebuilt, about 736.6 MiB. [Versions, imports and sizes](measurements/installed.json) include pdfTrans and runtime dependencies, excluding development tools and `__pycache__`. |
| Offline models and fonts | 182 restored files, 352,451,566 bytes or about 336.1 MiB, separate from the virtual environment and system Tesseract data |

Logical size sums file lengths. Shared caches, hard links and compression affect physical usage. Summed process RSS may count shared pages more than once. One MiB equals 1,048,576 bytes.

Both clean installs resolved only wheel requirements, passed `uv pip check` and tested import, help and first configuration in empty homes. The review tracked `regex 2026.12.23`, `httpcore2 2.18.2`, `httpx2 2.18.2` and the transitive update to `chardet 7.8.0`. Both installs and 15 binary resolutions matched the lock. The two wheels were byte-identical with 211 static assets and manifest files. Development installs work before the UI build. Distribution builds require static assets.

An isolated `uv tool install --python 3.14.11` checked version, help, first-run prompts, Ollama and DeepSeek profiles and `doctor` with warm assets. The [API guide](api.md) matched all 22 OpenAPI operations. In a temporary workspace with dispatch paused, submitting a six-page fixture twice with the same key returned one job ID and one batch entry. Cancellation produced the expected terminal event.

## Cold start and end-to-end comparison

Group A compared native v2.10.2 (commit `07022b4`, Python 3.13.18, BabelDOC 0.7.1) with 3.0.0. Both interpreter and engine changed. Group B compared a [minimal direct entry point](../src/pdftrans/engine/babeldoc/_baseline.py) and v3 in the same Python 3.14.11 and BabelDOC 0.8.2 environment. The difference includes CLI, callbacks, accounting, verification and output management.

After rich-text and cache repairs and the multi-version regression, measurements ran separately in this order — service residency, sequential papers, caching and cold start. Earlier [cold](measurements/cold.json), [resident](measurements/residency.json), [minimal warm](measurements/minimal-warm.json), [service warm](measurements/service-warm.json) and [cache](measurements/cache.json) records remain available.

Each group rotated 30 fresh processes with warm asset files. All translated the same historical plain-text PDF from English to Simplified Chinese with both outputs, no translation cache or terms, QPS 10 and 25 ms simulated delay. Each run checked both files and actual requests. Process-tree RSS was sampled every 50 ms. P95 used the 29th sorted value. Shared-host scheduling adds variance.

The [cold-start record](measurements/cold-current.json) separately measured imports in 30 fresh processes starting immediately before import. Both the minimal path and v3 defer the native engine, so model load time falls in end-to-end timing.

| Entry | Median import | Median end to end | P95 | Median peak tree RSS | Max RSS | Calls/run |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v2 | 1,668.26 ms | 14.9142 s | 17.9051 s | 2,506.3 MiB | 2,514.3 MiB | 4 |
| Minimal | 12.81 ms | 12.1775 s | 15.7031 s | 1,130.2 MiB | 1,143.4 MiB | 2 |
| v3 | 5.30 ms | 13.2713 s | 15.9631 s | 1,270.0 MiB | 1,276.7 MiB | 2 |

The v3 import figure covers the root package. CLI and SDK medians were 92.53 ms and 345.01 ms. Against v2, v3 reduced median elapsed time by 11.0%, median peak RSS by 49.3% and P95 by 1,942 ms. Against the minimal path it added 1,094 ms and 139.9 MiB of median peak RSS. These 30 runs support no statistical significance claim.

The [service residency experiment](measurements/residency-current.json) started Uvicorn with dispatch paused and with one warm worker. Idle tree RSS was 70.1 and 571.3 MiB respectively, a measured difference of 501.3 MiB. The worker itself used 487.3 MiB and became ready in 2.482 seconds before processing any documents.

## Ten papers in one resident process

The [ten public JMLR papers](measurements/papers.json) total 48 pages. The manifest lists URLs, lengths and original SHA-256 values. The distribution excludes the papers. Both runs used the same order, warm assets, 25 ms local delay, QPS 100, concurrency three, both outputs and disabled caching. Each loaded the layout model once. Timing runs from dispatch through cleanup and return to idle. Startup is separate.

| Entry | Ready | Total | Median per paper | Initial idle RSS | Peak RSS | Final idle RSS | Peak temporary space |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Minimal](measurements/minimal-current.json) | 2.250 s | 157.395 s | 15.677 s | 460.4 MiB | 1,664.6 MiB | 1,404.0 MiB | 82.6 MiB |
| [v3 worker](measurements/verified-papers.json) | 2.916 s | 203.356 s | 19.727 s | 472.7 MiB | 1,663.2 MiB | 1,167.4 MiB | 115.9 MiB |

The minimal path sent 489 requests and v3 sent 487, matching the [uncached usage test](measurements/tokens-papers.json) per paper. Relative to minimal, v3 sent one fewer for `desmedt12a.pdf`, two fewer for `fortin12a.pdf` and one more for `pedregosa11a.pdf`. Other counts matched. Minimal checks covered readability, page count and translation markers. Strict v3 checks counted 671 translated, 363 skipped, zero failed and zero warnings. Nine papers matched the [earlier counts](measurements/service-warm.json). Repairing a split `Keywords:` label removed a skipped `Ke` fragment from `desmedt12a.pdf`, reducing skips from six to five. Input digests, page counts and lengths were rechecked. All jobs used the same process and released temporary directories.

v3 added 45.961 seconds (29.2%) and ended about 236.5 MiB lower in idle RSS. Sampling covered execution processes and children, excluding the monitor and simulator. Minimal temporary space included outputs. v3 counted `work`, `captures` and `staging`, excluding originals and published files. One run cannot establish long-term memory stability.

The [serial cache comparison](measurements/cache-current.json) used a historical illustrated PDF, one warm model and a local DeepL simulator with 250 ms delay. Cold took 13.287 s and 16 requests. Repeat took 9.364 s with 16 hits and zero requests. Bypass took 14.283 s and 16 requests. This test covers individual MT responses. See [token usage](tokens.md) for LLM batches, part reuse and fallback.

## Correctness, cancellation and crash recovery

[LLM usage](tokens.md) compares input, output, fallback and repeated requests with the installed SDK, native typesetting and local replies. Each round reconciles received requests, job counters and output pages.

- [Native tests](../tests/babeldoc_bridge/test_engine.py) cover main and term 401, invalid batch JSON, malformed structures, short translations, partial and total failure, empty arrays, valid terms and skips. They check normal and strict outcomes, files, paragraph IDs and simulated usage.
- [Verifier tests](../tests/unit/test_verifier.py) inject duplicate or extra pages, Boolean page numbers, part overflow, duplicate or missing paragraph IDs and contradictory outcomes or skip reasons. All eight previously passed structural checks. Normal mode now reports incomplete evidence. Strict mode returns `verification_unavailable`. Failure counts stay `null`.
- The [installed SDK fault test](measurements/evidence.json) ran a historical plain-text input five times in one `DirectRunner`. At `Verifying translation`, after staging, it duplicated a page record or marked a paragraph both translated and failed. Two strict runs withheld files. Two normal runs warned and retained readable marked PDFs. A fifth intact strict run succeeded. The runner loaded the model once and left no temporary directories.
- [Three legacy PDFs](measurements/historical.json) matched their Git originals byte for byte. [Generated fixtures](../tests/fixtures/generate.py) cover formulas, colored styles, scans, mixed pages, bookmarks and glossaries. Checks include text, counts, selected positions and grayscale formula pixels. All three `academic.pdf` pages now check headings, bold italic `energy` and surrounding spaces. Forced OCR disables rich text.
- Scans require visual and text checks. The four two-character markers in `scan.pdf` appeared correctly on screen, but drawing order grouped all first characters before the second characters. Tests use PyMuPDF `get_text(sort=True)` and remove whitespace before matching. OCR errors and reader-dependent copying order remain possible.
- [Request contracts](../tests/contract/) cover both translation paths, provider fields, authentication, languages, context, retries, usage and concurrent admission after 401. Verify live permissions and model JSON behavior with explicit profile tests.
- The [429 experiment](measurements/quota.json) used one group, QPS 15, concurrency one and an initial 320 ms backoff. Thirty rounds recorded admission, send and receive times for three requests. The last two admissions were at least 66.686 ms apart and respected backoff. In 15 rounds a 50 ms delay inside the second transport call made receive intervals shorter than 50 ms. Tests therefore check actual permits, deadlines and the full `1 / qps` spacing. Thirty repeats passed per interpreter.
- [Worker fault tests](../tests/integration/test_worker.py) cover queueing, quota waits, 429 backoff, blocked HTTP and PDF writes. Quota and 429 cancellation returned to idle in 0.411 and 0.760 s. Blocked HTTP reached cancellation in 3.088 s. Its replacement needed another 2.407 s. Killing a worker during `Subset font` checked two descendants and completion of the next job. The three-second grace period excludes replacement startup.
- [Recovery tests](../tests/integration/test_recovery.py) cover failed commits after rename, missed notifications, migrations, late messages, startup reconciliation and expiry. [Cache tests](../tests/unit/test_cache.py) cover stale writes, hits and capacity. [HTTP tests](../tests/integration/test_api.py) cover roles, conflicts, SSE replay and timeout, Range renewal and batches over 100 jobs.

### Rich-text verification and memory

In automatic OCR mode, `mixed.pdf` lost a space before bold italic `energy` when the same sentence appeared on scanned and native pages. The scan already contained the space. Intersecting only missing-space candidates discarded the evidence. The repair combines existing spaces and gap evidence per page before intersecting occurrences. [Tests](../tests/unit/test_styles.py) cover reversed order, conflicting pages and unchanged plain paragraphs.

The [review](refactoring-audit.md#rich-text-loss) shows the triggers and [translated page](measurements/rich-text.png). Two identical rows with 48 colored spans in opposite color orders tested all 96 spans beyond the engine's 40-placeholder cutoff. Native runs covered mono, both, dual-only, alternating, translation-first and fallback after tag damage. Five Chinese phrases remained searchable. The source half matched input pixels.

The [character comparison](measurements/rich-comparison.json) includes both package digests. Poppler 25.03.0 `pdftotext -layout` and `pdftotext -raw` each extracted all five complete translated sentences from the browser download. Ghostscript 10.05.1 reported no errors with `-dPDFSTOPONERROR`.

The [adapter check](../scripts/check_rich_text.py) used an installed wheel, one `DirectRunner`, dummy credentials and loopback endpoints for [all nine adapters](measurements/style-adapters.json). Strict uncached mono jobs sent 48 HTTP requests and translated 63 paragraphs. Tests checked search, color, weight, slant and request counts across 45 phrases. CI runs this against the rebuilt wheel.

The [width comparison](measurements/font-metrics.json) tested bold, italic and bold italic faces of Times, Helvetica and Courier in standard, WinAnsi, MacRoman and custom `fi`/`fl` encodings. Pairing each code from 0 through 255 with `A` measured the preceding glyph's advance. Python encoding estimates shifted bullets, extended characters and unassigned positions. Reading MuPDF's original widths kept all 9,216 pairs within 0.02 points. Text and pixels matched before embedding across 36 pages. The distribution includes unassigned codes.

[Six more target languages](measurements/style-languages.json) covered Traditional Chinese, Japanese, Korean, French, German and Russian. Each matched the previous installation's text and 144 dpi pixels. Fixed replies enabled checks of color, weight and slant for 340 non-space characters in 30 phrases and surrounding text. Two Korean italic phrases changed font at spaces. PyMuPDF returned nine highlight boxes for five complete matches. Tests align characters and sentences instead of counting boxes.

The [two-page fixture](../tests/fixtures/rich_text.py) repeats two phrases per line in reverse page order, one page per part. A box splitting `first` previously yielded `firs` and `t sample`. The repaired DeepL and OpenAI-compatible runs each received 18 complete lines and two headings. Checks covered 36 phrases with grayscale, RGB, CMYK, regular text in bold paragraphs and combined styles. [Layout replay](measurements/layout.json) extended two of 20 fixture boxes and one of 647 paper boxes at `Keywords:` in `desmedt12a.pdf`. Source spacing restored 62 spaces across 58 paragraphs without changing other characters or supplemental tag positions.

On [that paper's first page](measurements/real-phrases.json), both simulators replaced 15 phrases. The old layout split `Keywords:` and lost spaces in `University of` and `natural language`. Each repaired run translated 17 paragraphs with zero skips, failures or warnings. Checks covered 85 non-space characters (30 bold, 21 italic and 34 regular), affiliations, labels and body text. Both bilingual halves matched the input and mono output pixel for pixel.

The [style cache test](measurements/style-cache.json) ran three jobs with one runner and database from a rebuilt wheel. The first 20 paragraphs required two calls and 18 hits. Reversing the pages produced 20 hits and no calls. Restoring order with bypass sent 20 calls. Each pass checked 18 sentences and 36 phrases. Cached marked text took its weight, slant and color from the current source.

[Stage replay](measurements/style-replay.json) compared full JSON loading with retaining only necessary fields and releasing source glyph trees early. Two processes replayed the same ten papers. Per-paper digests matched for paragraph counts, style indexes, losses and pending glyphs. The run included 671 translated paragraphs, 316 indexes, 97 supplemental records and 7,302 pending glyphs. Linux `ru_maxrss` fell from 283.1 to 232.5 MiB (17.9%). The comparison excluded inference, translation and PDF writing.

A [second replay](measurements/style-replay-reuse.json) using the previous installation matched digests and glyphs across both readers. Corrected index extraction counted 222 indexes, 97 supplemental records, 671 translated paragraphs and 7,302 pending glyphs with no losses. Peaks were 285.5 and 227.9 MiB (20.2% lower on demand). These comparisons apply only to the reading strategies within each build.

### Repeat translations and token usage

[Usage experiments](tokens.md#measured-savings) separate initial translation, reuse, bypass and compact JSON. They also cover corrupt first responses, partial tag loss, evicted references and duplicate pages. Local simulators applied `o200k_base` to message bodies and replies, excluding chat envelopes and internal reasoning.

Additional cases covered [source edits](measurements/tokens-revisions.json), [term extraction](measurements/tokens-terms.json), [format changes](measurements/tokens-toggle.json) and [server restarts](measurements/tokens-service.json). A one-word change on page three reduced calls from eight to one with reuse, or eleven to two with extraction. Full request digests confirmed only changed requests were resent. Other inputs may differ.

The [manual glossary test](tokens.md#editing-a-manual-glossary) generated 12 outputs per build. Adding an unused term sent no requests. Changing an active term matched uncached text and pixels. The [REST retest](measurements/tokens-glossary-service.json) checked changes, idempotency and reuse across restarts. Run `uv run --locked pytest --engine tests/babeldoc_bridge/test_engine.py -k manual_glossar` to compare LLM and MT isolation.

In the [ten-paper term test](measurements/tokens-terms-papers.json), a fixed list of 16 candidates yielded 91 native extractions and 107 exported entries. Four runs matched in text, pixels, paragraph counts and sorted pairs. All 578 repeat callbacks ran locally.

### Startup with a large job history

The [recovery query test](measurements/recovery.json) used one SQLite database with 10,000 expired and 20 active jobs. Independent processes found all 20 with both methods. The single run measured reading and filtering under concurrent load, excluding setup, migration, file checks and worker startup.

| Method | Elapsed | RSS change |
| --- | ---: | ---: |
| Deserialize all and filter | 935.0 ms | 131.77 MiB |
| Index unexpired jobs | 1.3 ms | 0.39 MiB |

Each process also tracked `ru_maxrss`. The indexed query stayed below the earlier peak. A 140-job test spanned three pages and interrupted each job once. Expired jobs remained discoverable by history, events and idempotency keys.

A version 3 state database with 212 jobs migrated to version 4 with 159 retaining files and 53 expired. All event sequences, final snapshots and keys survived. SQLite integrity and foreign key checks passed. The older build refused writes to the upgraded file. These versions refer only to `state.db`.

## Reader and offline installation

Both installed servers imported `pdftrans` from their own virtual environments without Node.js on PATH. [Distribution checks](../scripts/check_dist.py) compared source, both wheels and both installs. All 283 package files matched, including 211 static files. Both installations passed [nine Chromium cases](../web/e2e/workspace.spec.ts) covering onboarding, shared login, translation, downloads, mobile dual and alternating views, [rich-text preview](measurements/rich-reader.png), interrupted batches, profile changes and history beyond 100 entries. Automation ran outside the server.

One retry test changed a profile and confirmed the change. The server committed a job but the browser received 503. After switching tabs the client reused the key, received the same job ID and showed only one confirmation. Both downloaded bilingual `styles.pdf` files had five searchable Chinese phrases with expected color, weight and slant. Their source halves matched the original at 144 dpi.

### Two-pane reading and scrolling through 40 pages

The [large-file test](../web/e2e/reader.spec.ts) used a [seeded fixture](../tests/fixtures/large.py) with 40 pages, one 768 × 640 RGB image per page, embedded fonts and a 59,072,114-byte original. Only page one was translated. All pages were retained. Chromium opened both PDFs through a subpath with its cache disabled. Timing ran from the open action to two animation frames after both first pages painted. CDP counted response bodies including partial aborted transfers, excluding TLS and headers. Scrolling measurements tracked summed renderer RSS, page JS heap and canvas count.

All runs used Chromium 156.0.8078.79 and the same input. Regenerated translations were 59,354,999 or 59,355,000 bytes. Range counts include all 206 responses through the last page. Renderer RSS includes shared pages. Rows after the initial run show medians of three.

| Implementation | First view | Initial PDF bytes | All initial bodies | Ranges | Peak renderer RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Initial, single run](measurements/reader-initial.json) | 1.299 s | 15.44 MiB | 15.87 MiB | 164 | 816.80 MiB |
| [Manifest-based ranges](measurements/reader.json) | 1.944 s | 5.69 MiB | 6.12 MiB | 172 | 833.54 MiB |
| [Stricter verification](measurements/reader-wheel.json) | 1.582 s | 5.69 MiB | 6.12 MiB | 172 | 827.13 MiB |
| [Rich-text and cache fixes](measurements/reader-rich.json) | 1.891 s | 5.69 MiB | 6.12 MiB | 172 | 826.68 MiB |
| [Effective glossary reuse](measurements/reader-scope.json) | 2.173 s | 5.69 MiB | 6.12 MiB | 172 | 818.50 MiB |

The [reader](../web/src/Reader.tsx) requests checked 32 KiB ranges for known lengths over 2 MiB. All 12 ranged initial views transferred 5,967,337 or 5,967,338 PDF bytes, down 63.1% from 16,190,954. Full scrolling added eight range requests. First views took 1.081–2.236 s. All four medians exceeded the initial single result. This experiment showed no memory reduction. Paired timing follows below.

None of the 12 normal runs received a full-file 200. Maximum renderer peak RSS was 854.05 MiB and maximum JS heap 10.31 MiB. The reader held at most six canvases and released all on close. After each measurement a simulated proxy ignored the first Range header. The reader fell back to the PDF.js URL loader and opened and closed successfully.

The first attempt at the rich-text series exhausted disk during run three after a forced server stop left temporary fixtures. The table excludes it. After adjusting [Playwright shutdown](../web/playwright.config.ts), three rebuilt-wheel runs used memory-backed temporary storage. The final three runs returned to disk. All six left clean workspaces. Temporary storage can affect timings.

### Reader retest

[Three isolated runs](measurements/reader-review.json) with the rebuilt wheel took 2.261, 1.884 and 2.610 s (median 2.261 s). Median initial PDF data was 5.69 MiB. Each scroll received 172 partial responses, zero full responses and used at most six canvases. Median peak renderer RSS was 823.40 MiB. A [functional run](measurements/review.json) alongside regression tests took 6.273 s and is excluded.

The previous and reviewed installations then ran four paired comparisons in old/new, new/old, new/old and old/new order. Median first views were 2,671.5 and 2,116.5 ms. Paired differences were −468, −21, −1,474 and −642 ms. All eight runs received 172 partial responses and used at most six canvases. Neither historical differences nor four pairs establish a general speed change. The [raw record](measurements/reader-review.json) includes order, time, transfer, memory and build digests.

### First view under two network conditions

The [paired experiment](measurements/reader-pairs.json) compared two v3 frontends using one rebuilt server and one completed job. The original PDF.js URL loader used 128 KiB chunks. The revised reader requested ranges based on manifest length. The record includes frontend SHA-256 values. Timing excludes translation and output generation.

Each run used a fresh Chromium process at 1420 × 960 with caching disabled. Six pairs per network condition alternated network and build order over 24 runs. CDP limited both directions to 2,500,000 bytes/s and added 40 ms latency in the throttled case. Values show medians and ranges.

| Network | Original | Revised | Pairs faster with revision |
| --- | ---: | ---: | ---: |
| Loopback | 1,619 ms (1,433–1,815) | 1,550.5 ms (1,268–2,141) | 4 / 6 |
| Simulated 20 Mbps, 40 ms | 9,185 ms (8,892–9,636) | 5,399 ms (5,207–5,826) | 6 / 6 |

The loopback difference was 68.5 ms with mixed pairs. The throttled median fell by 3.786 s (41.2%). In both cases initial PDF data fell from 15.44 to 5.69 MiB. Initial 206 responses rose from 88 to 94 and full-file 200 responses fell from two to zero. A 200 indicates headers arrived. The old loader could abort the body. Other layouts, image compression and latency can change these results.

### Containers and offline assets

The [offline test](measurements/offline.json) exported a native `offline_assets_*.zip` from a standalone wheel, imported it in a fresh home with Python network access disabled and ran `doctor`. The 223,571,497-byte ZIP restored 182 files totaling 352,451,566 bytes. Two exports differed in archive digest but passed CRC checks and matched by filename and content. The [retest](measurements/review.json) repeated export and offline restore and matched all 182 files. OCR language data remains a separate system requirement.

The [isolated container test](measurements/container.json) used a non-root Linux amd64 image of 836,918,706 bytes. A temporary proxy CA was mounted during build as a BuildKit secret and excluded from the runtime image. The test ran with `--network none --read-only`, writable temporary filesystems at `/data` and `/tmp`, a container-local simulator and a previously exported asset ZIP. Node.js was absent. UID and GID were 10001. The model used `CPUExecutionProvider`.

After three document types ran on the original full image, `/data/checked` hosted a retest of font and word-boundary fixes. The image ID, size and application digest refer to that historical build.

The [runtime retest](measurements/container-current.json) separately rebuilt the Dockerfile's system environment. The Python base, runtime settings and four system package versions matched the full image, though the rebuilt system layer differed in bytes. With network disabled and a read-only root, verified dependencies were installed under temporary `/data`. The test checked wheel and acceptance module digests, removed installation write permissions and confirmed imports from `/data/lib/python3.14/site-packages`. The recorded 131,996,944 bytes cover the runtime environment alone. This test did not rebuild the full release image with the updated wheel.

The original cloud workspace ran `tail` as PID 1 and could retain zombie children when parents exited early. The delivery image uses `tini`. Tests ran `--version` through the default entry point and verified that adopted children disappeared from `/proc` after exiting.

The [container checks](../scripts/check_container.py) covered shared-mode 401 and 403, increasing SSE IDs, HTTP 206, readable PDFs and workspace cleanup. Plain text and scan fixtures translated two and four paragraphs respectively with matching position-sorted markers. The rich fixture translated seven paragraphs and passed search, color, weight and italic checks for five phrases. One batch ZIP contained all six output files.

### Windows portable package

The [packager](../scripts/windows_portable.py) assembled `pdftrans-3.0.0-win-x64.zip` on Linux. Checks covered CRC, root folder, startup and shutdown scripts, 80 package metadata records against the lock, all wheel files and the official embedded `python.exe`, `pythonw.exe`, `python314.dll` and `python314.zip`. Adding the sample glossary once overwrote the output filename. The packager now derives it from the root folder and has a [regression test](../tests/unit/test_build.py).

The current build compiles [two native GUI launchers](../scripts/windows/launcher.c) with `clang-cl` and the Windows SDK on Windows x64, or Zig 0.14.1 on Linux. The packager checks the PE machine and subsystem before packaging. The portable ZIP links to measurement records online. The source distribution retains those records.

After the frontend build and `scripts/check_dist.py`, run `uv run --locked python scripts/windows_portable.py`. On native Windows x64, warm assets and run [`uv run --locked python scripts/check_windows.py`](../scripts/check_windows.py) to verify windowless startup, translation, rich text and shutdown.

## Reproducing the checks locally

The tests use loopback simulators. Native checks need warm engine assets and English OCR data. You can run basic and native tests separately.

```sh
uv sync --locked
uv run --locked pdftrans assets warmup
uv run --locked pdftrans doctor
uv run --locked ruff check .
uv run --locked ruff check src --select C901
uv run --locked ruff format --check .
uv run --locked pyright
uv run --locked pytest -q -W error::DeprecationWarning
uv run --locked pytest -q --engine --soak -W error::DeprecationWarning
uv run --locked python scripts/check_offline.py ./dist/offline
uv run --locked python scripts/check_rich_text.py ./dist/rich-text.json
```

Without `PDFTRANS_PAPERS` the soak test uses three historical and seven independently generated short fixtures. For the paper results, place the ten listed PDFs in one directory under their recorded names. Adjust paths in these Linux commands as needed.

```sh
uv run --locked python scripts/benchmark.py dist/cold.json
uv run --locked python scripts/benchmark_residency.py dist/residency.json
uv run --locked python scripts/benchmark_recovery.py dist/recovery.json
uv run --locked python scripts/benchmark_cache.py dist/cache.json
uv run --locked python scripts/benchmark_tokens.py dist/tokens.json
uv run --locked python scripts/benchmark_tokens.py dist/tokens-repeated.json --repeated
uv run --locked python scripts/benchmark_tokens.py dist/tokens-missing.json --missing-tag
uv run --locked python scripts/benchmark_tokens.py dist/tokens-combined.json --repeated --missing-tag
uv run --locked python scripts/benchmark_tokens.py dist/tokens-papers.json --directory /path/to/papers
uv run --locked python scripts/benchmark_warm.py /path/to/papers dist/minimal-warm.json
PDFTRANS_PAPERS=/path/to/papers PDFTRANS_SOAK_REPORT=dist/service-warm.json \
  uv run --locked pytest -qs --soak tests/integration/test_worker.py -k ten_documents
```

The cold-start script defaults to group B. For an independent v2 installation, add `--legacy-python /path/to/v2/bin/python --legacy-command /path/to/argv.json`. The JSON file is an argument array starting with an absolute legacy executable path. The benchmark replaces `{source}`, `{url}` and `{output}`. Use the simulated `test` model, dummy credentials, explicit languages and QPS, and disable term extraction and caching. Keep legacy modules in their own environment.

The initial UI build requires Node.js 26.15.1 and npm 12.2.3. Use a nonexistent target directory for clean installs. The script removes Node.js from PATH during packaging and installation. Browser automation runs separately.

```sh
cd web
npm ci
npm run format:check
npm test
npm run build
npx --no-install playwright install chromium
cd ..
uv run --locked python scripts/check_dist.py --install /tmp/pdftrans-clean --doctor --report dist/installed.json
uv run --locked python scripts/check_platforms.py dist/*.whl --report dist/platforms.json
cd web
export PDFTRANS_NODE_FREE=1
for kind in direct rebuilt; do
  export PDFTRANS_PYTHON="/tmp/pdftrans-clean/$kind/bin/python"
  npm run e2e
done
PDFTRANS_LARGE=1 npm run e2e
```

## Build migration and release

| Historical entry point | Version 3.0 |
| --- | --- |
| `release.yml` | The [release workflow](../.github/workflows/release.yml) reuses tests and Windows builds. Manual runs build and verify. Publication requires a matching version tag. |
| `rebuild.yml` | Merged into the manual release workflow using the same lock. |
| `fork-build.yml` | Merged into read-only validation and manual builds. Forks cannot trigger upstream publication. |
| `exe-build.yml` | The [Windows workflow](../.github/workflows/exe-build.yml) verifies embedded CPython 3.14.11 and locked wheel hashes, then tests module execution, windowless startup and shutdown. |
| `Dockerfile` | [Three-stage build](../Dockerfile) with digest-pinned bases and runtime UID 10001. |
| `python-test.yml` | The [test workflow](../.github/workflows/python-test.yml) rebuilds by OS and Python version and checks OCR, recovery, both packaging paths, browser behavior and an isolated container. |

The project and command use `pdftrans`. The public PyPI lookup returned 404 during the review. This gives no guarantee of name availability. The review did not register or publish anything. Confirm the name, package permissions, trusted publishing and native test results before release.
