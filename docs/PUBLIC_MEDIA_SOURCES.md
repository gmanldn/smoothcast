# Public media discovery sources

Reviewed 2026-12-05; owner decision revised 2026-12-28 (#10379): hybrid discovery of reviewed authorised media alongside host-installed Stremio addons. A public listing is not a licence or proof of working downloads.

| Source | Discovery interface | Status |
| --- | --- | --- |
| Internet Archive | https://archive.org/advancedsearch.php and canonical item torrent metadata | Removed 26 December 2026 (was shipped as a built-in adapter). |
| WebTorrent | https://webtorrent.io/free-torrents | Restored in #10379 as four pinned Blender open-film identities, pending exact-SHA native qualification. |
| Public Domain Torrents | https://www.publicdomaintorrents.info/nshowcat.html?category=ALL | Candidate. The catalogue was reachable, but a linked HTTPS download endpoint could not be verified. Rights claims vary by jurisdiction. Require qualified fetch, explicit rights provenance, and actual torrent fixture before enabling. |
| Wikimedia Commons | https://commons.wikimedia.org/wiki/Commons:Video | Candidate for direct media acquisition, not a magnet index. Require fixed-origin MediaWiki API search, per-file licence and verified download origin. |
| Openverse | https://api.openverse.org/v1/ | Candidate for licensed audio discovery. External media hosts must be individually qualified; do not fetch arbitrary returned URLs. |
| Academic Torrents | https://dev.academictorrents.com/docs/searching.html | Documented RSS/infohash interface, primarily research datasets; not enabled for the media queue. |

Peer discovery is separate: the owner's own announce trackers (magnet_sources.py, tracker_book.py), then any trackers an addon's stream names for its torrent. Trackers learn the requesting IP and selected infohash; they cannot perform arbitrary title searches.

## Acceptance for a new adapter

- Stable documented API or tightly bounded reviewed publisher catalogue; no arbitrary URL fetch, redirects outside the qualified sandbox, or guest-provided tracker configuration.
- Preserve title, provider, item identity, licence claim and source page. Reject unsafe/unsupported payloads and incompatible editions; do not invent seed counts.
- Pin publisher infohash where available and authenticate torrent metadata before offering it to the user. Preserve existing download authorisation, storage reservation and media validation.
- Independent provider health/cooldown, cancellation, query/session fences and bounded result merging. No provider failure should discard successful results from another provider.
- Offline fixtures covering successful query, malformed response, identity mismatch, timeout, cancellation, duplicates and licence handling. Native isolated-worker smoke test before describing a source as qualified.


## SmartFind product acceptance — owner approved 2026-12-20

SmartFind discovers works independently of file availability. Movies, TV, Music
and Books are independent expandable categories, not alternatives selected by a
single classifier. A broad query must retain all relevant categories (for
example a franchise name shared by films, a classic TV show, and songs).

- Show direct title matches and catalogue-confirmed franchise associations
  ahead of incidental matches. Do not invent franchise relationships from
  token overlap. Keep different editions, artists and episodes distinguishable.
- Each identified work is an expandable row, even if no authorised file has
  been found. Display verified streaming/rental/purchase alternatives where
  available; metadata alone must never enable acquisition.
- Nest verified compatible variants under the work, retaining resolution,
  size, source provenance, fresh measured seeds and genuine acquisition state.
  Unknown seeds are not zero. Do not infer resolution or full-work identity
  from untrusted filenames.
- Primary Add to Queue selects the best eligible variant automatically; manual
  selection remains available. Revalidate work binding, consent, worker
  qualification and source eligibility on admission. Use idempotent request
  identities. Accepted acquisition is pending until verified and committed;
  failed or revoked work must not appear as completed playback.
- Search applicable reviewed metadata and authorised acquisition catalogues
  concurrently, independently of local/mesh sources, with incremental updates,
  bounded cancellation, cache freshness and explicit incomplete coverage.

Required 2.9 regression: a synthetic cross-category franchise-like query with
multiple film editions, older TV series, songs and books; partial provider
failure; distinct work without files; measured seed ordering; automatic/manual
variant selection; queue retry, acquisition verification, and playback.
Run deterministic Ring1, isolated Ring2 and exact-SHA release qualification.
A genuine authorised seeded fixture must establish real download readiness;
a synthetic catalogue alone does not qualify the peer worker.

First implementation slice: additive `works` metadata list and independent
recognised-work sections, up to 20 title matches per category from a bounded
lookup. Existing exact-title classification and magnet rows remain compatible.
Whole-phrase title matches are not asserted franchise membership. Live metadata now searches film, TV, Apple song and Apple Books ebook titles
in four independent bounded tasks, with a shared deadline and per-kind
admission limit. The Apple song/ebook queries use the GB storefront; returned
metadata is not availability or acquisition authority. Completed categories
survive a slow category; cached works supplement live rows. No provider URLs,
previews or artwork from these new lookups are fetched or played. Apple API
reference: https://performance-partners.apple.com/search-api. Each response reports per-kind live metadata coverage: `searched` (a valid
catalogue response, even if empty), `partial` (some successful and some failed
requests), `unavailable` (failed or timed out), or `not_searched` (no live
attempt, including admission refusal). Cached results can still appear when
live coverage is incomplete. This is coverage of the configured metadata
catalogue only, not the internet or actual file availability. The UI reports
failed, partial and unattempted categories independently of magnet coverage.
Recognised works now retain reviewed Apple movie/song/ebook and TVmaze
series/episode catalogue IDs in `identity_id`. Different IDs stay separate
when titles and years coincide. Duplicate observations of the same ID are
collapsed; anonymous title observations are display-only, not aliases or
file bindings. Episode identities require validated season and episode
coordinates. Legacy playback identification still treats ambiguous movie
editions conservatively. A provider ID identifies a catalogue entry, not
necessarily a distinct creative work, and never proves a file contains it.
Recognised work rows expand independently and preserve their expanded state
across refreshes by catalogue identity. Live provider-returned catalogue page
links are exposed only when the HTTPS host, route and numeric ID match the
reviewed identity; tracking parameters and fragments are removed. The Apple
audiobook search is a fifth bounded lookup at the same provider and storefront (#10604).
It is shown as an edition of a book only when title and author agree, apart from
the notes a store adds ("Unabridged", "Book 1", "Special Edition"); otherwise it
stands alone. A book and a TV series are linked only when the TVmaze summary
names the book's author and the titles agree, or when the book's description and
that summary both name the series. Neither link says that anything can be played. An Apple
song's album-page selector must match the song ID exactly. These links are
optional, opened only by the user, and do not imply file, rental, purchase or
streaming availability. Cached records may lack links. TVmaze episode links
are not inferred from series IDs. No new remote fetch or acquisition authority
is introduced. Live provider qualification, additional independent metadata
providers, verified franchise associations, per-work variant binding,
verified per-work watch offers and automatic source selection remain outstanding.
Refs #8372 #8376 #7985 #7379 #7708 #2070.
