"""Candidates for a title a person typed for an unrecognised external stream (#4241).

A receiver that reports no usable title (Chrome tab mirroring above all) leaves
nothing to look up, so the person may type what is playing. This turns that
text into a short ranked list of film, episode and series candidates for them to
confirm; nothing here is applied without that confirmation. Pure: the caller
supplies ``fetch`` (the pinned catalogue transport) and ``cancelled``.

Sources: Apple Search (films and songs), TVmaze (series and episodes), and
Wikidata for exact film cross-identifiers. Runtimes are catalogue estimates;
an edition on screen can differ.
"""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import find_film_wikidata
import find_query

from catalogue_fields import _display, _genres, _imdb, _normal, _summary, canonical_identity, series_score
from external_identity import _EPISODE_MARKER

MAX_TEXT = 120
MAX_SECONDS = 7 * 86400
MIN_IDENTITY_CONFIDENCE = 0.90
_YEAR = r"(?:19[2-9]|20[0-4])\d"
_SIMILAR = 0.72


def catalogue_page(identity, value):
    """Return an identity-checked public catalogue page, never a media URL.

    Strip affiliate/tracking parameters; preserve only a song selector on an
    album page. Do not follow redirects, infer availability or fetch the URL.
    """
    if (not isinstance(identity, str) or not isinstance(value, str)
            or not 0 < len(value) <= 1024 or not value.isascii()
            or any(ord(c) <= 32 or ord(c) >= 127 for c in value)):
        return None
    match = re.fullmatch(r"(apple:(?:movie|song|ebook|audiobook)|tvmaze:show):([1-9][0-9]{0,15})", identity)
    if not match:
        return None
    kind, ident = match.groups()
    if int(ident) > 2**53 - 1:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https":
            return None
        host = parts.netloc
        if kind == "tvmaze:show":
            if host == "www.tvmaze.com" and re.fullmatch(
                    rf"/shows/{ident}(?:/[A-Za-z0-9_-]+)?/?", parts.path):
                return urlunsplit(("https", host, parts.path, "", ""))
            return None
        allowed = {"apple:movie": ("itunes.apple.com",),
                   "apple:song": ("music.apple.com", "itunes.apple.com"),
                   "apple:ebook": ("books.apple.com", "itunes.apple.com"),
                   "apple:audiobook": ("books.apple.com", "itunes.apple.com")}
        if host not in allowed[kind]:
            return None
        route = {"apple:movie": "movie", "apple:song": "song",
                 "apple:ebook": "book", "apple:audiobook": "audiobook"}[kind]
        params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=32)
        if re.fullmatch(rf"/[a-z]{{2}}/{route}(?:/[A-Za-z0-9_-]+)?/id{ident}/?", parts.path):
            if "i" not in params:
                return urlunsplit(("https", host, parts.path, "", ""))
        if (kind == "apple:song" and params.get("i") == [ident]
                and re.fullmatch(r"/[a-z]{2}/album(?:/[A-Za-z0-9_-]+)?/id[1-9][0-9]{0,15}/?", parts.path)):
            return urlunsplit(("https", host, parts.path, urlencode({"i": ident}), ""))
    except ValueError:
        return None
    return None


def parse(text) -> tuple[str, int | None, int | None, int | None] | None:
    """``(name, year, season, episode)`` from typed text; None when there is nothing to search."""
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        return None
    text = " ".join("".join(c if c.isprintable() and c not in "/\\@:" else " " for c in text).split())
    season = episode = year = None
    marker = _EPISODE_MARKER.search(text)
    if marker:
        pair = (marker.group(1, 2) if marker.group(1) else
                marker.group(3, 4) if marker.group(3) else marker.group(5, 6))
        season, episode = int(pair[0]), int(pair[1])
        text = text[:marker.start()]
        if episode == 0:
            return None
    dated = re.fullmatch(rf"(.+?)[ (\[]+({_YEAR})[)\]]?", text.strip(" -"))
    if dated and _normal(dated[1]):
        text, year = dated[1], int(dated[2])
    name = text.strip(" -.,")
    return (name, year, season, episode) if len(_normal(name)) >= 2 else None


