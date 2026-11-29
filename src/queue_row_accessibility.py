"""GTK-independent accessible labels for playback queue rows."""


def label(title: str, position: int, total: int, current: bool) -> str:
    state = "Now playing" if current else "Queued"
    return f"{title}, {position} of {total}, {state}"
