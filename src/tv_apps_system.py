"""TV app routes: who this server is, signing in, and the small questions apps ask at start.

What this room does not have (live TV, plug-ins, watching in sync) answers as empty, not as missing,
because apps treat a missing answer as a broken server.
"""
from __future__ import annotations

import datetime
import ipaddress
import secrets
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import language_prefs
from tv_apps_http import HttpError, Request, Response, Router, empty, reply
from tv_apps_library import clean_id, item_id
from tv_apps_store import User

VERSION = "12.4.0"                              # apps refuse a server whose version they do not know
PRODUCT = "Jellyfin Server"                     # and check this name before they connect
NEVER = "0001-01-01T00:00:00.0000000Z"
MAX_TEST = 16 * 1024 * 1024
MAX_LAYOUTS = 40                                # remembered screen layouts per person
_NOISE = secrets.token_bytes(64 * 1024)         # incompressible, so the speed test is honest


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def _when(seconds: float) -> str:
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


# -- the server ----------------------------------------------------------------
def public_info(service: Any, request: Request) -> Response:
    return reply(_info(service, request))


def _info(service: Any, request: Request) -> dict:
    return {"LocalAddress": f"http://{request.host}", "ServerName": service.room_name(), "Version": VERSION,
            "ProductName": PRODUCT, "OperatingSystem": "", "Id": service.server_id, "StartupWizardCompleted": True}


def info(service: Any, request: Request) -> Response:
    return reply({**_info(service, request), "OperatingSystemDisplayName": "", "HasPendingRestart": False,
                  "IsShuttingDown": False, "SupportsLibraryMonitor": True, "WebSocketPortNumber": service.port,
                  "CompletedInstallations": [], "CanSelfRestart": False, "CanLaunchWebBrowser": False,
                  "CastReceiverApplications": [], "HasUpdateAvailable": False, "EncoderLocation": "System",
                  "SystemArchitecture": "X64"})


def branding(service: Any, _request: Request) -> Response:
    told = {"LoginDisclaimer": "Type your name. The password is the House PIN."} if service.auth.pin_required() else {}
    return reply({**told, "SplashscreenEnabled": False})


def endpoint(_service: Any, request: Request) -> Response:
    return reply({"IsLocal": ipaddress.ip_address(request.client.split("%")[0]).is_loopback, "IsInNetwork": True})