def _score(wanted: str, found: str) -> float:
    import difflib
    if not wanted or not found:
        return 0.0
    if wanted == found:
        return 1.0
    if found.startswith(wanted + " ") or wanted.startswith(found + " "):
        return 0.86
    if f" {wanted} " in f" {found} ":
        return 0.8
    ratio = difflib.SequenceMatcher(None, wanted, found).ratio()
    return ratio * 0.9 if ratio >= _SIMILAR else 0.0


def _seconds(value, unit: float) -> float | None:
    if type(value) not in (int, float) or not 0 < value * unit <= MAX_SECONDS:
        return None
    return float(value * unit)


def valid_catalogue(url, result) -> bool:
    """True for a real catalogue reply, even an empty one; False for None, a
    malformed payload or an upstream error object."""
    if not isinstance(result, (dict, list)):
        return False
    if isinstance(result, dict) and ("error" in result or (
            url.startswith("https://itunes.apple.com/search?")
            and not isinstance(result.get("results"), list))):
        return False
    if url.startswith("https://api.tvmaze.com/search/shows?"):
        return isinstance(result, list)
    if url.startswith("https://www.wikidata.org/w/api.php?"):
        if not isinstance(result, dict):
            return False
        action = parse_qs(urlsplit(url).query).get("action", [None])[0]
        if action == "query":
            if "query" not in result:
                # MediaWiki returns a batchcomplete marker without pages
                # for a genuine zero-result generator response.
                return "batchcomplete" in result and "continue" not in result
            query = result["query"]
            pages = query.get("pages") if isinstance(query, dict) else None
            # Pages that all carry unreadable terms are a garbled reply, not "no films".
            return isinstance(pages, dict) and not (pages and all(
                not isinstance(page, dict) or not isinstance(page.get("entityterms", {}), dict)
                for page in pages.values()))
        if action == "wbsearchentities":
            return isinstance(result.get("search"), list)
        if action == "wbgetentities":
            return isinstance(result.get("entities"), dict)
        return False
    return True


def _get(fetch, url):
    try:
        return fetch(url)
    except Exception:  # noqa: BLE001 - codeql[py/catch-base-exception] one catalogue failing must not hide the other
        return None


def _films(name, year, fetch, cancelled, *, distinct=False, cast_ready=lambda: False) -> list[tuple[float, dict]]:
    wanted, found = _normal(name), {}
    params = {"term": name, "media": "movie", "entity": "movie", "limit": 50}
    # A bare title can also be absent from the default storefront. Try the
    # allowlisted GB store when the default has no exact requested edition.
    for country in (None, "GB"):
        if cancelled():
            break
        if country:
            params["country"] = country
        data = _get(fetch, "https://itunes.apple.com/search?" + urlencode(params))
        rows = data.get("results") if isinstance(data, dict) else None
        for order, row in enumerate(rows[:50] if isinstance(rows, list) else ()):
            title = _display(row.get("trackName")) if isinstance(row, dict) else None
            released = row.get("releaseDate") if title else None
            if (not title or row.get("kind") != "feature-movie" or not isinstance(released, str)
                    or not re.fullmatch(_YEAR, released[:4])):
                continue
            made, score = int(released[:4]), _score(wanted, _normal(title))
            if distinct and find_query.title_relevance_rank(name, title):
                score = max(score, 0.8)  # Find relevance, not playback identity
            if not score:
                continue
            if year is not None:
                score += 0.2 if made == year else -0.3
            provider_id = (row.get("trackId") if type(row.get("trackId")) is int
                           and 0 < row["trackId"] <= 2**53 - 1 else None)
            key = (_normal(title), made, provider_id) if distinct else (_normal(title), made)
            entry = {"kind": "film", "title": title, "year": made,
                     "runtime": _seconds(row.get("trackTimeMillis"), 0.001),
                     "query": ("film", title.casefold(), made, 0), "artwork": None,
                     "provider": "Apple", "provider_id": provider_id,
                     "description": _summary(row.get("longDescription") or row.get("shortDescription")),
                     "genres": _genres(row.get("genres") or row.get("primaryGenreName"))}
            if distinct:
                entry["catalogue_url"] = catalogue_page(canonical_identity(entry), row.get("trackViewUrl"))
            if released[:10] > time.strftime("%Y-%m-%d", time.gmtime()):
                entry["unreleased"] = True
            entry["artwork"] = (row.get("artworkUrl600") or row.get("artworkUrl512")
                                or row.get("artworkUrl100"))
            if not isinstance(entry["artwork"], str):
                entry["artwork"] = None
            # Earlier storefront rows are the catalogue's own best matches.
            if key not in found:
                found[key] = (score - order * 0.001, entry)
            else:
                prior = found[key][1]
                if (provider_id is None or prior.get("provider_id") is None
                        or prior.get("provider_id") != provider_id):
                    prior["ambiguous"] = True
                if prior["runtime"] is None and entry["runtime"]:
                    entry["ambiguous"] = prior.get("ambiguous", False)
                    found[key] = (score - order * 0.001, entry)
        if any(_normal(entry["title"]) == wanted
               and (year is None or entry["year"] == year)
               for _, entry in found.values()):
            break  # an exact requested edition needs no second storefront
        if cast_ready():
            break  # verified person results; do not spend the budget on another storefront
    return list(found.values())


