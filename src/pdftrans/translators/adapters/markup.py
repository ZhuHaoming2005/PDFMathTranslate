"""Encode engine placeholders in the inline formats supported by MT providers."""

import html
import re
from dataclasses import replace
from html.parser import HTMLParser

from ..types import Payload, TranslateResponse, TranslationError

_TOKEN = re.compile(r"<style id='(\d+)'>|</style>|\{v(\d+)\}")


def inline_text(text: str, *, xml: bool = False) -> tuple[str, bool]:
    """HTML style elements contain CSS and would hide the text from the translator."""
    parts: list[str] = []
    offset = 0
    for token in _TOKEN.finditer(text):
        parts.append(html.escape(text[offset : token.start()], quote=False))
        if token[1]:
            parts.append(f'<span id="pdftrans-{token[1]}">')
        elif token[2]:
            parts.append(
                f"<ph>{token[0]}</ph>" if xml else f'<span class="notranslate">{token[0]}</span>'
            )
        else:
            parts.append("</span>")
        offset = token.end()
    if not parts:
        return text, False
    parts.append(html.escape(text[offset:], quote=False))
    return "<p>" + "".join(parts) + "</p>", True


class _InlineParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str]] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attributes = dict(attrs)
        marker = attributes.get("id") or ""
        end = ""
        if tag == "span" and re.fullmatch(r"pdftrans-\d+", marker):
            self.parts.append(f"<style id='{marker.removeprefix('pdftrans-')}'>")
            end = "</style>"
        elif tag not in {"p", "ph"} and not (
            tag == "span" and attributes.get("class") == "notranslate"
        ):
            raise TranslationError("invalid_placeholders")
        self.stack.append((tag, end))

    def handle_endtag(self, tag: str):
        if not self.stack or self.stack[-1][0] != tag:
            raise TranslationError("invalid_placeholders")
        self.parts.append(self.stack.pop()[1])

    def handle_data(self, data: str):
        self.parts.append(data)

    def handle_comment(self, data: str):
        raise TranslationError("invalid_placeholders")


def decode_response(payload: Payload, response: TranslateResponse) -> TranslateResponse:
    if payload.response_format == "text" or not isinstance(response.text, str):
        return response
    if payload.response_format == "escaped":
        return replace(response, text=html.unescape(response.text))
    parser = _InlineParser()
    parser.feed(response.text)
    parser.close()
    if parser.stack:
        raise TranslationError("invalid_placeholders")
    # The common validator also checks IDs, nesting, contents and multiplicity.
    return replace(response, text="".join(parser.parts))
