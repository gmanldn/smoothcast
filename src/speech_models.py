"""What the optional speech engine downloads: every model by name, exact size and licence (#8530).

The page shows this before anything is fetched. The voice model's licence, CC BY 4.0, asks for the
maker, the source, the licence and whether it was changed.
"""
from __future__ import annotations

import html
from typing import NamedTuple


class Model(NamedTuple):
    name: str
    purpose: str
    size: int  # bytes of all its files at the pinned revision
    licence: str
    licence_url: str
    source: str
    credit: str


MODELS = (
    Model("Whisper tiny", "speech to text on a slower computer", 78_203_619, "MIT", "https://opensource.org/license/mit",
          "https://huggingface.co/Systran/faster-whisper-tiny", "made by OpenAI, converted by Systran"),
    Model("Whisper base", "speech to text, more accurate, used where the computer keeps up", 147_882_941, "MIT",
          "https://opensource.org/license/mit", "https://huggingface.co/Systran/faster-whisper-base",
          "made by OpenAI, converted by Systran"),
    Model("WeSpeaker ResNet34-LM", "tells speaking voices apart", 26_530_309, "CC BY 4.0",
          "https://creativecommons.org/licenses/by/4.0/",
          "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM",
          "made by the WeSpeaker project from the VoxCeleb2 recordings, used unchanged"),
)
# Measured for 64-bit Linux and Python 3.13; the packages differ a little between systems.
PROGRAM_MB = 117


def megabytes(size: int) -> str:
    return f"{size / 1e6:.1f} MB"


def total_mb() -> int:
    return round(sum(model.size for model in MODELS) / 1e6) + PROGRAM_MB


SUMMARY = f"Installing downloads about {total_mb()} MB to the SmoothCast computer. What is downloaded, and its licences, is listed below."
UPGRADE = ("A better speech model and speaker voices can be installed: up to "
           f"{round(sum(model.size for model in MODELS) / 1e6)} MB, downloaded to the SmoothCast computer. They are listed below with their licences.")


def about_html(name: str) -> str:
    """The list for the page, folded; ``name`` is the element's id."""
    def link(url: str, words: str) -> str:
        return f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{html.escape(words)}</a>'

    rows = "".join(f"<li>{link(m.source, m.name)}, {megabytes(m.size)}: {html.escape(m.purpose)}. "
                   f"{html.escape(m.credit[0].upper() + m.credit[1:])}. Licence: {link(m.licence_url, m.licence)}.</li>" for m in MODELS)
    return (f'<details id="{name}" hidden><summary>Speech models and their licences</summary><ul>{rows}'
            f"<li>The program that runs them, faster-whisper, with the packages it needs: about {PROGRAM_MB} MB. "
            "Open-source licences (MIT, BSD, Apache 2.0).</li></ul>"
            "<p>Everything runs on the SmoothCast computer. No sound and no text is sent anywhere.</p></details>")