def _shows(name, year, season, episode, fetch, cancelled, *, find_links=False) -> list[tuple[float, dict]]:
    wanted, out = _normal(name), []
    rows = _get(fetch, "https://api.tvmaze.com/search/shows?" + urlencode({"q": name}))
    for order, row in enumerate(rows[:10] if isinstance(rows, list) else ()):
        show = row.get("show") if isinstance(row, dict) else None
        title = _display(show.get("name")) if isinstance(show, dict) else None
        ident = show.get("id") if title else None
        score = _score(wanted, _normal(title)) if title else 0.0
        if find_links and find_query.title_relevance_rank(name, title):
            score = max(score, 0.8)
        if not score or type(ident) is not int or not 0 < ident <= 999999999:
            continue
        premiered = show.get("premiered")
        made = int(premiered[:4]) if isinstance(premiered, str) and re.fullmatch(_YEAR, premiered[:4]) else None
        if year is not None and made is not None:
            score += 0.2 if made == year else -0.3
        image = show.get("image") if isinstance(show.get("image"), dict) else {}
        art = image.get("original") or image.get("medium")
        runtime = _seconds(show.get("averageRuntime") or show.get("runtime"), 60)
        externals = show.get("externals") if isinstance(show.get("externals"), dict) else {}
        out.append((score - order * 0.001, {
            "kind": "series", "title": title, "year": made, "runtime": runtime, "id": ident,
            "provider": "TVmaze", "provider_id": ident, "imdb_id": _imdb(externals.get("imdb")),
            "description": _summary(show.get("summary")), "genres": _genres(show.get("genres")),
            "query": None, "artwork": art if isinstance(art, str) else None}))
        rating = show.get("rating")
        average = series_score("TVmaze", "series", rating.get("average") if isinstance(rating, dict) else None)
        if average is not None:
            out[-1][1]["series_score"] = average  # from this same reply: no further request
        if find_links:
            entry = out[-1][1]
            entry["catalogue_url"] = catalogue_page(canonical_identity(entry), show.get("url"))
    if season is None or episode is None:
        return out
    out.sort(key=lambda pair: -pair[0])
    episodes = []
    for score, show in out[:2]:  # the two likeliest series only: bounded lookups
        if cancelled():
            break
        row = _get(fetch, f"https://api.tvmaze.com/shows/{show['id']}/episodebynumber?"
                   + urlencode({"season": season, "number": episode}))
        if not isinstance(row, dict) or row.get("season") != season or row.get("number") != episode:
            continue
        series = show["title"].casefold() + (f" ({show['year']})" if show["year"] else "")
        episode_externals = row.get("externals") if isinstance(row.get("externals"), dict) else {}
        episode_image = row.get("image") if isinstance(row.get("image"), dict) else {}
        episodes.append((score + 0.1, {
            "kind": "episode", "title": f"{show['title']} S{season:02d}E{episode:02d}",
            "episode_title": _display(row.get("name")), "year": show["year"],
            "runtime": _seconds(row.get("runtime"), 60) or show["runtime"],
            "provider": "TVmaze", "provider_id": show["id"],
            "season": season, "episode": episode,
            "imdb_id": show.get("imdb_id") or _imdb(episode_externals.get("imdb")),
            "description": _summary(row.get("summary") or show.get("description")),
            "genres": list(show.get("genres") or []),
            "query": ("episode", series, season, episode),
            "artwork": (episode_image.get("original") or episode_image.get("medium"))
            if episode_image else show.get("artwork")}))
        if "series_score" in show:  # the series' score, never the single episode's
            episodes[-1][1]["series_score"] = show["series_score"]
    return episodes