def bitrate_test(_service: Any, request: Request) -> Response:
    size = request.q_int("size", 102400) or 0
    if not 0 < size <= 100_000_000:
        raise HttpError(400, "The size must be from 1 to 100000000")
    size = min(size, MAX_TEST)
    return Response(body=(_NOISE * (size // len(_NOISE) + 1))[:size], content_type="application/octet-stream")


def utc_time(_service: Any, _request: Request) -> Response:
    now = _now()
    return reply({"RequestReceptionTime": now, "ResponseTransmissionTime": now})


# -- people --------------------------------------------------------------------
def configuration(service: Any, user_id: str) -> dict:
    """What this person chose in an app: languages, subtitles, auto-play. Real defaults under it."""
    return {"PlayDefaultAudioTrack": True, "SubtitleLanguagePreference": "", "DisplayMissingEpisodes": False,
            "GroupedFolders": [], "SubtitleMode": "Default", "DisplayCollectionsView": False,
            "EnableLocalPassword": False, "OrderedViews": [], "LatestItemsExcludes": [], "MyMediaExcludes": [],
            "HidePlayedInLatest": True, "RememberAudioSelections": True, "RememberSubtitleSelections": True,
            "EnableNextEpisodeAutoPlay": True, "CastReceiverId": "", **service.store.pref(user_id, "configuration")}


_CONFIGURATION = {"AudioLanguagePreference": str, "PlayDefaultAudioTrack": bool, "SubtitleLanguagePreference": str,
                  "DisplayMissingEpisodes": bool, "GroupedFolders": list, "SubtitleMode": str,
                  "DisplayCollectionsView": bool, "OrderedViews": list, "LatestItemsExcludes": list,
                  "MyMediaExcludes": list, "HidePlayedInLatest": bool, "RememberAudioSelections": bool,
                  "RememberSubtitleSelections": bool, "EnableNextEpisodeAutoPlay": bool, "CastReceiverId": str}

# Nobody on a TV app is an administrator, so apps hide deleting, editing, live TV and group watching.
_POLICY = {
    "IsAdministrator": False, "IsHidden": True, "EnableCollectionManagement": False, "EnableSubtitleManagement": False,
    "EnableLyricManagement": False, "IsDisabled": False, "BlockedTags": [], "AllowedTags": [],
    "EnableUserPreferenceAccess": True, "AccessSchedules": [], "BlockUnratedItems": [],
    "EnableRemoteControlOfOtherUsers": False, "EnableSharedDeviceControl": True, "EnableRemoteAccess": True,
    "EnableLiveTvManagement": False, "EnableLiveTvAccess": False, "EnableMediaPlayback": True,
    "EnableAudioPlaybackTranscoding": True, "EnableVideoPlaybackTranscoding": True, "EnablePlaybackRemuxing": True,
    "ForceRemoteSourceTranscoding": False, "EnableContentDeletion": False, "EnableContentDeletionFromFolders": [],
    "EnableContentDownloading": True, "EnableSyncTranscoding": True, "EnableMediaConversion": False,
    "EnabledDevices": [], "EnableAllDevices": True, "EnabledChannels": [], "EnableAllChannels": False,
    "EnabledFolders": [], "EnableAllFolders": True, "InvalidLoginAttemptCount": 0, "LoginAttemptsBeforeLockout": -1,
    "MaxActiveSessions": 0, "EnablePublicSharing": False, "BlockedMediaFolders": [], "BlockedChannels": [],
    "RemoteClientBitrateLimit": 0,
    "AuthenticationProviderId": "Jellyfin.Server.Implementations.Users.DefaultAuthenticationProvider",
    "PasswordResetProviderId": "Jellyfin.Server.Implementations.Users.DefaultPasswordResetProvider",
    "SyncPlayAccess": "None"}


def user_dto(service: Any, user: User) -> dict:
    locked = service.auth.pin_required()
    return {"Name": user.name, "ServerId": service.server_id, "Id": user.id, "HasPassword": locked,
            "HasConfiguredPassword": locked, "HasConfiguredEasyPassword": False, "EnableAutoLogin": False,
            "LastLoginDate": _when(user.seen), "LastActivityDate": _when(user.seen),
            "Configuration": configuration(service, user.id), "Policy": _POLICY}


def public_users(service: Any, _request: Request) -> Response:
    """Names only when the house is open: with a PIN, who lives here is not for anyone on the network."""
    return reply([] if service.auth.pin_required() else [user_dto(service, u) for u in service.store.users()])


def me(service: Any, request: Request) -> Response:
    return reply(user_dto(service, request.session.user))


def user(service: Any, request: Request) -> Response:
    _own(request)
    return me(service, request)


def users(service: Any, request: Request) -> Response:
    return reply([user_dto(service, request.session.user)])


def _own(request: Request) -> None:
    asked = request.args.get("user") or request.q("userId")
    if asked and clean_id(asked) != request.session.user.id:
        raise HttpError(403, "That is somebody else")


def authenticate(service: Any, request: Request) -> Response:
    body = {name.lower(): value for name, value in request.json().items()}     # MPV Shim sends "username"
    token, session = service.auth.sign_in(request, body.get("username"), body.get("pw") or body.get("password"))
    return reply(signed_in(service, token, session))


def signed_in(service: Any, token: str, session: Any) -> dict:
    """The answer to any sign-in, by name and PIN or by Quick Connect."""
    return {"User": user_dto(service, session.user), "AccessToken": token, "ServerId": service.server_id,
            "SessionInfo": service.sessions.info(service.sessions.note(session))}


def set_configuration(service: Any, request: Request) -> Response:
    _own(request)
    body = request.json()
    kept = {name: body[name] for name, kind in _CONFIGURATION.items() if type(body.get(name)) is kind}
    _keep(service, request, "configuration", {**service.store.pref(request.session.user.id, "configuration"), **kept})
    return empty()


def _keep(service: Any, request: Request, key: str, value: dict) -> None:
    try:
        service.store.set_pref(request.session.user.id, key, value)
    except ValueError:
        raise HttpError(413, "Those settings are too large to keep") from None


def not_allowed(_service: Any, _request: Request) -> Response:
    raise HttpError(403, "Change this in SmoothCast on the computer that hosts the room")


# -- how an app lays out its screens ---------------------------------------------
def display_preferences(service: Any, request: Request) -> Response:
    _own(request)
    name, client = request.args["id"], request.q("client")
    kept = service.store.pref(request.session.user.id, "display").get(f"{name}|{client}", {})
    ident = item_id("display", name)
    return reply({
        "Id": "-".join((ident[:8], ident[8:12], ident[12:16], ident[16:20], ident[20:])), "SortBy": "SortName",
        "RememberIndexing": False, "PrimaryImageHeight": 250, "PrimaryImageWidth": 250,
        "ScrollDirection": "Horizontal", "ShowBackdrop": True, "RememberSorting": False, "SortOrder": "Ascending",
        "ShowSidebar": False, **kept, "Client": client, "CustomPrefs": {
            "chromecastVersion": "stable", "skipForwardLength": "30000", "skipBackLength": "10000",
            "enableNextVideoInfoOverlay": "False", "tvhome": None, "dashboardTheme": None,
            **kept.get("CustomPrefs", {})}})


def set_display_preferences(service: Any, request: Request) -> Response:
    _own(request)
    body, key = request.json(), f"{request.args['id']}|{request.q('client')}"
    custom = body.get("CustomPrefs")
    kept: dict[str, Any] = {name: value for name, value in body.items()
            if name in ("ViewType", "SortBy", "IndexBy", "RememberIndexing", "PrimaryImageHeight", "PrimaryImageWidth",
                        "ScrollDirection", "ShowBackdrop", "RememberSorting", "SortOrder", "ShowSidebar")
            and isinstance(value, (str, int, bool))}
    kept["CustomPrefs"] = {str(k): v for k, v in custom.items() if v is None or isinstance(v, str)} \
        if isinstance(custom, dict) else {}
    layouts = service.store.pref(request.session.user.id, "display")
    layouts.pop(key, None)
    layouts[key] = kept                          # newest last, so the oldest is the first to go
    while len(layouts) > MAX_LAYOUTS:
        layouts.pop(next(iter(layouts)))
    _keep(service, request, "display", layouts)
    return empty()


# -- languages -------------------------------------------------------------------
@lru_cache(maxsize=1)
def languages() -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """Three-letter code -> (English name, two-letter code, every three-letter code)."""
    found = {}
    for code, row in language_prefs._LANGUAGES.items():
        words = row.split()
        name = next((w for w in words if len(w) > 3 and w.isascii()), code)
        codes = tuple(dict.fromkeys([code, *(w for w in words if len(w) == 3 and w.isascii())]))
        found[code] = (name.title(), next((w for w in words if len(w) == 2), ""), codes)
    return found


def language_name(code: str) -> str:
    return next((name for name, two, codes in languages().values() if code in codes or code == two), code)


def cultures(_service: Any, _request: Request) -> Response:
    return reply([{"Name": name, "DisplayName": name, "TwoLetterISOLanguageName": two,
                   "ThreeLetterISOLanguageName": code, "ThreeLetterISOLanguageNames": list(codes)}
                  for code, (name, two, codes) in sorted(languages().items(), key=lambda pair: pair[1])])


def fixed(value: Any) -> Callable[[Any, Request], Response]:
    return lambda _service, _request: reply(value)


def register(router: Router) -> None:
    def get(path: str, handler: Any, *, auth: bool = True) -> None:
        router.add("GET", path, handler, auth=auth)

    get("/System/Info/Public", public_info, auth=False)
    get("/System/Info", info)
    for method in ("GET", "POST"):
        router.add(method, "/System/Ping", fixed(PRODUCT), auth=False)
    get("/System/Endpoint", endpoint)
    get("/GetUtcTime", utc_time, auth=False)
    get("/Branding/Configuration", branding, auth=False)
    for path in ("/Branding/Css", "/Branding/Css.css"):
        get(path, lambda _s, _r: Response(content_type="text/css"), auth=False)
    get("/Playback/BitrateTest", bitrate_test)

    get("/Users/Public", public_users, auth=False)
    get("/Users", users)
    get("/Users/Me", me)
    get("/Users/{user}", user)
    router.add("POST", "/Users/AuthenticateByName", authenticate, auth=False)
    for path in ("/Users/Configuration", "/Users/{user}/Configuration"):
        router.add("POST", path, set_configuration)
    for path in ("/Users/Password", "/Users/{user}/Password", "/Users/New", "/Users/{user}/Policy", "/Users/{user}"):
        router.add("POST", path, not_allowed)
    get("/DisplayPreferences/{id}", display_preferences)
    router.add("POST", "/DisplayPreferences/{id}", set_display_preferences)

    # Kodi asks before every film, and plays nothing without an answer. What conversion here does and does not do.
    get("/System/Configuration/encoding", fixed({
        "EnableSubtitleExtraction": True, "HardwareAccelerationType": "none", "EnableHardwareEncoding": False,
        "EnableTonemapping": False, "AllowHevcEncoding": False, "AllowAv1Encoding": False}))
    get("/Localization/Cultures", cultures)
    get("/Localization/Options", fixed([{"Name": "English", "Value": "en-US"}]))
    get("/Localization/Countries", fixed([]))
    get("/Localization/ParentalRatings", fixed([]))

    none = {"Items": [], "TotalRecordCount": 0, "StartIndex": 0}
    get("/LiveTv/GuideInfo", fixed({"StartDate": NEVER, "EndDate": NEVER}))
    get("/LiveTv/Info", fixed({"Services": [], "IsEnabled": False, "EnabledUsers": []}))
    for name in ("Channels", "Programs", "Programs/Recommended", "Recordings", "Recordings/Folders",
                 "Recordings/Series", "Timers", "SeriesTimers"):
        get(f"/LiveTv/{name}", fixed(none))
    router.add("POST", "/LiveTv/Programs", fixed(none))
    get("/Channels", fixed(none))
    get("/Channels/Items/Latest", fixed(none))
    for path in ("/SyncPlay/List", "/Channels/Features", "/Plugins", "/Packages", "/Repositories",
                 "/ScheduledTasks", "/Auth/Providers", "/Auth/PasswordResetProviders", "/Library/VirtualFolders",
                 "/web/ConfigurationPages", "/FallbackFont/Fonts", "/Devices"):
        get(path, fixed([]))
    # Apps post their logs here; accepting and dropping them keeps their error screens quiet.
    router.add("POST", "/ClientLog/Document", fixed({"FileName": ""}))
