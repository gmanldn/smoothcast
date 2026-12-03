# SmoothCast manual

Everything the manual needs lives in this folder. Nothing manual-related is kept
in `docs/` or `scripts/`, and there is no link to the manual from the repository
root: a tracked symlink makes the self-updater refuse the build (#2295).

| File | Purpose |
| --- | --- |
| `SmoothCast_Manual.md` | The only source of the words. Edit this. |
| `SmoothCast_Manual.pdf` | The designed edition, built from the Markdown. |
| `images/` | Screenshots of the real web room, served on loopback. |
| `build_manual.py` | Renders the Markdown to the PDF with headless Chromium. |
| `manual_screenshots.py` | Recaptures the screenshots. |
| `edition.json` | The MAJOR.MINOR edition the committed PDF was built for. |

```sh
python3 manual/build_manual.py            # writes manual/SmoothCast_Manual.pdf
python3 manual/manual_screenshots.py      # refreshes manual/images/*.jpg
```

Both tools need the optional Playwright package with its Chromium runtime; the
screenshot tool also needs Pillow. Neither is an application dependency. The
builder uses the Inter typeface when it is installed.

The first lines of the Markdown state which version and commit the manual
documents. A MINOR or MAJOR version bump must ship an updated manual and a
rebuilt PDF (`tests/test_manual_design.py`); PATCH bumps do not need one.
