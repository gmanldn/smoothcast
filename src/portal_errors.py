"""Exceptions shared by the room server and desktop controllers."""

class PortalError(RuntimeError):
    """Portal configuration, startup, or dispatch failure."""


class PortalRequestError(Exception):
    """A safe request rejection with an HTTP status and user-facing message."""

    def __init__(self, status: int, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


# A queue edit refused because it could not be made durable (#9374).
QUEUE_NOT_SAVED = {
    "journal_unavailable": "Up Next could not be saved, so nothing changed. Check the free space "
                           "on the SmoothCast computer.",
    "journal_uncertain": "SmoothCast could not confirm that Up Next was saved. Restart it, then "
                         "check the queue.",
}


class MediaError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
