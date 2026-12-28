# Automatic media knowledge

SmoothCast is designed to accumulate useful evidence whenever it processes media,
without requiring an account, API key, private runner repository or separate
metadata service. All of the source modules ship in the public package.

## Automatic local behaviour

Start SmoothCast using the normal public checkout's `python3 sc.py` entry point
or supported installer. The background library indexer is enabled by default for
the folders you choose. Existing indexed files are backfilled on a later scan;
unchanged files do not need a new content hash for that migration.

* Library: the existing probe retains container size, bitrate, format, track
  codecs, dimensions, frame rate, colour, audio layout and selected tags, even
  if duration is missing. Private technical fields are not replicated in search.
* Queue: existing probe and preview work retains technical facts alongside the
  content-keyed timeline summary.
* External receiver: explicitly reported duration, media type, size/bitrate and
  dimensions (when available) are retained for recognised identities. Ordinary
  playhead ticks do not create database writes. Conflicting observations remain
  distinct. No additional stream connection or download is opened.
* Uploads: the existing verified catalogue remains the authority for full
  SHA-256, byte length, lifecycle and durability.

A sampled content key is not a verified SHA-256. A catalogue identity does not
prove two byte streams or editions are identical. Unknown facts remain unknown.
Do not derive a seek entitlement or completion claim from external metadata.

## Storage and lookup

The private external metadata database lives under the normal per-user data
directory (`media-knowledge/metadata.sqlite3`, see `src/paths.py`).
Local library SQLite and content-keyed probe cache use the existing application
paths. Updates of versioned application files do not reset these stores.
Positive catalogue results have bounded retention, with a bounded in-process
hot cache; repeated receiver samples are coalesced. No raw source URLs, session
IDs or credentials are added to the external database.

Receiver or measured file evidence takes precedence over catalogue estimates.
External lookups are enabled by default, subject to owner settings and qualified
provider availability. Exact YouTube IDs, TVmaze episode identities, Apple film
metadata and Wikidata film results are supported. Remote results remain estimates
and ambiguous matches are refused. Public catalogue queries disclose only the
recognised title or public media identifier to the relevant provider.

Title catalogue requests have a separate standard-library HTTPS transport for
the fixed Apple, TVmaze and Wikidata API routes on Linux, macOS and Windows.
It checks all DNS answers against the public-address policy, pins the selected
address, verifies TLS against the original hostname, rejects redirects, and
limits response size and socket time. It neither executes a subprocess nor
uses arbitrary media URLs or proxy environment variables. The existing
qualified launcher is preferred when available; an explicitly configured
launcher must qualify. System DNS and HTTP header parsing remain subject to
OS/socket behaviour, not a strict end-to-end cancellation guarantee.

Exact YouTube lookup and guest search/acquisition still require qualified
isolation. The bundled general-purpose sandbox is Linux-only. The native
title transport does not change those permissions or readiness gates.

## Qualification

Run the public-repository tests with no real receiver:

    python3 -m pytest -q tests/test_media_index.py tests/test_media_probe_facts.py tests/test_library_index_v2.py tests/test_media_knowledge.py tests/test_external_media_harvest.py tests/test_wikimedia_duration.py tests/test_catalogue_https.py tests/test_installed_artifact_contract.py

The packaging manifest must cover every Python source module; the installed
artifact contract and headless import smoke tests are release gates. A real
clean-install run on supported operating systems is separate evidence from
source integration. See #4173 for remaining cross-path/mesh qualification,
including browser-range sources without verified file identity.


## Sender-side metadata for opaque mirroring

Receiver metadata and the catalogue fallback cannot establish a mirrored
video's source position when the receiver exposes only cast elapsed time.
The read-only sender lease in `sender_metadata.py` and `ExternalPlayback`
is the internal contract for an explicitly consented, authenticated companion.
It binds to one observed receiver/app session, accepts bounded title, source
duration, position, pause and rate reports, rejects replay, and expires after
ten seconds without a valid report. Session changes revoke it. A paired source
clock is distinct from receiver-confirmed media and never grants seek rights.

