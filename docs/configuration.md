# Configuration and translation providers

[Home](../README.md) · [Sample TOML](config.example.toml) · [HTTP API](api.md)

## Paths and precedence

Run `pdftrans profile list` before adding a profile to see the default configuration path. pdfTrans uses platformdirs and creates the file when you first save a profile. On the CLI, `-c PATH` takes precedence over `PDFTRANS_CONFIG` and the default path. The SDK accepts an `AppConfig` instance. The server loads the file at startup. Use the local administration interface or API for live changes, and restart after editing TOML by hand.

| Data | Linux default | Used by |
| --- | --- | --- |
| Configuration | `~/.config/pdftrans/config.toml` | CLI, SDK and server |
| Jobs and originals | `~/.local/share/pdftrans/workspace/` | Server only. Override with `--workspace`. |
| Translation cache | `~/.cache/pdftrans/translations.db` | CLI, SDK and server processes can share this file. |
| Models and fonts | `~/.cache/babeldoc/` | BabelDOC |

Linux and macOS use `~/.config/pdftrans/config.toml` by default. Set `XDG_CONFIG_HOME` to an absolute POSIX path to move the configuration directory. Windows uses `%APPDATA%\pdftrans\config.toml`. On Linux, XDG variables can also move the workspace and translation cache. Run `pdftrans doctor` to inspect the engine's asset paths.

For a shared server behind a TLS proxy, set `public_origin` in `[app]` to the public HTTPS origin without a path. See [deployment](deployment.md) for the required proxy settings.

## Saving profiles

Use `schema_version = 1`. Unknown fields and unsupported versions produce errors. The `[defaults]` section sets `lang_in`, `lang_out`, `profile` and `term_profile`. The first profile becomes the default. Use `--default` to choose another.

```sh
pdftrans profile set cloud --preset deepseek --prompt-key \
  --qps 8 --concurrency 16 --timeout-sec 60 \
  --quota-group research --retry-limit 2 --retry-budget-sec 180 \
  --options '{"json_mode":true,"thinking_mode":"disabled"}'
pdftrans profile set mt --provider deepl --prompt-key
pdftrans profile set compat --provider openai_compatible \
  --endpoint http://127.0.0.1:8080/v1 --model my-local-model
pdftrans profile test compat
pdftrans profile delete compat
```

`profile set` replaces the entire profile. Omitted fields revert to defaults, with one exception for the API key. Omit `--prompt-key` to keep the current key, specify it to replace it, or use `--clear-key` to remove it. Check the key whenever you change the endpoint.

Enter the API key in the web editor or at the hidden CLI prompt. The server stores `api_key` in plain text in the TOML file. Restrict access to this file and its backups. Older `api_key_env` entries are ignored. Re-enter those keys before translating. Saving a profile sends no probe. Running `profile test` sends a short request that may incur a charge.

## Translation providers

All nine adapters have local protocol tests. Native engine tests use local OpenAI-compatible and DeepL test endpoints. The tests use no paid accounts. Check model availability, regional access, billing and context limits with your provider.

| `provider` | Settings |
| --- | --- |
| `openai_compatible` | Choose a `preset` or supply both `endpoint` and `model`. The adapter appends `/chat/completions` to the base URL. |
| `deepl` | Defaults to `https://api.deepl.com/v2`. Free accounts can set `https://api-free.deepl.com/v2`. An optional `model` selects `model_type`. |
| `azure_openai` | Use the resource root URL and set `model` to the deployment name. `options.api_version` defaults to `2024-10-21`. |
| `anthropic` | Select a model for the native Messages API. The default output limit is 4,096 tokens. |
| `qwen_mt` | Select a dedicated translation model. Requests include the source and `translation_options`. |
| `azure_mt` | Translator Text 3.0. Set `options.region` when the resource requires it. |
| `tencent_mt` | Store `SecretId:SecretKey` as the API key. Requests use TC3 signing. The default region is `ap-guangzhou`. |
| `google` | Supply a Google Cloud Translation v2 API key for your project. |
| `bing` | Provide a valid Microsoft Translator bearer token. You must obtain and renew it yourself. |

Available presets are `openai`, `deepseek`, `dashscope`, `gemini`, `siliconflow`, `zhipu`, `modelscope`, `grok`, `groq` and `ollama`. See [presets.py](../src/pdftrans/translators/presets.py) or `GET /api/v1/providers` for endpoints and models. Enable the chosen model on your account or local server.

### Model and request options

Set `options.reasoning_effort` on the profile used for translation or term extraction. Leave it unset to omit the field. The editor reads `reasoning_levels` from `GET /api/v1/providers`. These are protocol choices. A particular model, gateway or API version can reject or ignore a level.

