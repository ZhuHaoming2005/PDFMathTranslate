# Reducing LLM token usage

[Configuration](configuration.md) · [Cache implementation](architecture.md#caching-and-upgrades) · [Validation](validation.md)

## How to keep an existing translation

**Download the completed file again** if it is still available. After a disconnect, look up the job ID or resubmit the identical request with its original `Idempotency-Key`. Both avoid starting a second job. Changing mono or bilingual layout requires typesetting again, but verified text may be reusable. To translate fewer pages, use `--pages`. Add `--only-selected` to omit the remaining pages from the output.

| Situation | Default behavior | When more calls may be needed |
| --- | --- | --- |
| Identical individual requests arrive together | One caller sends the request per process and cache generation. Others wait for a committed result without using network slots. One can take over if the first fails or cancels. | Failure, unwritable cache, cache clear or `--no-cache` |
| A batch repeats | Hash the entire request. After paragraph acceptance and PDF checks, store ordered translations and verified fallback references. Restore IDs and recheck markers on read. | Endpoint, model, language, terms, heading context, order, layout, styles or effective parameters changed. |
| A later part repeats an earlier batch | Before cleanup, check every row's source, target, markers and fallback status. Reuse accepted batches in memory and validate each row again. | Pending acceptance, changed context, cache clear or bypass |
| A few rows are empty, too short or have broken tags | If structure, count and IDs are reliable, BabelDOC retries only damaged rows. Accepted replacements can be referenced later. Rejected content stays out of the cache. | Bad IDs, missing rows, truncation, malformed structure or total failure require full fallback. Missing evidence or expired, replaced or evicted references force a fresh batch. |
| JSON object mode | Accept a single wrapper field named `translations`, `items` or `results`. Check IDs, order, content and markers. | Extra fields, ambiguity or damaged content |
| Automatic term extraction repeats | Reuse identical requests with matching engine records and glossary evidence, including verified empty lists. | Previous failure, absent source terms, matches only after normalization, discarded translations or changed extractor settings |
| A manual glossary changes | LLM reuse follows the effective terms in each prompt. Unused new terms leave other calls intact. | A term, glossary name or ordering changes the prompt. Individual MT still uses the whole file digest. |

A hit reuses the earlier wording. Fresh sampling may produce a different translation. Verification covers response structure, layout and extractable text. Review language quality separately. Clear the cache if the provider changes a model under the same name. Use `--no-cache` to regenerate text or prevent local translation cache writes.

You can leave older cache entries in place. Reads recheck visible text, formulas and style placeholders. One thread replaces an invalid individual record. Batch and term checks use a [shared tracking reader](../src/pdftrans/engine/babeldoc/compatibility/tracking.py) that rejects duplicate JSON fields. To apply typesetting repairs to an existing PDF, retranslate the source.

[Retry idempotency](api.md#retrying-safely) still applies with `--no-cache`. Repeating the same retry request and key creates only one job.

`context_tokens` limits outgoing requests. Verified batches remain usable after lowering the limit. Misses still face the limit and may trigger individual fallback. Lowering it does nothing to shorten a prompt.

### Batch reuse requirements

The [pipeline](../src/pdftrans/translators/pipeline.py) stores accepted translations separately from raw provider responses. The [acceptance checks](../src/pdftrans/engine/babeldoc/compatibility/accepted.py) require the following evidence.

1. Before cross-job storage, `translation.json.zst` must cover expected parts and pages. At least one paragraph must be translated. Outputs must reopen and pass checks for formulas, styles, mapping and integrity without warnings.
2. Recorded prompt and returned result digests must match the callback. Every row ID must appear exactly once. Directly accepted rows must be error-free and match the paragraph source and final output. Repeated batches need independent, complete evidence with identical answers each time.
3. Each [fallback row](../tests/unit/test_recovered.py) must match an actual individual request in the same part, generation and pipeline, including both native and marked inputs. The engine must confirm intact placeholders, no error or further fallback and matching final text. At least one original row must be accepted directly or independently reproduced exactly.

Fallback references contain the individual key and accepted translation digest. A missing or changed target invalidates the whole batch on read. BabelDOC can still request individual checks after reconstruction. Those individual hits count toward `cache_hits`.

Reuse operates on complete batches. A sentence from one paper cannot be inserted into a different batch. Translation entries exclude headings as separate metadata, prompts, raw HTTP replies and keys. Translations may include source fragments. Temporary tracking files can contain complete context and follow workspace cleanup rules.

Missing, corrupt or unmatched tracking records, or individual files over 16 MiB, prevent the affected reuse. Limits are 4,096 pending batch requests per job, 4,096 distinct individual fallbacks per part and 8 MiB for translations, digests and references combined. Both cache tiers enforce generation, entry size and free-space checks. Explicit profile tests always send a request.

### Automatic term extraction

`--extract-terms` defaults to off. [Term verification](../src/pdftrans/engine/babeldoc/compatibility/terms.py) matches prompts, replies and occurrence counts per part. Each source term must occur literally in the input. Its pair must appear in the engine frequency record and selected glossary. Cross-job reuse also checks the final CSV. A failed pair invalidates that extraction as a whole. Results from separate extractions stay separate.

The term cache stores source positions within the same request, translated terms and verification digests. Identical source and target terms are reconstructed by position. A verified `[]` produces no term file, including on replay. Missing replies, authentication failure, truncation, malformed data or an absent CSV cannot establish a valid empty list.

Each job allows 4,096 extraction callbacks and 1 MiB of verified terms and digests. Each evidence file is limited to 16 MiB. Overflow or corrupt records disable reuse for the affected entries while allowing delivery. `--no-cache` and cache clearing also apply to terms. Translated terms can contain source fragments.

## Reducing input on the first run

In the profile editor, expand the retry, quota and model options and enable compact batch JSON. On the CLI, set `compact_json` on a new profile.

```sh
pdftrans profile set compact --preset deepseek --prompt-key \
  --options '{"compact_json":true}'
pdftrans run paper.pdf -p compact --strict -o ./out
```

This opt-in setting removes formatting whitespace outside strings in batch arrays and recognized paired JSON examples. It preserves spaces in text, newlines, Unicode escapes, formulas, styles, examples, IDs, layout labels, terms and instructions. Individual calls, term extraction, MT and unrecognized inputs remain unchanged. The JSON values stay the same, but tokenization changes and may affect wording or fallback rates.

**Keep the existing setting when a useful cache is warm.** In a [seven-run comparison](measurements/tokens-toggle.json) with terms enabled on `academic.pdf`, cold usage was 5,844 simulated tokens with default formatting and 5,659 with compact JSON. Switching after a default run resent five batches for 3,267 tokens. Three term calls and three individual fallbacks still hit the cache. Repeating either format then sent zero requests. All seven outputs matched in page text, pixels, paragraph counts and four terms.

Leave automatic extraction off if you only need a supplied `--glossary terms.csv`. Glossaries, thinking mode, part size and minimum text length can change results. Shortening context, skipping short paragraphs, disabling fallback and capping output can affect quality.

## Reading usage

Job details separate `main`, `fallback`, `retry` and `term`. Each local callback satisfied from cache adds one `cache_hits` entry, even for a whole batch. Provider-reported `cached_tokens` usually form part of input tokens. Avoid double counting them or assuming they are free. Unconfirmed usage such as timed-out calls appears separately. Use the provider bill for actual cost.

## Measured savings

The experiments use `o200k_base` on message bodies and fixed replies from local simulators. Tokenizers, prices and sampling vary by model. Totals combine input and output for volume comparisons only. Their unit prices can differ.

In the [context limit comparison](measurements/tokens-context.json), two builds each translated [styles.pdf](../tests/fixtures/styles.pdf) twice in one `DirectRunner` starting with an empty cache. Both sent two batches for 1,556 tokens initially. Setting `context_tokens` to 96 on the second run previously rejected both batches before lookup and sent four fallback requests (969 input, 109 output). The revised order reused both batches with zero requests. All four PDFs matched in text, 144 dpi pixels and five emphasis spans. [Engine tests](../tests/babeldoc_bridge/test_engine.py) also cover a previously retried row.

The [package comparison](measurements/tokens-comparison.json) covered concurrent misses, an invalid first response and a single damaged batch row. All eight callers in the first case received identical marked text. In the second, the first caller retained its validation error and seven succeeded. The third bypassed cache. Both builds translated seven paragraphs and preserved five spans, extracted text and 144 dpi pixels.

| Scenario | Calls | Input tokens | Output tokens | Total reduction |
| --- | ---: | ---: | ---: | ---: |
| Eight identical concurrent requests | 8 → 1 | 200 → 25 | 160 → 20 | 87.5% |
| Same requests, first reply missing markup | 8 → 2 | 200 → 50 | 152 → 32 | 76.7% |
| One row missing markup across two batches | 8 → 3 | 2,720 → 1,504 | 462 → 318 | 42.7% |

[Four runs per fixture](measurements/tokens.json) compared reuse and compaction in one package. Page text, pixels and translation counts matched.

| Fixture | First → repeat calls | First → repeat total tokens | Uncached input, default → compact |
| --- | ---: | ---: | ---: |
| `styles.pdf`, 1 page | 2 → 0 | 1,556 → 0 | 1,252 → 1,135 (9.3%) |
| `academic.pdf`, 3 pages | 8 → 0 | 3,871 → 0 | 3,356 → 3,171 (5.5%) |

The rich-text fixture used fixed Chinese translations. The academic simulator prefixed the original, often triggering similarity and length checks. Before fallback verification, the repeat still needed three calls and 1,867 simulated tokens. Afterwards all five batches and three individual fallbacks ran locally. Compaction retained the simulated responses and individual inputs. Savings overlap, so the percentages cannot be added.

### Nine adapters sharing one cache directory

The [protocol comparison](measurements/protocol-cache.json) ran all nine adapters in order twice on one rich-text page from an installed package. The three LLM protocols enabled term extraction. Each run translated seven paragraphs and preserved five styles. Each adapter's second run matched its own first run in text and 144 dpi pixels.

| Protocol | First calls per adapter | First hits | Repeat calls | Repeat hits |
| --- | ---: | ---: | ---: | ---: |
| OpenAI-compatible, Azure OpenAI, Anthropic | 3 (two batches and one extraction) | 0 | 0 | 3 |
| DeepL, Qwen MT, Azure MT, Tencent MT, Google, Bing | 3 | 4 | 0 | 7 |

The first round sent 27 requests. All 51 callbacks in the second ran locally. Providers remained isolated. Five MT rows shared text and emphasis boundaries and could reuse the first translation with each occurrence's own colors and fonts. A batch can contain multiple rows, so four individual hits cannot predict LLM savings.

### Ten papers, 48 pages

The [installed wheel retest](measurements/review.json) reproduced the [per-paper results](measurements/tokens-papers.json) for this [paper list](measurements/papers.json). Each paper started with an empty cache and ran four times. Each round translated 671 paragraphs, skipped 363 and recorded zero failures or warnings. Text, 144 dpi pixels and paragraph counts matched across runs. An older build with caching disabled also matched all 48 pages in text and pixels. Lowered limits and repeated submissions were measured separately.

| Run | Batches | Fallbacks | Hits | Input | Simulated output | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Default first run | 180 | 302 | 5 | 228,976 | 78,938 | 307,914 |
| Default repeat | 0 | 0 | 487 | 0 | 0 | 0 |
| Earlier repeat, only intact batches and individual hits | 149 | 0 | 338 | 112,080 | 42,535 | 154,615 |
| Cache disabled | 180 | 307 | 0 | 230,209 | 79,068 | 309,277 |
| Cache disabled, compact JSON | 180 | 307 | 0 | 221,023 | 79,068 | 300,091 |

- **First run.** Five reused fallbacks saved 1,233 input and 130 output tokens, about 0.4% overall. `fortin12a.pdf`, `rieck12a.pdf` and `zeng12a.pdf` had one, two and two hits respectively. The other seven matched uncached usage.
- **Repeat.** All 180 batches and 307 individual callbacks ran locally. Parsing, typesetting and verification still ran. Across two translations per paper, simulated usage fell from 618,554 uncached tokens to 307,914 with defaults, about 50.2%.
- **Fallback verification.** Only 31 batches passed directly. The earlier build resent the 149 that had fallen back. Verified individual references now reconstruct them. Prefixing the original produced unusually frequent fallbacks. Real wording, failure rates, capacity, context and model revisions affect reuse.
- **Compact input.** Batch input fell from 130,634 to 121,448 tokens, saving 9,186 or 7.0%. Including 99,575 unchanged fallback tokens gives 4.0% overall input savings. The default keeps examples, terms and headings because they affect translation conditions.

### Repeated pages in one document

The [three-page test](measurements/tokens-repeated.json) repeated `styles.pdf` three times. The earlier version could reuse accepted batches but could not distinguish repeated tracking records. The native engine also removed each part's records before document completion.

| Layout | Earlier first / repeat calls | Revised first / repeat calls | Two-run total tokens |
| --- | ---: | ---: | ---: |
| One part | 5 / 2 | 5 / 0 | 5,485 → 4,187 |
| One page per part | 6 / 6 | 2 / 0 | 9,336 → 1,556 |

In one part, two of the five initial batches were identical. Independent checks of group IDs and rows allowed complete reuse on repeat. With one page per part, the last two parts reused both batches from the first. The repeat hit all six. Each run translated 21 paragraphs, preserved 15 emphasis spans and matched page text and 144 dpi pixels. On ordinary papers, splitting can change heading and paragraph context and increase requests.

### Repeated pages with damaged style tags

The [fallback test](measurements/tokens-recovered.json) removed tags from one row of each multi-row styled batch. BabelDOC retried damaged rows individually. Each run matched the intact control in 21 translated paragraphs, 15 emphasis spans, text and pixels.

| Layout | Uncached calls | First calls | Repeat calls | Total tokens, uncached → first → repeat |
| --- | ---: | ---: | ---: | ---: |
| Three pages together | 10 | 7 | 0 | 5,517 → 4,657 → 0 |
| One page per part | 9 | 3 | 0 | 5,466 → 1,822 → 0 |

With separate parts, the first sent two batches and one individual retry. Later parts rebuilt both batches using the verified individual result. On repeat, the engine accepted all six reconstructed batches directly.

### With automatic term extraction

Both builds in the [term comparison](measurements/tokens-terms.json) reused batches and fallbacks. The earlier build repeated extraction each time. The simulator recognized four predefined terms. Each build ran first, repeat, uncached and uncached compact modes. All eight outputs per case matched in text, 144 dpi pixels, paragraph counts and sorted CSV pairs.

| Fixture | Exported terms | Earlier first / repeat calls | Revised first / repeat calls | Two-run total tokens |
| --- | ---: | ---: | ---: | ---: |
| `styles.pdf` | 1 | 3 / 1 | 3 / 0 | 2,572 → 2,148 |
| `academic.pdf` | 4 | 11 / 3 | 11 / 0 | 7,138 → 5,844 |
| Three identical pages together | 1 | 8 / 3 | 8 / 0 | 7,151 → 5,879 |
| Three identical pages in separate parts | 1 | 5 / 3 | 3 / 0 | 4,268 → 2,148 |

The first two cases saved 424 and 1,294 simulated tokens on repeat. In separate parts, one extraction and two batches served all three pages. Extraction changes the main prompt, so both sides of this comparison enabled it.

The [combined experiment](measurements/tokens-styles-terms.json) also dropped one row's markup per multi-row styled batch. Uncached, first and repeat calls were 13, 10 and 0 together or 12, 4 and 0 in separate parts. In the latter case totals fell from 7,455 to 2,485 to zero. The first part needed one extraction, two batches and one fallback. Both layouts matched their intact controls in 21 paragraphs, 15 spans, one exported term and page pixels.

### Term costs across ten papers

[Four additional runs](measurements/tokens-terms-papers.json) enabled extraction on the same 48 pages. The simulator checked 16 candidate terms. Each paper exported 8–13 terms, totaling 107. Each round translated 671 paragraphs and skipped 363. Each paper matched across runs in text, pixels and sorted terms.

| Run | Batches | Fallbacks | Extractions | Hits | Input | Output | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Default first | 180 | 302 | 91 | 5 | 315,589 | 83,131 | 398,720 |
| Default repeat | 0 | 0 | 0 | 578 | 0 | 0 | 0 |
| Cache disabled | 180 | 307 | 91 | 0 | 316,822 | 83,261 | 400,083 |
| Cache disabled, compact JSON | 180 | 307 | 91 | 0 | 307,636 | 83,261 | 390,897 |

The 91 extractions used 65,135 tokens. Term hints added another 25,671 input tokens to main and fallback calls. The 90,806 extra tokens represented about 29.5% of initial usage without extraction. Full reuse on repeat saved about 50.2% over two uncached runs.

Fixed replies could not measure how terms influence a real model's choices. Use only `--glossary` if you already have all needed terms. Keep extraction enabled when you need new ones.

### Editing a manual glossary

The [package comparison](measurements/tokens-glossary.json) used the three-page `academic.pdf` with `energy`, `field` and `Heat` in `terms.csv`. It added an unused `asteroid` entry, then changed the Chinese translation of `Heat`. The simulator applied it to headings and body text and optionally extracted `Fluid`, `Wave` and `transfer`.

| Change | Extraction | Earlier → revised calls | Earlier → revised tokens | Revised requests |
| --- | --- | ---: | ---: | --- |
| Add unused term | Off | 7 → 0 | 4,138 → 0 | None |
| Add unused term | On | 10 → 0 | 5,814 → 0 | None |
| Change page-three term | Off | 7 → 1 | 4,138 → 756 | One batch |
| Change page-three term | On | 10 → 2 | 5,814 → 1,281 | One batch and one extraction |

Changing the active term saved 81.7% and 78.0% respectively. Only changed JSON bodies were resent. Page three used the new term. Pages one and two retained their text and pixels. All pages matched uncached output in text, 144 dpi pixels, paragraph counts and glossary. Repeating the edit or restoring the original sent no requests.

The [configuration mapper](../src/pdftrans/engine/babeldoc/config_mapper.py) uses the full effective LLM prompt including terms, without adding a separate CSV digest. Old file-based keys may miss once. Keep the glossary filename stable if it appears in prompts. A changed prompt requires its complete batch context.

The [service retest](measurements/tokens-glossary-service.json) enabled extraction and switched from a direct wheel to a rebuilt one after submission, keeping workspace and cache. Reusing the original idempotency key with a changed glossary returned 409 before and after restart. With fresh keys, initial, unused-term, active-term and bypass jobs sent 10, 0, 2 and 10 requests. Downloads matched SDK text, pixels and three exported terms.

### Changing one word in the source

The test replaced `examines` with `explores` on page three of [academic.pdf](../tests/fixtures/academic.pdf). The sequence was original, revision, repeated revision, uncached revision and original again. Extraction on and off used independent caches.

| [Revision test](measurements/tokens-revisions.json) | Uncached → reused calls | Hits | Total tokens | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Extraction off | 8 → 1 | 7 | 3,871 → 602 | 84.4% |
| Extraction on | 11 → 2 | 9 | 5,844 → 1,122 | 80.8% |

Full JSON body digests showed only previously unseen calls, one two-row batch and optionally one extraction. The first two pages matched the original translation. The revised PDF matched its uncached control in text, pixels, paragraph counts and glossary. Repeating either version sent no requests. Changes to headings, pagination or paragraph count can affect context on other pages.

### Restarting, renaming and switching models

[Five CLI runs](measurements/tokens-cli.json) used separate `pdftrans run` processes, one isolated cache shared by direct and rebuilt installations, `styles.pdf` and a simulator that dropped one style marker. Each run checked actual requests against CLI usage.

| Run in order | Calls | Hits | Tokens | Cache entries |
| --- | ---: | ---: | ---: | ---: |
| Revision v1, mono | 3 | 0 | 1,822 | 3 |
| Switch installation, rename file, generate both | 0 | 2 | 0 | 3 |
| Add `--no-cache` | 3 | 0 | 1,822 | 3 |
| Change the former model revision setting to v2 (historical build) | 3 | 0 | 1,822 | 6 |
| Restore v1 and generate both | 0 | 2 | 0 | 6 |

Mono text and pixels matched throughout. Both bilingual outputs retained all five styles. Renaming the PDF alone leaves keys intact. Layout changes that affect segmentation or heading context can invalidate batches.

### Submitting through the service

The [service test](measurements/tokens-service.json) used an isolated workspace and cache, automatic extraction and one dropped style marker. After job two, the rebuilt package restarted the service in the same workspace.

| Job | Calls | Hits | Simulated tokens |
| --- | ---: | ---: | ---: |
| Initial | 4 | 0 | 2,485 |
| New filename and key, both outputs | 0 | 3 | 0 |
| New key after restart | 0 | 3 | 0 |
| `no_cache=true` | 4 | 0 | 2,485 |
| After clearing the test cache | 4 | 0 | 2,485 |

The first job sent two batches, one extraction and one fallback. On reuse the engine accepted both reconstructed batches directly, so three hits sufficed. All five mono outputs matched in text, pixels, styles and terms. Events and job details agreed with actual requests.

Repeating the original key during execution, after completion or after restart returned the same job ID. Different options with that key returned 409. Reusing a job avoids typesetting. A new job processes the PDF again and consults the translation and term caches.

### How long a cache hit takes

The [wall-time test](measurements/tokens-wall-time.json) used three-page `academic.pdf` with strict checks, extraction and mono output. After a plain-text warmup, one `DirectRunner` produced nine PDFs. Each round rotated mode order and cleared the dedicated cache before the cold run. The local simulator delayed each request by 250 ms with concurrency one.

| Mode | Calls per run | Tokens per run | Median of three |
| --- | ---: | ---: | ---: |
| Empty cache | 11 | 5,844 | 13.38 s |
| All hits | 0 | 0 | 10.80 s |
| Bypass | 11 | 5,844 | 13.99 s |

Full reuse saved 2.58 seconds (19.3%) against a cold run. Timing covered parsing, translation, typesetting, checks, publication and cleanup inside `DirectRunner.run`. Subsequent comparison found matching page text, 144 dpi rendering, paragraph counts and four terms across all nine outputs. Provider latency, parallelism and document complexity affect runtime. Downloading a completed output also avoids the local steps.

## Reproduction

Run the [benchmark](../scripts/benchmark_tokens.py) from a source checkout with offline assets ready. It uses loopback only and counts message bodies and simulated replies with `o200k_base`, excluding chat envelopes and internal reasoning. Reports store filenames, statistics and page digests without body text. Each round checks requests, itemized usage, text, 144 dpi pixels and paragraph counts.

```sh
uv run --locked python scripts/benchmark_tokens.py tokens.json
uv run --locked python scripts/benchmark_tokens.py repeated.json --repeated
uv run --locked python scripts/benchmark_tokens.py missing.json --missing-tag
uv run --locked python scripts/benchmark_tokens.py combined.json --repeated --missing-tag
uv run --locked python scripts/benchmark_tokens.py terms.json --extract-terms
uv run --locked python scripts/benchmark_tokens.py repeated-terms.json --extract-terms --repeated
uv run --locked python scripts/benchmark_tokens.py repeated-styles-terms.json --extract-terms --repeated --missing-tag
uv run --locked python scripts/benchmark_tokens.py papers.json --directory ./papers
```

For the ten-paper term experiment, put the papers in `./papers` and run the following Python script in the development environment from the repository root. It replaces the simulator's four terms with the recorded 16 candidates for this process only.

```python
import json
import sys
from pathlib import Path

from scripts import benchmark_tokens

if __name__ == "__main__":
    record = Path("docs/measurements/tokens-terms-papers.json")
    vocabulary = json.loads(record.read_text(encoding="utf-8"))["vocabulary"]
    benchmark_tokens.TERMS.clear()
    benchmark_tokens.TERMS.update(vocabulary)
    sys.argv = [
        "benchmark_tokens",
        "terms-papers.json",
        "--directory",
        "./papers",
        "--extract-terms",
    ]
    benchmark_tokens.main()
```
