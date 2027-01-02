"""Temporary measurement, never to be merged."""
import base64, io, json, os
from pathlib import Path
from PIL import Image
from test_subtitle_pictures import *  # noqa: F403
from test_subtitle_pictures import window, flat, ffmpeg, films, drawn  # noqa: F401

BG = (0x28, 0x3C, 0x8C)


def far(a, b):
    return sum(abs(x - y) > 24 for x, y in zip(a[::7], b[::7]))


def signed(a, b):
    rows = [x - y for x, y in zip(a[::7], b[::7]) if abs(x - y) > 24]
    return [len(rows), sum(rows) // max(1, len(rows))]


def over(rgba):
    out = bytearray()
    for r, g, b, a in zip(*[iter(rgba)] * 4):
        for v, k in zip((r, g, b), BG):
            out.append((v * a + k * (255 - a) + 127) // 255)
    return bytes(out)


def test_diag(films, drawn, tmp_path):  # noqa: F811
    answer = window(films, drawn, "styled", 2)
    png = base64.b64decode(answer["pictures"][0][2])
    (tmp_path / "x.ass").write_bytes((drawn.parent / "Film.en.ass").read_bytes())
    facts = {}
    picture = Image.open(io.BytesIO(png))
    facts["png"] = [picture.size, picture.mode, str(picture.info)[:200]]

    def raw(color, extra="", fmt="rgb24", size="1920x1080"):
        return ffmpeg("-f", "lavfi", "-i", f"color={color}:s={size}:d=1,format=gbrp,setpts=PTS+2/TB{extra}", "-frames:v", "1",
                      "-f", "rawvideo", "-pix_fmt", fmt, "-", cwd=tmp_path)
    ass = ",ass=x.ass:original_size=160x90"
    burned = raw("0x283C8C", ass)
    facts["plain background"] = list(raw("0x283C8C")[:3])
    black, white = raw("black", ass), raw("white", ass)
    facts["black corner"], facts["white corner"] = list(black[:3]), list(white[:3])
    sums = bytes(min(255, b + (w - b) * k // 255) if w >= b else 0 for b, w, k in zip(black, white, BG * (len(black) // 3)))
    facts["black and white rebuild what is burned in"] = signed(sums, burned)
    facts["white below black"] = sum(w < b for b, w in zip(black[::7], white[::7]))
    mine = flat(answer["pictures"][0][2], tmp_path, "1920x1080")
    facts["our picture, laid over by FFmpeg"] = signed(mine, burned)
    same = picture.convert("RGBA")
    if same.size != (1920, 1080):
        same = same.resize((1920, 1080), Image.BICUBIC)
    facts["our picture, laid over by arithmetic"] = signed(over(same.tobytes()), burned)
    facts["the two ways of laying over"] = signed(mine, over(same.tobytes()))
    decoded = ffmpeg("-i", str(tmp_path / "one.png"), "-f", "rawvideo", "-pix_fmt", "rgba", "-", cwd=tmp_path)
    facts["FFmpeg and Pillow read the same picture"] = decoded == picture.convert("RGBA").tobytes()
    want = bytearray()
    for n in range(0, len(black), 3):
        cover = 255 - (white[n + 1] - black[n + 1])
        want += bytes([min(255, v * 255 // cover) if cover else 0 for v in black[n:n + 3]] + [max(0, min(255, cover))])
    facts["what the picture should be, laid over by arithmetic"] = signed(over(bytes(want)), burned)
    facts["our cover against what it should be"] = signed(same.tobytes()[3::4], bytes(want)[3::4])
    points = [n for n in range(0, len(burned), 3) if abs(mine[n] - burned[n]) > 24][::400][:12]
    facts["points"] = [{"burned": list(burned[n:n + 3]), "mine": list(mine[n:n + 3]), "black": list(black[n:n + 3]), "white": list(white[n:n + 3]),
                        "ours": list(same.tobytes()[n // 3 * 4:n // 3 * 4 + 4])} for n in points]
    folder = Path(os.environ["DIAG"])
    folder.mkdir(exist_ok=True)
    (folder / "ours.png").write_bytes(png)
    for name, data in (("mine", mine), ("burned", burned)):
        Image.frombytes("RGB", (1920, 1080), data).save(folder / f"{name}.png")
    (folder / "Film.en.ass").write_bytes((tmp_path / "x.ass").read_bytes())
    print("DIAG " + json.dumps(facts))
