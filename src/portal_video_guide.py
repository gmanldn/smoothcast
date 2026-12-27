"""Use-case guidance for every control on the Video tab (#9493).

One place for the words: what a control is for, when to reach for it and when to leave it
alone. Plain language only; the vocabulary test forbids implementation terms in visible text.
"""
from __future__ import annotations

# Cast settings, by settings key: (use it when, leave it when).
CAST_USE = {
    "picture_brightness": ("a film is too dark to follow in a bright room, or a washed-out transfer needs taming.",
                           "the picture looks right; the TV's own picture mode is the better place for a permanent change."),
    "picture_contrast": ("an old or flat transfer looks grey and lifeless.",
                         "bright skies or dark coats are already losing detail; more contrast clips them further."),
    "picture_saturation": ("colours look faded (older DVDs, home video) or skin looks sunburnt and needs calming.",
                           "you want black and white for one viewing; use the Mono look instead and reset afterwards."),
    "picture_hue": ("everyone looks slightly green or magenta, typical of tapes and wrongly converted discs.",
                    "colours look natural; hue moves every colour at once and is easy to overdo."),
    "auto_crop": ("a wide film has black bars baked into the picture, so it sits small inside the TV's own bars.",
                  "you want the quickest possible start, or the film has scenes that are meant to change shape."),
    "auto_deinterlace": ("fast movement shows comb-like horizontal lines: TV recordings, DVDs, older camcorder footage.",
                         "never needed for modern films and downloads; it leaves those untouched anyway."),
    "picture_enhancement": ("a soft DVD needs Sharpen, a grainy or noisy recording needs Denoise, banded skies and "
                            "gradients need Deband, or an old low-quality file needs all three (Restore).",
                            "the source is a good modern file; filters cost processing and can only remove detail."),
    "quality_auto": ("you would rather not think about it; SmoothCast measures this computer once and picks a safe level.",
                     "you know better than the measurement, for example a laptop that must stay cool and quiet."),
    "quality": ("High for a fast computer and a big TV; Data saver for weak Wi-Fi, a slow computer or a far-away room.",
                "automatic quality is on; this choice only applies once you turn that off."),
    "rotation": ("a phone video plays sideways or upside down on the TV.",
                 "the film is the right way up; turning always needs a conversion."),
    "aspect_override": ("people look too thin or too wide because the file states the wrong shape, "
                        "or you prefer a full screen over black bars.",
                        "the picture already looks natural; stretch options distort it."),
    "direct": ("you want the fastest start and the untouched original picture and sound.",
               "a TV or speaker refuses a file or plays it without sound; turn it off to convert first."),
    "keep_streaming": ("you want a Chromecast to finish the film after you close SmoothCast on this computer.",
                       "you expect closing SmoothCast to stop the film."),
    "lower_ffmpeg_priority": ("you use this computer for other things while a film converts.",
                              "this computer only runs SmoothCast and conversions stutter; turn it off to give them "
                              "full speed."),
    "cache_cap_mb": ("the disk is small and long films must not fill it.",
                     "there is plenty of space; a low limit can stop a long film from converting."),
    "hls_port": ("a firewall or router rule needs the video stream on one known port.",
                 "everything works; an automatic free port is chosen if this one is busy."),
}


def use_text(key: str) -> str:
    """The use-case sentence pair for a Cast setting, or empty when none is written."""
    pair = CAST_USE.get(key)
    return f"Use it when {pair[0]} Leave it when {pair[1]}" if pair else ""


def tip(what: str, use: str, leave: str = "") -> str:
    """A tooltip for a tool on this screen: what it does, then when to use it."""
    return f"{what} Use it when {use}" + (f" Leave it when {leave}" if leave else "")


# Tools that only change the picture on this device, by element id.
LOCAL_TIPS = {
    "videoLocalBrightness": tip("Brightens or darkens the picture on this device only.",
                                "you watch on a phone in daylight and the film is dark."),
    "videoLocalContrast": tip("Changes the gap between light and dark on this device only.",
                              "a flat, grey picture needs more punch."),
    "videoLocalSaturation": tip("Changes how strong colours are on this device only; zero is black and white.",
                                "colours look faded on this screen."),
    "videoLocalHue": tip("Shifts every colour round the colour wheel on this device only.",
                         "skin looks green or magenta on this screen."),
    "videoLocalFit": tip("Chooses how the picture fills its frame: all of it, cropped to fill, or stretched.",
                         "black bars waste a small screen (Crop to fill)."),
    "videoLocalAspect": tip("Changes the shape of the frame on this device.",
                            "you watch a 4:3 programme or a very wide film and want the frame to match."),
    "videoLocalReset": tip("Puts colour, fit and frame shape on this device back to the original.",
                           "you have experimented and want the untouched picture back. The TV is not changed."),
    "videoLocalBack": tip("Goes back 10 seconds on this device only.", "you missed a line."),
    "videoLocalForward": tip("Goes forward 10 seconds on this device only.", "you want to skip a slow moment."),
    "videoLocalFramePrev": tip("Pauses and steps back about one frame (33 thousandths of a second).",
                               "you are looking for the exact moment of a cut, a goal or a blink."),
    "videoLocalFrameNext": tip("Pauses and steps forward about one frame (33 thousandths of a second).",
                               "you are studying movement or looking for a sharp frame to save."),
    "videoLocalRate": tip("Changes the playing speed on this device only.",
                          "you want to study a dance step or a magic trick slowly, or get through a lecture faster."),
}

LOOK_TIPS = {
    "neutral": tip("Original: every colour value back to the source.", "you want to compare against the untouched picture."),
    "cinema": tip("Cinema: a little less colour and a little more contrast.", "you watch a film in a dim room."),
    "vivid": tip("Vivid: more colour and contrast.", "cartoons, sport or faded footage look dull."),
    "night": tip("Night: darker and softer.", "a bright screen is tiring late at night."),
    "mono": tip("Mono: black and white.", "you want a classic look or want to judge light and shadow without colour."),
}

GROUPS = (
    ("videoGroupScreen", "This screen", "Changes only what you see on this device. The TV and everyone else are untouched."),
    ("videoGroupInspect", "Inspect and capture", "Measure, step, loop and save what is playing on this device."),
    ("videoGroupCast", "Cast picture", "Colour, clean-up and automatic fixes for what is sent to the TV."),
    ("videoGroupShape", "Shape and orientation", "Fix sideways video and wrong picture shapes on the TV."),
    ("videoGroupQuality", "Quality and delivery", "Balance sharpness against this computer's speed and your Wi-Fi."),
    ("videoGroupEngine", "Engine and resources", "How hard this computer works, and what it may use, while converting."),
)
