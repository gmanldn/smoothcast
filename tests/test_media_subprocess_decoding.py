"""Media-tool output is decoded as UTF-8 with replacement (#265).

Text-mode subprocess output defaults to the Windows ANSI code page, so ffmpeg
stderr naming a non-ASCII file could raise UnicodeDecodeError mid-cast.
"""
import ast
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
FILES = ("loudness.py", "font_attachments.py", "hdr_tonemap.py", "screenshot.py", "preflight.py",
         "error_tail.py", "update_action.py", "update_control.py")


def test_media_tool_text_captures_name_encoding_and_errors():
    bad = []
    for name in FILES:
        for node in ast.walk(ast.parse((SRC / name).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("run", "Popen", "check_output"):
                kw = {k.arg: k.value for k in node.keywords}
                text = kw.get("text")
                if isinstance(text, ast.Constant) and text.value is True \
                        and not ("encoding" in kw and "errors" in kw):
                    bad.append(f"{name}:{node.lineno}")
    assert not bad, f"add encoding='utf-8', errors='replace': {bad}"