The SmoothCast Companion browser extension (#4241) is that companion. Its
source ships in `sender_companion_files.py`; `portal_sender_http.py` serves it
at `/companion` (guide) and `/companion/smoothcast-companion.zip`, and carries
its reports over `POST /api/sender/bind|report|release`.

- **Consent and scope.** The person presses the extension's toolbar button on
  the tab they are casting, checks the suggested title and presses Share.
  `activeTab` + `scripting` reach that tab only; host access is requested for
  one host at a time (the SmoothCast computer, or a player embedded from another
  site). With several active players the person chooses; nothing is guessed.
- **What is sent.** Title, length, position, paused and rate. Never an address,
  page content or history. A live stream sends a title and no timeline.
- **Trust.** The room session cookie with `room:write`, that session's CSRF
  token, a browser-extension `Origin` (a web page cannot forge one) and the
  lease token. No other portal route accepts an extension origin.
- **Lifetime.** Reports every two seconds and on play, pause and seek. A lapsed
  lease is renewed only for the same observed mirror session (`expect`); a new
  cast answers `portal.sender_session_changed` and the companion stops. Closing the tab
  or pressing Stop sharing releases the lease at once.

- **Asking at install.** `setup/companion_offer.py` explains why and what it
  does and asks once per install, in the first-launch slot on Linux, macOS and
  Windows; yes unpacks the extension into the user data folder
  (`companion/smoothcast-companion`) and prints the three browser steps. On the
  SmoothCast computer the WebUI asks the same on first open (covers installs
  with no terminal) and `/companion` names that folder. A browser only accepts
  an extension its user adds, so SmoothCast never installs it silently.

Remaining: a browser-store listing (today it is loaded unpacked), durable
sender-evidence harvesting with its own provenance, and catalogue runtime for a
title-only report. Players inside a cross-origin frame need the per-site Allow
step; that path has no automated browser case yet.

    python3 -m pytest -q tests/test_sender_companion.py


## Typed title for an unrecognised stream (#4241)

When nothing the receiver or a paired tab reports identifies external media
(`status.external.needs_identity`), the Live pane shows a small box under the
timeline. The person types what is playing; `external_identify.candidates`
searches the film catalogue (two storefronts) and the TV catalogue through the
pinned catalogue transport, ranks exact, partial and misspelt matches, and the
page asks one question at a time, for example `Movie: Field of Dreams (1989)?`.

- **Nothing is applied without Yes.** No shows the next match. `confirm` can
  only apply a candidate the catalogue returned to that session for the stream
  still playing; another cast or media session drops it.
- **What Yes gives.** Title, catalogue identity (so the existing artwork lookup
  runs) and the catalogue runtime, labelled estimated. A receiver-reported
  length always wins.
- **Playhead.** An estimate: it starts at the optional "Now at" time, otherwise
  at the cast's elapsed time, and runs while the receiver reports playing. A
  pause or seek in a mirrored tab is invisible to the receiver, so it drifts;
  the Companion gives the true position. It never grants seeking.
- **Consent.** The owner's title-lookup setting must be on; the typed text goes
  only to the two catalogues.

Routes: `POST /api/external/identify|confirm|forget` (`portal_external_identify.py`).

    python3 -m pytest -q tests/test_external_identify.py


## Permanent regression contracts (2.7.0)

Run the focused tests in addition to the full platform and browser gates:

    python3 -m pytest -q tests/test_sender_metadata.py tests/test_headless_external.py tests/test_external_duration_observation.py tests/test_media_knowledge.py tests/test_external_media_harvest.py tests/test_library_index_v2.py tests/test_headless_web_updater.py tests/test_portal_update_status.py tests/test_web_update_header.py
    python3 scripts/ci/major_browser_smoke.py

The real-browser gate includes the entire test_portal_live_external.py suite.
Its acceptance cases cover first usable title, estimated vs reported runtime,
continuous playhead, paused clock, source switch, opaque mirroring, authorised
sender reports, expired grant, and visible deferred update with no browser
navigation, cast command or false version advancement. Sender bridge tests
exercise validation, replay, rebinding, expiry and rate/end clamping.
The harvest tests cover denied worker admission, retry, dedup, database reopen
and prevention of mirror transport facts contaminating finite source runtime.
Keep exact-SHA full qualification; missing/skipped browser cases are not passes.
The installed browser companion and authenticated transport (#4241) need their
own end-to-end cases before they can be called complete.


## Canonical design ethos — owner direction, 5 December 2026

**Learn once, reuse everywhere appropriate.** SmoothCast is a smart, shared-nothing
swarm, not a central metadata service or surveillance system. Each participating
pnode owns its local knowledge, cache and evidence; loss of one node or an internet
connection must not invalidate knowledge held elsewhere. A friendly home LAN is
the default collaboration context, not blanket permission to control devices,
read private browsing history, or trust unauthenticated messages.

* Learn from every eligible media encounter, even when it already has a runtime:
  receiver metadata, selected sender reports, indexed media, uploaded byte evidence,
  and previously resolved public identities. Keep evidence and provenance distinct.
* Prefer immediate receiver/sender facts and nonblocking warm knowledge, then local
  durable data and qualified catalogue fallback. Coalesce duplicate work and
  preserve the playhead; never make playback wait for disk or network.
* Passively harvest other discovered receivers while one is foregrounded, including
  while our own media plays. One secondary read in flight at the active cadence,
  at most eight discovered observer ports; no LOAD, STOP, receiver takeover,
  new media download, or foreground source switch for learning purposes.
* Retain useful technical and identity facts within the documented bounded local
  retention policy. Do not persist who watched, room/device identifiers, raw
  URLs, credentials, session identifiers or playhead history. Provide owner
  control over retention, clearing and future peer exchange.
* Future peer exchange must use existing authenticated mesh membership and
  idempotent, bounded fact reconciliation. Nodes retain independent local stores,
  avoid a central database, and coordinate work to avoid duplicate probing.
  Exchange only explicitly shareable media facts, not private playback history.
  Conflicting evidence is preserved rather than silently overwritten; no catalogue
  match proves byte equality or grants receiver control.

Secondary harvesting is a local implementation step; authenticated cross-pnode
fact exchange, long-term retention policy and installed sender transport are
separate outstanding work, not capabilities implied by this document.
