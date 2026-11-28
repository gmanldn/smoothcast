"""Doctor check: the chosen buffering/upload storage folder is usable (#767, #211)."""
from __future__ import annotations

from pathlib import Path

import doctor
import storage_folder


def storage(config_file: Path | None = None, app_root: Path | None = None) -> doctor.Result:
    app_root = app_root or Path(__file__).resolve().parent.parent
    import json
    import paths
    cfg = config_file or paths.config_dir() / "config.json"
    try:
        raw = json.loads(Path(cfg).read_text(encoding="utf-8")).get(storage_folder.CONFIG_KEY)
    except (OSError, ValueError, AttributeError):
        raw = None
    if not isinstance(raw, str) or not raw.strip():
        return doctor.Result("storage", doctor.PASS, "Using the default storage folder")
    choice = storage_folder.choose(raw, app_root=app_root)
    if not choice.ok:
        return doctor.Result("storage", doctor.FAIL, f"Chosen storage folder unusable: {choice.reason}",
                             "Pick another folder in Preferences or reset it to the default.")
    if choice.warning:
        return doctor.Result("storage", doctor.WARN, choice.warning, "Free up space or choose a larger drive.")
    return doctor.Result("storage", doctor.PASS, f"Storage folder ok: {choice.folder}")
