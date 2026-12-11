"""The committed OpenAPI document must equal the generated one (#5697).

Harness-free and seconds-fast so ship and the lightweight CI lane catch drift before a develop
push, instead of the full contract suite going red afterwards.
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REGENERATE = ("PYTHONPATH=src python3 -c \"import api_spec;"
              "open('docs/api/openapi.json','w').write(api_spec.dumps())\"")


def test_committed_openapi_matches_the_generated_document(root: Path = ROOT):
    import api_spec
    committed = (Path(root) / "docs/api/openapi.json").read_text(encoding="utf-8")
    assert committed == api_spec.dumps(), (
        "docs/api/openapi.json is out of date with api_spec; regenerate it with: " + REGENERATE)