def label(candidate: dict) -> str:
    """The question put to the person, e.g. ``Movie: Field of Dreams (1989)``."""
    kind = {"film": "Movie", "episode": "Episode", "series": "TV series"}[candidate["kind"]]
    text = f"{kind}: {candidate['title']}"
    if candidate["kind"] == "episode" and candidate.get("episode_title"):
        text += f" – {candidate['episode_title']}"
    elif candidate.get("year"):
        text += f" ({candidate['year']})"
    return text


def candidates(text, fetch, cancelled=lambda: False, *, limit: int = 4) -> list[dict]:
    """Likeliest first. Empty when the text is unusable or nothing resembles it."""
    parsed = parse(text)
    if parsed is None:
        return []
    name, year, season, episode = parsed
    found = _shows(name, year, season, episode, fetch, cancelled)
    if season is None:
        found += _films(name, year, fetch, cancelled)
    # A film outranks a same-scored series: a typed bare title is more often a film.
    found.sort(key=lambda pair: (-pair[0], pair[1]["kind"] != "film"))
    out = []
    for _score_value, entry in found[:limit]:
        entry.pop("id", None)
        entry["label"] = label(entry)
        out.append(entry)
    return out


def _music_metadata(title, artist, album, fetch, cancelled):
    if (not all(isinstance(value, str) and 1 <= len(value) <= 120
                and all(ch.isprintable() and ch not in "/\\:@" for ch in value)
                for value in (title, artist))
            or (album is not None and (not isinstance(album, str) or len(album) > 120
                or any(not ch.isprintable() or ch in "/\\:@" for ch in album)))):
        return None
    params = {"term": " ".join(part for part in (title, artist, album or "") if part),
              "media": "music", "entity": "song", "limit": 50}
    rows = _get(fetch, "https://itunes.apple.com/search?" + urlencode(params))
    rows = rows.get("results") if isinstance(rows, dict) else None
    if not isinstance(rows, list) or len(rows) >= 50 or cancelled():
        return None
    exact = [row for row in rows[:50] if isinstance(row, dict) and row.get("kind") == "song"
             and _normal(row.get("trackName")) == _normal(title)
             and _normal(row.get("artistName")) == _normal(artist)]
    if isinstance(album, str) and album.strip():
        exact = [row for row in exact if _normal(row.get("collectionName")) == _normal(album)]
    ids = {row.get("trackId") for row in exact if type(row.get("trackId")) is int
           and 0 < row["trackId"] <= 2**53 - 1}
    if len(ids) != 1:
        return None
    track_id = next(iter(ids))
    matches = [row for row in exact if row.get("trackId") == track_id]
    years = {int(row["releaseDate"][:4]) for row in matches
             if isinstance(row.get("releaseDate"), str)
             and re.fullmatch(_YEAR, row["releaseDate"][:4])}
    runtimes = {_seconds(row.get("trackTimeMillis"), 0.001) for row in matches}
    runtimes.discard(None)
    collection_ids = {row.get("collectionId") for row in matches
                      if type(row.get("collectionId")) is int and 0 < row["collectionId"] <= 2**53 - 1}
    genre_values = [row.get("primaryGenreName") for row in matches]
    genres = _genres(genre_values)
    artwork = next((row.get("artworkUrl100") for row in matches
                    if isinstance(row.get("artworkUrl100"), str)), None)
    if cancelled():
        return None
    provider_id = track_id
    collection_id = next(iter(collection_ids)) if len(collection_ids) == 1 else None
    provenance = {"title": "Apple", "artist": "Apple"}
    year = next(iter(years)) if len(years) == 1 else None
    runtime = next(iter(runtimes)) if len(runtimes) == 1 else None
    albums = {row["collectionName"] for row in matches
              if isinstance(row.get("collectionName"), str) and row["collectionName"].strip()}
    album_name = next(iter(albums)) if len(albums) == 1 else None
    if year is not None:
        provenance["year"] = "Apple"
    if runtime is not None:
        provenance["runtime"] = "Apple"
    if genres:
        provenance["genres"] = "Apple"
    if album_name:
        provenance["album"] = "Apple"
    if artwork:
        provenance["artwork"] = "Apple"
    return {"kind": "music", "title": title, "artist": artist, "album": album_name,
            "year": year, "runtime": runtime, "description": None, "genres": genres,
            "provider": "Apple", "provider_id": provider_id, "collection_id": collection_id,
            "artwork": artwork, "imdb_id": None, "provenance": provenance}


