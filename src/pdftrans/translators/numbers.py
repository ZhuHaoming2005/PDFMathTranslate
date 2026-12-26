"""Conservative checks on printed quantities, independent of word order."""

import re
import unicodedata
from collections import Counter
from decimal import Decimal, DecimalException, Inexact, InvalidOperation, localcontext
from typing import Literal

_IGNORE = re.compile(r"https?://\S+|\(cid:\d+\)|\{v\d+\}|</?style\b[^>]*>", re.IGNORECASE)
_AMBIGUOUS = re.compile(r"(?<![\d.,])([1-9]\d{0,2})[.,](\d{3})(?!\d|[.,]\d)")
_SCALES = {
    "hundred": 100,
    "thousand": 1000,
    "million": 10**6,
    "billion": 10**9,
    "trillion": 10**12,
    "百": 100,
    "千": 1000,
    "万": 10**4,
    "十万": 10**5,
    "百万": 10**6,
    "千万": 10**7,
    "亿": 10**8,
    "十亿": 10**9,
    "百亿": 10**10,
    "千亿": 10**11,
    "万亿": 10**12,
}
# One entry per printed unit. Canonical values use integral micro-units so
# common conversions stay exact without rounding close but distinct quantities.
_MEASURES = {
    "kg": ("mass", 10**9, "千克 公斤 kilogram"),
    "g": ("mass", 10**6, "克 gram"),
    "mg": ("mass", 1000, "毫克 milligram"),
    "μg": ("mass", 1, "微克 microgram"),
    "km": ("length", 10**9, "公里 千米 kilometer kilometre"),
    "m": ("length", 10**6, "米 meter metre"),
    "cm": ("length", 10**4, "厘米 centimeter centimetre"),
    "mm": ("length", 1000, "毫米 millimeter millimetre"),
    "μm": ("length", 1, "微米 micrometer micrometre"),
    "l": ("volume", 10**6, "升 liter litre"),
    "ml": ("volume", 1000, "毫升 milliliter millilitre"),
    "μl": ("volume", 1, "微升 microliter microlitre"),
    "μs": ("time", 1, "微秒 microsecond"),
    "ms": ("time", 1000, "毫秒 millisecond"),
    "s": ("time", 10**6, "秒 second sec"),
    "min": ("time", 60 * 10**6, "分钟 minute"),
    "h": ("time", 3600 * 10**6, "小时 hour hr"),
    "day": ("time", 86400 * 10**6, "天 日 day"),
    "week": ("time", 604800 * 10**6, "周 星期 week"),
}
_NAMES = {name: symbol for symbol, (_, _, names) in _MEASURES.items() for name in names.split()}
_SYMBOLS = {"L": "l", "mL": "ml", "μL": "μl"}
_MEASURE = "|".join([*_MEASURES, *_SYMBOLS])
_ENGLISH = "|".join(name for name in _NAMES if name.isascii())
_CHINESE = "|".join(name for name in _NAMES if not name.isascii())
_NUMBER = re.compile(
    r"(?P<number>(?:(?<![\dA-Za-z])[+-])?)"
    r"(?P<body>(?:\d+(?:[.,]\d+)*|(?<!\w)[.,]\d+)(?:[eE][+-]?\d+)?)"
    r"\s*(?:(?P<scale>(?i:hundred|thousand|million|billion|trillion)s?(?![a-zA-Z])"
    r"|[十百千万]亿|[十百千]万|[万亿百]|千(?!克|米))\s*)?"
    rf"(?P<unit>[%‰]|(?:{_MEASURE}|(?i:(?:{_ENGLISH})s?)"
    # Retain unknown abbreviations such as kPa / MPa instead of treating both as counts.
    r"|[a-zμ][A-Z][a-z]{0,2}|[A-Z]{2,5}[a-z]{0,2})(?![a-zA-Z])"
    rf"|{_CHINESE})?"
)

type _Values = Counter[tuple[Decimal | str, str]]


def _normalized(text: str) -> str:
    # A full-width comma separating two list items is punctuation, not
    # the decimal separator inserted by Unicode normalization.
    text = re.sub(r"(?<=\d)，(?=\d{1,2}(?!\d))", " ", text)
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    text = _IGNORE.sub(" ", text)
    return re.sub(r"(?<=\d)[ '\u2019](?=\d{3}(?!\d))", "", text)


def _value(raw: str) -> Decimal | str:
    # Allow either decimal separator and conventional groups of three.
    if len(raw) > 100:
        return raw
    if "," in raw and "." in raw:
        raw = raw.replace("," if raw.rfind(".") > raw.rfind(",") else ".", "")
    elif re.fullmatch(r"[+-]?[1-9]\d{0,2}(?:,\d{3})+|[+-]?\d{1,3}(?:\.\d{3}){2,}", raw):
        raw = raw.replace(",", "").replace(".", "")
    try:
        return Decimal(raw.replace(",", "."))
    except InvalidOperation:
        # Version strings, dates and list punctuation can contain multiple dots.
        return raw


def _multiply(value: Decimal | str, factor: int) -> Decimal | str:
    if factor == 1:
        return value
    if isinstance(value, Decimal):
        try:
            with localcontext() as ctx:
                ctx.prec = 128  # 100 input characters and both integral multipliers
                ctx.traps[Inexact] = True
                return value * factor
        except DecimalException:
            pass
    return f"{value}*{factor}"


def _quantities(text: str) -> _Values:
    values: _Values = Counter()
    for match in _NUMBER.finditer(text):
        unit = match["unit"] or ""
        # Preserve case for unfamiliar symbols (mPa is not MPa).
        name = _NAMES.get(unit.lower().removesuffix("s"), _SYMBOLS.get(unit, unit))
        scale = (match["scale"] or "").lower().removesuffix("s")
        value = _value(match["number"] + match["body"])
        values[_multiply(value, _SCALES.get(scale, 1)), name] += 1
    return values


def _base_values(values: _Values) -> _Values:
    result: _Values = Counter()
    for (value, unit), count in values.items():
        dimension, factor, _ = _MEASURES.get(unit, (unit, 1, ""))
        result[_multiply(value, factor), dimension] += count
    return result


def _changed(before: _Values, after: _Values) -> bool:
    old, new = _base_values(before), _base_values(after)
    missing, added = old - new, new - old
    # Compare each dimension independently. A valid conversion or an unrelated
    # uncertain unit must never mask a definite substitution or repeated count.
    return any(old[key] != new[key] for key in old.keys() & new.keys()) or bool(
        {unit for _, unit in missing} & {unit for _, unit in added}
    )


def number_issue(source: str, target: str) -> Literal["number_changed", "number_review"] | None:
    if not any(c.isdecimal() for c in source) and not any(c.isdecimal() for c in target):
        return None
    source, target = _normalized(source), _normalized(target)
    before, after = _quantities(source), _quantities(target)
    if before == after:
        return None
    if not _changed(before, after):
        return "number_review"
    # "1.234" can mean either 1234 or a fractional quantity. Do not fail a
    # strict job if an alternative locale accounts for the entire difference.
    if _AMBIGUOUS.search(source) or _AMBIGUOUS.search(target):
        for pattern in (r"\1\2", r"\1.\2"):
            left = _quantities(_AMBIGUOUS.sub(pattern, source))
            right = _quantities(_AMBIGUOUS.sub(pattern, target))
            if not _changed(left, right):
                return "number_review"
    return "number_changed"
