"""What people may write into a transcript: speaker names, corrected lines and the language spoken (#8530)."""
from __future__ import annotations

import unicodedata

from portal_errors import PortalRequestError

NAME_CHARS, SPEAKERS = 40, 100
LINE_CHARS = 500
BAD_NAME = f"A speaker name is plain text of up to {NAME_CHARS} characters."
BAD_LINE = f"A line is plain text of up to {LINE_CHARS} characters."
GONE = "This line is no longer here. Look at the transcript again."
BAD_LANGUAGE = "Choose a language from the list."
_JOINERS = "\u200c\u200d\u200e\u200f"  # part of how Persian, Hindi, Arabic and Hebrew are written

# Every language the speech models know; the page shows their names.
LANGUAGES = tuple(
    "af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw he hi hr ht hu hy id is it "
    "ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt my ne nl nn no oc pa pl ps pt ro ru sa sd si sk sl sn "
    "so sq sr su sv sw ta te tg th tk tl tr tt uk ur uz vi yi yo zh".split())


WRITTEN = ("zh-Hans", "zh-Hant")  # Chinese, and how to write it (chinese_script)


def _plain(text: str, allowed: str = "") -> bool:
    return not any(unicodedata.category(char).startswith("C") and char not in allowed for char in text)


def speaker_name(speaker: object, name: object) -> str:
    """The name to keep for ``speaker``. No control or format characters and no markup:
    it goes into the page and into downloaded subtitle files."""
    if type(speaker) is not int or not 0 <= speaker < SPEAKERS or not isinstance(name, str):
        raise PortalRequestError(400, BAD_NAME)
    name = " ".join(name.split())
    if len(name) > NAME_CHARS or any(char in "<>{}\\" for char in name) or not _plain(name):
        raise PortalRequestError(400, BAD_NAME)
    return name


def corrected(payload: dict) -> tuple[int, int, str]:
    """(transcript, line, words) of a correction; no words remove the line."""
    token, line, words = (payload.get(name) for name in ("token", "line", "text"))
    if type(token) is not int or type(line) is not int or not isinstance(words, str):
        raise PortalRequestError(400, BAD_LINE)
    words = " ".join(words.split())
    if len(words) > LINE_CHARS or not _plain(words, _JOINERS):
        raise PortalRequestError(400, BAD_LINE)
    return token, line, words


def language(payload: dict) -> str | None:
    """The language somebody says is spoken, "" to recognise it, None when nobody chose."""
    chosen = payload.get("language")
    if chosen is None or chosen == "" or chosen in LANGUAGES or chosen in WRITTEN:
        return chosen
    raise PortalRequestError(400, BAD_LANGUAGE)