def identify(query, fetch, cancelled=lambda: False, *, film_fallback=None) -> dict | None:
    """Resolve one exact catalogue identity before its metadata is published."""
    if not isinstance(query, tuple) or len(query) != 4 or cancelled():
        return None
    kind, name, first, second = query
    if kind == "music" and len(query) == 4:
        record = _music_metadata(name, first, second or None, fetch, cancelled)
        if record is None:
            return None
        record.update(confidence=0.99,
                      match_basis=("exact_title_artist_album" if second else "exact_title_artist_unique_track"))
        record["identity_id"] = canonical_identity(record)
        return record
    if not isinstance(name, str) or len(name) > 200:
        return None
    if kind == "film":
        text = f"{name} {first}"
        expected = "film"
    elif kind == "episode":
        show_name = re.sub(r" \((?:19[2-9]|20[0-4])\d\)$", "", name)
        text = f"{show_name} S{first:02d}E{second:02d}"
        expected = "episode"
    elif kind == "programme" and first == 0 and second == 0:
        text, expected = name, None
    else:
        return None

    wanted = _normal(name)
    found = candidates(text, fetch, cancelled, limit=50)
    exact = []
    for candidate in found:
        candidate_kind = candidate.get("kind")
        if expected is not None and candidate_kind != expected:
            continue
        year = candidate.get("year")
        if kind == "film" and (candidate_kind != "film" or year != first
                                or _normal(candidate.get("title")) != wanted):
            continue
        if kind == "episode":
            if (candidate_kind != "episode" or candidate.get("query") is None
                    or candidate["query"][2:] != (first, second)):
                continue
            candidate_series = re.sub(r" S\d{2}E\d{2}$", "", candidate.get("title", ""))
            if _normal(candidate_series) != _normal(re.sub(r" \((?:19[2-9]|20[0-4])\d\)$", "", name)):
                continue
            qualified_year = re.search(r" \((\d{4})\)$", name)
            if qualified_year and year != int(qualified_year[1]):
                continue
        if kind == "programme":
            if (candidate_kind == "film" and _normal(candidate.get("title")) != wanted
                    or candidate_kind == "series" and _normal(candidate.get("title")) != wanted
                    or candidate_kind == "episode"):
                continue
        # Display fields are not identities: two catalogue entries can have the
        # same title and year while describing different works. Only collapse
        # duplicate search rows that point at the same stable catalogue ID.
        identity = canonical_identity(candidate)
        if identity is None:
            continue
        if identity not in {item[0] for item in exact}:
            exact.append((identity, candidate))
    if not exact and film_fallback is not None and kind in {"film", "programme"} and not cancelled():
        try:
            fallback = film_fallback(name, first if kind == "film" else None, fetch, cancelled)
        except (OSError, ValueError, TimeoutError):
            fallback = None
        if not isinstance(fallback, dict) or cancelled():
            return None
        fallback.update(confidence=0.99, match_basis="exact_title_year_unique")
        fallback["identity_id"] = canonical_identity(fallback)
        return fallback
    if len(exact) != 1 or cancelled():
        return None
    candidate = exact[0][1]
    if candidate.get("ambiguous") is True:
        return None
    basis = ("exact_series_episode_unique" if kind == "episode" else
             "exact_title_year_unique" if candidate.get("year") is not None else
             "exact_title_unique_provider_id")
    confidence = 0.99 if kind in {"film", "episode"} or candidate.get("year") is not None else 0.93
    candidate = dict(candidate)
    candidate["confidence"] = confidence
    candidate["match_basis"] = basis
    candidate["identity_id"] = canonical_identity(candidate)
    return candidate


