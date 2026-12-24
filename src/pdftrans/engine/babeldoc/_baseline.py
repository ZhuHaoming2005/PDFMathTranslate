"""Minimal upstream comparison for scripts/benchmark.py. Loopback fixture only."""

from pathlib import Path


def run(source: Path, endpoint: str, output: Path, *, model=None, work: Path | None = None):
    from babeldoc.docvision.doclayout import DocLayoutModel
    from babeldoc.format.pdf.high_level import translate
    from babeldoc.format.pdf.translation_config import TranslationConfig
    from babeldoc.translator.translator import OpenAITranslator, set_translate_rate_limiter

    if not endpoint.startswith("http://127.0.0.1:"):
        raise ValueError("Expected the benchmark fixture")
    if model is not None:
        set_translate_rate_limiter(100)
    translator = OpenAITranslator(
        "en", "zh-CN", "test", base_url=endpoint, api_key="local-test", ignore_cache=True
    )
    config = TranslationConfig(
        translator,
        source,
        "en",
        "zh-CN",
        model if model is not None else DocLayoutModel.load_available(),
        output_dir=output,
        qps=100 if model is not None else 10,
        pool_max_workers=3 if model is not None else None,
        working_dir=work,
        auto_extract_glossary=False,
        use_rich_pbar=False,
        ocr_mode="auto",
    )
    result = translate(config)
    if not result.mono_pdf_path or not result.dual_pdf_path:
        raise RuntimeError("Missing output")
    return result


if __name__ == "__main__":
    import sys

    run(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