| Profile | Request behavior |
| --- | --- |
| [OpenAI-compatible](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) and [Azure OpenAI](https://learn.microsoft.com/azure/foundry/openai/how-to/reasoning) | Send `reasoning_effort` in Chat Completions. Generic choices are `none`, `minimal`, `low`, `medium`, `high`, `xhigh` and `max`. |
| [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode/) | Select `low`, `high` or `max`. With `thinking_mode` unset, the service interprets the chosen effort. Setting `disabled` hides and suppresses effort. |
| [Anthropic](https://platform.claude.com/docs/en/build-with-claude/effort) | Send `output_config.effort` on Messages requests. Choose `low`, `medium`, `high`, `xhigh` or `max` on supported models. |
| [Gemini](https://ai.google.dev/gemini-api/docs/openai), [Grok](https://docs.x.ai/docs/guides/reasoning), [Groq](https://console.groq.com/docs/reasoning) | Preset-specific choices use `reasoning_effort`. Groq's explicit `default` value differs from omitting the field. |
| DashScope, SiliconFlow, Zhipu, ModelScope and Ollama | Pass through the selected OpenAI-compatible value. Check support for the particular model before setting a level. |
| DeepL, Qwen MT, Azure Translator, Tencent MT, Google Cloud Translation and Bing | These translation adapters do not accept effort settings. |

- `json_mode = true` allows a response format parameter when the engine requests JSON and the preset supports it. Ordinary paragraph requests can still return plain text. The ModelScope preset disables this parameter by default.
- `compact_json = true` removes whitespace outside strings in LLM batch arrays and fixed JSON examples. It preserves source whitespace, escapes, terms, examples, row IDs, layout categories, formulas and style markers. It defaults to off and works independently of `json_mode`. See [token usage](tokens.md).
- `qps`, `concurrency` and `timeout_sec` default to 4, 4 and 60. `retry_limit = 2` allows two additional attempts within the `retry_budget_sec = 180` window. `options.http2` defaults to true. HTTP/1.1 also works.
- `options.context_tokens` applies after cache lookup. It limits the prepared text, including prompts, examples, terms and inline markup. The engine's paragraph token count must fit too. Chat requests reserve 8 tokens for framing plus the `max_tokens` value in the final request. The Anthropic adapter sends 4,096 by default. Adapters that omit this field, including Qwen MT, reserve only the framing tokens. Provider defaults and hidden reasoning can still use additional tokens.
- The local check uses the verified offline `o200k_base` vocabulary. Without it, variable text is bounded by its UTF-8 byte length, with a 40-token allowance for the fixed English instructions. A different provider tokenizer or template may give a different count. Local estimates never enter billed usage. Oversized batches can fall back to individual paragraphs. An oversized individual request reports `context_length` without being sent. Lower limits still allow verified cache hits.
- To share a quota across profiles, give them the same `quota_group`. The default group uses the base URL and a fingerprint of the API key. The most restrictive active QPS and concurrency limits apply. Request spacing and HTTP 429 backoff cover the entire group, including profile tests. Separate CLI processes have independent quotas.
- Automatic term extraction requires an OpenAI-compatible, Azure OpenAI or Anthropic profile. Select a separate one with `--term-profile`. For manual glossaries, follow the header in [terms.csv](../tests/fixtures/terms.csv) and save as UTF-8 CSV.

## Results, privacy and disk use

`--no-cache` bypasses local translation and term cache reads and writes, concurrent request sharing and reuse between parts. With caching enabled, pdfTrans stores validated individual responses. Batches and extracted terms can be reused in later parts after native checks. Cross-job reuse requires a verified PDF with no warnings. Nonempty term pairs must also match the exported glossary. See [reuse conditions](tokens.md).

The server retains job files for seven days by default. Automatic expiry retains final states, events and usage statistics in `state.db`. A local administrator can [delete individual jobs](api.md#deleting-a-job) and their history. Clear the shared cache separately if necessary. Models, fonts and local output PDFs have separate lifetimes. For sensitive documents, review workspace permissions, retention, endpoint choice and the provider's data policy.

```sh
pdftrans cache stats
pdftrans cache clear
pdftrans cache vacuum
pdftrans cache clear --server http://127.0.0.1:7860
```

The default target is 512 MiB of logical data. Indexes, free pages and the write-ahead log (WAL) require additional space. Eviction reduces usage to about 85% of the target after the high-water mark. Entries are limited to 256 KiB. Low disk space suspends new writes. Clearing advances the cache generation. The server waits for the worker to invalidate its memory cache before replying. Use `vacuum` while idle to reclaim disk space.

## OCR

| Mode | Behavior |
| --- | --- |
| `off` | Keep the existing text layer and warn about unprocessed scans. A scan-only document without usable text cannot be translated. |
| `auto` (default) | Recognize selected pages with at least 70% image coverage and no text other than a possible margin page number. |
| `on` | Also force the engine's OCR layout mode, which disables rich-text translation. |

PyMuPDF uses local Tesseract data to add an invisible text layer to a working copy. The original stays unchanged. Image bounds are clipped to the page. Multiple tiles are measured together on a 128 × 128 grid, counting overlap once. A short numeric page label in the top or bottom 10% of the page is masked only on the recognition copy. If a thin glyph is read as a standalone vertical bar, a higher-contrast pass can replace the OCR layer when the other words agree.

Image-heavy pages with up to 32 characters of other selectable text receive a `sparse_text` warning. They retain their existing text layer. Check those pages and any `untranslated_scans` manually. Photographs, skew, formulas and partial OCR layers can still need separate preprocessing. Strict verification checks translated paragraphs but cannot prove that OCR recognized all text in the image.

When OCR finishes without recognizing any words on a page, non-strict `auto` mode keeps that image and reports its source page in `untranslated_scans` if another selected page has usable text. If all selected pages lack usable text, the job fails with `no_text_layer`. Strict mode and `on` also fail when any requested recognition yields no words. Missing language data, recognition errors and cancellation still stop the job.

Install `eng` for English, `chi_sim` for Simplified Chinese, `chi_tra` for Traditional Chinese or `jpn` for Japanese. See [ocr.py](../src/pdftrans/engine/babeldoc/ocr.py) for other mappings. Missing local data produces `ocr_data_unavailable`. Pages stay on the engine host during OCR.
