<div align="center">

<img src="./docs/images/banner.png" width="320" alt="A scientific paper translated with its formulas intact">

<h1 id="title">PDFMathTranslate · pdfTrans 3.0</h1>

[![Python 3.12–3.14](https://img.shields.io/badge/python-3.12%E2%80%933.14-blue)](pyproject.toml)
[![License: AGPL v3](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
[![Tests](https://github.com/ZhuHaoming2005/PDFMathTranslate/actions/workflows/python-test.yml/badge.svg?branch=work)](https://github.com/ZhuHaoming2005/PDFMathTranslate/actions/workflows/python-test.yml?query=branch%3Awork)

[Preview](#preview) · [Installation and Usage](#install) · [Advanced Options](#usage) · [APIs](#downstream) · [Contributing](#conduct)

</div>

Translate scientific papers and compare them with the originals. pdfTrans uses [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.8.2 to analyze page layouts, preserve formulas and typeset translated PDFs.

- Read the translation on its own, beside the source, or on alternating pages.
- Choose a [translation provider](docs/configuration.md#translation-providers) or run a model locally.
- Use the browser, command line or Python SDK with the same profiles and output checks.

> [!IMPORTANT]
> Version 3 uses `pdftrans` for the package, command and Python import. Install it in a separate environment if you still use 2.x. Recreate your profiles before translating. The old CLI flags, configuration files and Python interfaces are incompatible with 3.0.

<h2 id="preview">Preview</h2>

![A bilingual PDF showing bold, italic and colored phrases and a formula in Chinese and English](docs/measurements/rich-text.png)

This [test document](tests/fixtures/styles.pdf) uses repeated phrases with different styles. The [browser reader](docs/measurements/rich-reader.png) can synchronize the source and translation when the page mapping is reliable. Open **Contents** to follow PDF bookmarks. Use the left and right arrows to turn pages and `+` or `-` to zoom.

<h2 id="demo">Online Service</h2>

Run `pdftrans serve` to open a local translation service, or connect to a [trusted team server](docs/deployment.md#one-trusted-team). You choose the translation endpoint before submitting your first document.

**Where your data goes.** The engine processes the PDF on the machine running pdfTrans. The provider receives text, context and relevant terminology and may charge for requests. A remote pdfTrans server also receives the original PDF and any glossary you upload. To keep document text on your computer, run both pdfTrans and your model locally.

<h2 id="install">Installation and Usage</h2>

### Installation

1. **[Windows x64](docs/deployment.md#windows-x64-portable-package)** — Extract the portable package and run `pdftrans.cmd`.
2. **[Docker](docs/deployment.md#docker)** — Build the image and mount a persistent data volume.
3. **[uv](https://docs.astral.sh/uv/)** — Install a built wheel with CPython 3.12–3.14. The wheel includes the web interface and runs without Node.js.

From the directory containing the 3.0.0 wheel, run the following commands. If you have a source checkout, follow the [build instructions](#conduct) instead.

```sh
uv tool install --python 3.14.11 ./pdftrans-3.0.0-py3-none-any.whl
pdftrans --version
pdftrans assets warmup
pdftrans doctor
pdftrans serve
```

The first warmup downloads models and fonts. For offline setup, run `pdftrans assets export ./assets` on a connected machine. Copy the directory to the target machine, run `pdftrans assets import ./assets` and check `pdftrans doctor`. Use matching engine assets. Remote translation still requires access to the provider.

### Usage

#### Web interface

Open [the local workspace](http://127.0.0.1:7860/), add a provider profile and confirm its endpoint and model. Select one or more PDFs and submit them. Each file gets a separate job with progress, warnings and usage. Download individual results or a batch ZIP.

Enable **Data saver** above the job list before opening the reader. For each PDF over 2 MiB with range support it requests 16 KiB chunks. Smaller files and the fallback loader keep the default 32 KiB. This can reduce the initial download at the cost of extra requests. Both modes keep adjacent pages ready as you scroll. The setting stays in this browser.

#### Command line

If Ollama already serves `qwen3:8b` on this machine, save it as the default profile. These commands assume you have the example PDFs in your working directory.

```sh
pdftrans profile set local --preset ollama --model qwen3:8b --default
pdftrans profile list
pdftrans run paper.pdf -o ./translated --lang-in en --lang-out zh-CN --strict
pdftrans run a.pdf b.pdf -o ./translated --pages 1,3-5 --only-selected --mode dual --dual-layout alternating
```

For a cloud provider, set its API key in the environment of the process that runs the translation. Pass only the variable name to pdfTrans. The explicit profile test sends a short sentence. The final translation example requires a [UTF-8 glossary](tests/fixtures/terms.csv).

```sh
pdftrans profile set research --preset deepseek --api-key-env DEEPSEEK_API_KEY
pdftrans profile test research
pdftrans run paper.pdf -p research --extract-terms --glossary terms.csv --no-cache -o ./out
pdftrans run --help
```

The default output files are `paper.mono.pdf` and `paper.dual.pdf`. If either name is taken, pdfTrans adds the same suffix, such as `-1`, to the whole set. A failed or partially failed file produces a nonzero exit code after the CLI finishes the remaining files.

<h2 id="usage">Advanced Options</h2>

| Goal | Option | Effect |
| --- | --- | --- |
| Choose the output | `--mode mono`, `dual` or `both` | Generate only the translation, only the bilingual PDF or both (default). |
| Change the bilingual layout | `--dual-layout alternating` | Alternate pages. The default is `side_by_side`. Add `--translation-first` to reverse the order. |
| Translate selected pages | `--pages 1,3-5 --only-selected` | Page numbers start at 1. Omit `--only-selected` to keep other pages in the output. |
| Preserve emphasis | `--ocr auto` (default) | Check bold, italic and color where the source provides evidence. Forced OCR disables rich-text translation. |
| Reject incomplete translations | `--strict` | Withhold output on failed paragraphs, lost formulas or styles, changed numeric values, wholly unchanged translations or incomplete verification. Term extraction failures and possible unit conversions remain warnings. |
| Review warnings | Open job details | Browse affected source pages in groups of 20. Open a mapped page to compare it with its translation. Expand long lists of paragraph IDs as needed. |
| Reduce repeated requests | Leave caching enabled | Reuse matching, verified translations. See [token usage](docs/tokens.md) for limits and optional compact JSON. |
| Bypass local translation reuse | `--no-cache` | Skip translation and term caches for this job. Server file retention still applies. |

Scanned pages require [Tesseract language data](docs/configuration.md#ocr). For English, install `tesseract-ocr-eng` or point `TESSDATA_PREFIX` to the directory containing `eng.traineddata`. For born-digital papers, review any flagged paragraphs in the job details. To apply style fixes to an older PDF, translate the source again.

See [configuration and providers](docs/configuration.md), the [sample TOML](docs/config.example.toml) and `pdftrans run --help` for more options.

<h2 id="downstream">Secondary Development (APIs)</h2>

### Python SDK

Install the wheel in your application's environment. This example uses your saved default profile.

```python
from pdftrans import translate

if __name__ == "__main__":
    result = translate("paper.pdf", output_dir="out", options={"strict": True})
    print(result.status, result.error, result.summary, result.warnings)
    for item in result.manifest:
        print(item.filename)
```

For several documents, import `DirectRunner` and call `runner.run(...)` inside `with DirectRunner() as runner:` to reuse the layout model. In a dedicated translation process, `DirectRunner(release_memory=True)` releases PDF image caches between documents. The multi-file CLI enables this option.

Use `aclosing` with `translate_stream` so that leaving the loop early requests cancellation and waits for cleanup.

```python
from contextlib import aclosing
from pdftrans import translate_stream


async def run():
    async with aclosing(translate_stream("paper.pdf", output_dir="out")) as events:
        async for event in events:
            if event.type == "result":
                return event.result
            print(event.stage, event.progress)
```

Guard your script's entry point because saving a PDF may start child processes. The SDK respects the host's multiprocessing settings. On Linux with Python 3.12 or 3.13, consider calling `multiprocessing.set_start_method("forkserver")` before starting threads.

### HTTP API

Local CLI and SDK calls manage their own quotas and output files. To use a shared queue and quota, run `pdftrans run paper.pdf --server http://127.0.0.1:7860 -o ./out`. Set `PDFTRANS_TOKEN` on clients that need authentication. The [HTTP API guide](docs/api.md) covers uploads, progress events, retries and downloads.

<h2 id="langcode">Language Codes</h2>

The defaults are English (`en`) to Simplified Chinese (`zh-CN`). Set `--lang-in` and `--lang-out` to change them. Other examples include `zh-TW`, `ja`, `ko`, `de` and `fr`. The [language mapper](src/pdftrans/config/languages.py) normalizes aliases and converts tags for each provider. Check that your model supports the language pair.

<h2 id="acknowledgement">Acknowledgements</h2>

- [PDFMathTranslate 1.x](https://github.com/Byaidu/PDFMathTranslate) and [PDFMathTranslate-next](https://github.com/PDFMathTranslate-next/PDFMathTranslate-next) for the earlier releases.
- [BabelDOC](https://github.com/funstory-ai/BabelDOC), [DocLayout-YOLO](https://github.com/opendatalab/DocLayout-YOLO) and [BabelDOC Assets](https://github.com/funstory-ai/BabelDOC-Assets) for PDF translation, layout analysis and fonts.
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF), [Tesseract](https://github.com/tesseract-ocr/tesseract) and [PDF.js](https://mozilla.github.io/pdf.js/) for PDF processing, OCR and browser rendering.

pdfTrans is distributed under the [GNU AGPL v3](LICENSE) without warranty. Third-party components and assets retain their own licenses.

<h2 id="conduct">Before You Submit Code</h2>

The development build uses uv 0.14.0, Node.js 26.15.1 and npm 12.2.3. From the repository root, run the following commands.

```sh
uv sync --locked
cd web
npm ci
npm run build
cd ..
uv run --locked pdftrans serve
```

Stop the server before running `uv run --locked pytest -q`. Build the frontend before running `uv run --locked python scripts/check_dist.py` to verify the packages.

- [Architecture and maintenance](docs/architecture.md) explains how jobs run and how pdfTrans verifies output.
- [Validation and reproduction](docs/validation.md) lists test commands, platform coverage and measurements.
- [Refactoring review](docs/refactoring-audit.md) records design decisions, style repairs and known limits.

<h2 id="contrib">Contributors</h2>

Thanks to the [contributors](https://github.com/ZhuHaoming2005/PDFMathTranslate/graphs/contributors) who built and tested PDFMathTranslate. When reporting a problem, include the version, platform and steps to reproduce it. Remove credentials and confidential document text.

<h2 id="star_hist">Star History</h2>

[View the repository's star history](https://star-history.com/#ZhuHaoming2005/PDFMathTranslate&Date)