def harvest(identity, cancelled=lambda: False) -> dict | None:
    """Project catalogue facts only after a unique, high-confidence identity exists."""
    if (not isinstance(identity, dict) or cancelled()
            or type(identity.get("confidence")) not in (int, float)
            or not MIN_IDENTITY_CONFIDENCE <= identity["confidence"] <= 1.0):
        return None
    identity_id = canonical_identity(identity)
    if identity_id is None or (identity.get("identity_id") not in (None, identity_id)):
        return None
    if identity.get("kind") == "music":
        record = dict(identity)
        record["identity_id"] = identity_id
        if record.get("artwork"):
            record.setdefault("provenance", {})["artwork"] = record.get("provider")
        return record if not cancelled() else None
    candidate = identity
    provider = candidate.get("provider")
    provenance = candidate.get("provenance")
    provenance = dict(provenance) if isinstance(provenance, dict) else {}
    for field in ("title", "year", "runtime", "description", "genres", "artwork"):
        if candidate.get(field) not in (None, [], ""):
            provenance.setdefault(field, provider)
    if candidate.get("imdb_id"):
        provenance.setdefault("imdb_id", provider)
    record = {
        "kind": candidate["kind"], "title": candidate["title"],
        "year": candidate.get("year"), "runtime": candidate.get("runtime"),
        "description": candidate.get("description"), "genres": candidate.get("genres", []),
        "provider": provider, "provider_id": candidate.get("provider_id"),
        "imdb_id": candidate.get("imdb_id"),
        "artwork": candidate.get("artwork"),
        "identity_id": identity_id,
        "confidence": candidate.get("confidence"),
        "match_basis": candidate.get("match_basis"),
        "provenance": provenance,
    }
    if candidate.get("kind") == "episode":
        record["season"], record["episode"] = candidate.get("season"), candidate.get("episode")
    if "series_score" in candidate:
        record["series_score"] = candidate["series_score"]
    return record if not cancelled() else None


def metadata(query, fetch, cancelled=lambda: False, *, film_fallback=None) -> dict | None:
    """Compatibility wrapper for the two-stage identity and metadata harvest."""
    identity = identify(query, fetch, cancelled, film_fallback=film_fallback)
    return harvest(identity, cancelled)


