"""What the optional speech engine downloads: every model by name, exact size and licence (#8530).

The page shows this before anything is fetched. The voice model's licence, CC BY 4.0, asks for the
maker, the source, the licence and whether it was changed. Addresses are plain text to copy: the room
page holds no link to the outside.
"""
from __future__ import annotations

import html
import os
from pathlib import Path
from typing import NamedTuple

import model_files
from model_files import Pinned


class Model(NamedTuple):
    name: str
    purpose: str
    size: int  # bytes of all its files at the pinned revision
    licence: str
    licence_url: str  # without the scheme, as is the source
    source: str
    credit: str


MODELS = (
    Model("Whisper tiny", "speech to text on a slower computer", 78_203_619, "MIT", "opensource.org/license/mit",
          "huggingface.co/Systran/faster-whisper-tiny", "made by OpenAI, converted by Systran"),
    Model("Whisper base", "speech to text, more accurate, used where the computer keeps up", 147_882_941, "MIT",
          "opensource.org/license/mit", "huggingface.co/Systran/faster-whisper-base",
          "made by OpenAI, converted by Systran"),
    Model("WeSpeaker ResNet34-LM", "tells speaking voices apart", 26_530_309, "CC BY 4.0",
          "creativecommons.org/licenses/by/4.0/",
          "huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM",
          "made by the WeSpeaker project from the VoxCeleb2 recordings, used unchanged"),
)
STANDARD = "standard"  # the setting's other values name one of LARGER


class Larger(NamedTuple):
    """A model the host can choose instead, fetched by a press of its own."""

    title: str  # for "Read with the … speech model"
    times: str  # as long as the standard one, in words
    model: Model
    files: tuple[Pinned, ...]
    needs: int  # bytes of memory that must be free before it starts
    surest: float  # a line it is less sure of is left out
    beware: str = ""  # what to know before choosing it


_TURBO = "Zoont/faster-whisper-large-v3-turbo-int8-ct2", "846f74797293e5f605d509a6ab5395a1f2f2874e"
_SMALL = "Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120"
LARGER = {
    "small": Larger(
        "more accurate", "two to four times",
        Model("Whisper small", "speech to text, more accurate than base, slower", 486_212_372, "MIT",
              "opensource.org/license/mit", "huggingface.co/Systran/faster-whisper-small",
              "made by OpenAI, converted by Systran"),
        (Pinned(*_SMALL, "config.json", "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828", "small"),
         Pinned(*_SMALL, "tokenizer.json", "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab", "small"),
         Pinned(*_SMALL, "vocabulary.txt", "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913", "small"),
         Pinned(*_SMALL, "model.bin", "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671", "small")),
        1_700_000_000, 0.5),
    # The one karaoke listens to songs with. It hears words in music more readily than the others: hence the limit.
    # In noise alone it is as sure as in speech; a stricter voice detection lost real French and Spanish sentences.
    "turbo": Larger(
        "most accurate", "five times",
        Model("Whisper large-v3-turbo", "speech to text, the most accurate, slowest", 817_887_676, "MIT",
              "opensource.org/license/mit", "huggingface.co/Zoont/faster-whisper-large-v3-turbo-int8-ct2",
              "made by OpenAI, converted by Zoont"),
        (Pinned(*_TURBO, "config.json", "27ec8ecb8ba05f3ac81522a7a035bd5ab19a5b567640bf68ccec90ded4fc1726", "turbo"),
         Pinned(*_TURBO, "preprocessor_config.json", "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711", "turbo"),
         Pinned(*_TURBO, "tokenizer.json", "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd", "turbo"),
         Pinned(*_TURBO, "vocabulary.json", "697ee5a65726e46b4d294d1a243d98e1878f5d81caba17891b1c5ebab7a912a9", "turbo"),
         Pinned(*_TURBO, "model.bin", "7482f978f9493b93b3d0bf68a148a1a62ca02547e8ee981358ff8ef2de8a9418", "turbo")),
        2_700_000_000, 0.55, "It can write a line where nobody speaks."),
}


def fetch_larger(folder: Path, name: str) -> None:
    """In the child process. What karaoke already has of the same files is not downloaded, nor stored, twice."""
    for file in LARGER[name].files:
        place, there = folder / file.folder / file.name, folder.parent / "karaoke-models" / "speech" / file.name
        if name == "turbo" and there.is_file() and not place.exists():
            place.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(there, place)
            except OSError:
                break  # this disk has no such links
    model_files.fetch(folder, LARGER[name].files)


# Measured for 64-bit Linux and Python 3.13; the packages differ a little between systems.
PROGRAM_MB = 117
PROGRAM_DISK_MB = 369  # the same packages, unpacked


def megabytes(size: int) -> str:
    return f"{size / 1e6:.1f} MB"


def models_bytes() -> int:
    return sum(model.size for model in MODELS)


def total_mb() -> int:
    return round(models_bytes() / 1e6) + PROGRAM_MB


SUMMARY = f"Installing downloads about {total_mb()} MB to the SmoothCast computer. What is downloaded, and its licences, is listed below."
UPGRADE = ("A better speech model and speaker voices can be installed: up to "
           f"{round(models_bytes() / 1e6)} MB, downloaded to the SmoothCast computer. They are listed below with their licences.")


# Where a running install is, after "Installing the speech engine."
INSTALL_TEXT = ("""const installText=i=>!i?"":i.step==="program"?" First the program, about %d MB."
  :i.step==="models"?" Speech models: "+i.done+" of "+i.total+" MB.":" Checking that it works.";""" % PROGRAM_MB)


def about_html(name: str) -> str:
    """The list for the page, folded; ``name`` is the element's id."""
    rows = "".join(f"<li>{html.escape(m.name)}, {megabytes(m.size)}: {html.escape(m.purpose)}. "
                   f"{html.escape(m.credit[0].upper() + m.credit[1:])}. Source: {html.escape(m.source)}. "
                   f"Licence: {html.escape(m.licence)}, {html.escape(m.licence_url)}</li>" for m in MODELS)
    return (f'<details id="{name}" hidden><summary>Speech models and their licences</summary><ul>{rows}'
            f"<li>The program that runs them, faster-whisper, with the packages it needs: about {PROGRAM_MB} MB. "
            "Open-source licences (MIT, BSD, Apache 2.0).</li></ul>"
            "<p>Everything runs on the SmoothCast computer. No sound and no text is sent anywhere.</p></details>")
