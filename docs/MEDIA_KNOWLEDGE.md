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

The shipped reference outbound sandbox is Linux-only and requires the supported
system tools. Startup provisions/qualifies it in the background when available.
On macOS/Windows the existing qualified custom launcher requirement applies;
local harvesting does not depend on this. Failure or absence of a provider
must not interrupt playback. Do not bypass egress qualification to make a
lookup appear ready.

## Qualification

Run the public-repository tests with no real receiver:

    python3 -m pytest -q tests/test_media_index.py tests/test_media_probe_facts.py tests/test_library_index_v2.py tests/test_media_knowledge.py tests/test_external_media_harvest.py tests/test_wikimedia_duration.py tests/test_installed_artifact_contract.py

The packaging manifest must cover every Python source module; the installed
artifact contract and headless import smoke tests are release gates. A real
clean-install run on supported operating systems is separate evidence from
source integration. See #4173 for remaining cross-path/mesh qualification,
including browser-range sources without verified file identity.
