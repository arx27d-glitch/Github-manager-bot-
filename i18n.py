
"""Translations: English, Hindi, Russian, Arabic. Missing keys fall back to English."""
import re

from emoji import EMOJI, e
from lang_ar import STRINGS as AR
from lang_en import STRINGS as EN
from lang_hi import STRINGS as HI
from lang_ru import STRINGS as RU

TR = {"en": EN, "hi": HI, "ru": RU, "ar": AR}
LANGS = tuple(TR)

_TOKEN = re.compile(r":([a-z]+):")


def _emo(s: str) -> str:
    return _TOKEN.sub(
        lambda m: e(m.group(1)) if m.group(1) in EMOJI else m.group(0),
        s,
    )


def tr(locale: str, key: str, **kw) -> str:
    s = TR.get(locale, EN).get(key) or EN.get(key)

    if s is None:
        return key.split(".")[-1]

    s = _emo(s)

    try:
        return s.format(**kw) if kw else s
    except (KeyError, ValueError, IndexError):
        return s