def _find_store_titles(name, kind, fetch, cancelled):
    """Read-only song/ebook/audiobook title discovery, not stream or download eligibility."""
    if cancelled():
        return []
    import find_editions  # with the first lookup, not at startup
    media, entity = {"music": ("music", "song"), "book": ("ebook", "ebook")}.get(kind, (kind, kind))
    # An audiobook is a collection of parts, so its name, number and page sit in other fields.
    spoken = kind == "audiobook"
    named, numbered, paged = (("collectionName", "collectionId", "collectionViewUrl") if spoken
                              else ("trackName", "trackId", "trackViewUrl"))
    data = _get(fetch, "https://itunes.apple.com/search?" + urlencode({
        "term": name, "media": media, "entity": entity, "limit": 50, "country": "GB"}))
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or cancelled():
        return []
    out = []
    for row in rows[:50]:
        if not isinstance(row, dict):
            continue
        if kind == "music":
            if row.get("kind") != "song":
                continue
        elif spoken:
            if row.get("wrapperType") != "audiobook":
                continue
        elif not (row.get("wrapperType") == "ebook" and row.get("kind") in (None, "ebook", "book")
                  or row.get("kind") in ("ebook", "book")):
            continue
        title = _display(row.get(named))
        creator = _display(row.get("artistName"))
        ident = row.get(numbered)
        if not title or not creator or type(ident) is not int or not 0 < ident <= 2**53 - 1:
            continue
        released = row.get("releaseDate")
        year = (int(released[:4]) if isinstance(released, str)
                and re.fullmatch(r"(?:18|19|20|21)\d{2}", released[:4]) else None)
        entry = {"kind": kind, "title": title, "year": year, "provider": "Apple",
                 "provider_id": ident, "artist" if kind == "music" else "author": creator}
        entry["catalogue_url"] = catalogue_page(canonical_identity(entry), row.get(paged))
        if kind == "music":
            entry["runtime"] = _seconds(row.get("trackTimeMillis"), 0.001)
        art = row.get("artworkUrl100")
        if isinstance(art, str):
            entry["artwork"] = art
        about = row.get("description")
        words = about[:4000] if isinstance(about, str) else ""
        if find_query.names_work(name, title, creator, words) or (
                kind != "music" and find_editions.by_author(name, title, creator, words)):
            entry["query_match"] = True  # named by title plus creator or subject words
        if isinstance(about, str) and about:
            entry["about"] = about[:4000]  # internal relation evidence; never projected to the portal
        out.append(entry)
    return out


def find_title_candidates(name, kind, fetch, cancelled=lambda: False):
    """Independent bounded Find lane; leave playback identification unchanged."""
    import find_editions  # with the first lookup, not at startup
    parsed = parse(name)
    if parsed is None or cancelled():
        return []
    title, year, season, episode = parsed
    if kind == "film":
        return _find_films(title, year, fetch, cancelled)
    elif kind == "show":
        rows = [entry for _, entry in _shows(title, year, season, episode, fetch, cancelled, find_links=True)]
    elif kind in ("music", "book", "audiobook"):
        rows = _find_store_titles(title, kind, fetch, cancelled)
    else:
        return []
    if cancelled():
        return []
    if kind == "show":
        return (_rank_find_titles(title, rows) or find_editions.near_titles(title, rows))[:20]
    wanted = _normal(title)
    def phrase(row):
        return f" {wanted} " in f" {_normal(row.get('title'))} "

    matches = [row for row in rows if wanted and (phrase(row) or row.get("query_match"))]
    if not matches and kind != "music":
        matches = find_editions.near_titles(title, rows)
    def order(row):
        # #9188: the cut below must not drop an original in favour of later copies.
        music = kind == "music"
        copy = music and find_query.copy_of_another(title, row["title"], row.get("artist") or "")
        year = row.get("year")
        return (copy, _normal(row["title"]) != wanted, not phrase(row),
                (year or 9999) if music else -(year or 0))

    matches.sort(key=order)
    return matches[:20]


def _rank_find_titles(title, rows):
    ranked = [(find_query.title_relevance_rank(title, row.get("title")), row) for row in rows]
    return [row for rank, row in sorted(ranked, key=lambda pair: (
        -pair[0], -(pair[1].get("year") or 0))) if rank]


def _find_films(title, year, fetch, cancelled):
    """Start person resolution during the Apple phase, not after its deadline."""
    def safe_fetch(url):
        return _get(fetch, url)

    cast = find_film_wikidata.CastLookup(title, safe_fetch, cancelled)
    try:
        rows = [entry for _, entry in _films(title, year, fetch, cancelled, distinct=True,
                                            cast_ready=cast.ready)]
        if cancelled():
            return []
        matches = _rank_find_titles(title, rows)
        if not matches:
            matches = find_film_wikidata.find_films(title, safe_fetch, cancelled, cast_lookup=cast)
        return matches[:20]
    finally:
        cast.close()
