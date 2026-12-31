"""Build small Plex library databases for tests.

The column names and types were read from a database Plex Media Server 1.43.6 made itself (only the
columns used here are kept), including the collation and search tokenizer stock SQLite does not have.
"""
import shutil
import sqlite3

DB_NAME = "com.plexapp.plugins.library.db"
GB = 10 ** 9
AT = 1_700_000_000                              # when things were watched, unless a test says otherwise
SCHEMA = """
CREATE TABLE "accounts" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "name" varchar(255), "created_at" dt_integer(8));
CREATE TABLE "metadata_items" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "library_section_id" integer, "parent_id" integer,
 "metadata_type" integer, "guid" varchar(255), "title" varchar(255), "title_sort" varchar(255) COLLATE NOCASE,
 "original_title" varchar(255), "index" integer, "absolute_index" integer, "originally_available_at" dt_integer(8), "year" integer,
 "deleted_at" dt_integer(8), "extra_data" varchar(255));
CREATE TABLE "media_items" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "library_section_id" integer, "metadata_item_id" integer,
 "size" integer(8), "duration" integer, "deleted_at" dt_integer(8));
CREATE TABLE "media_parts" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "media_item_id" integer, "file" varchar(255),
 "index" integer, "size" integer(8), "duration" integer, "deleted_at" dt_integer(8));
CREATE TABLE "metadata_item_settings" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "account_id" integer, "guid" varchar(255),
 "rating" float, "view_offset" integer, "view_count" integer, "last_viewed_at" dt_integer(8), "skip_count" integer DEFAULT 0);
CREATE TABLE "metadata_item_views" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "account_id" integer, "guid" varchar(255),
 "metadata_type" integer, "grandparent_title" varchar(255), "parent_index" integer, "parent_title" varchar(255), "index" integer,
 "title" varchar(255), "viewed_at" dt_integer(8), 'originally_available_at' dt_integer(8));
CREATE TABLE "metadata_item_accounts" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "account_id" integer, "metadata_item_id" integer);
CREATE TABLE "tags" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "tag" varchar(255) COLLATE NOCASE, "tag_type" integer,
 "extra_data" varchar(255));
CREATE TABLE "taggings" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "metadata_item_id" integer, "tag_id" integer, "index" integer);
CREATE TABLE "play_queue_generators" ("id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "playlist_id" integer, "metadata_item_id" integer,
 "uri" varchar(255), "order" float);
CREATE INDEX "index_metadata_items_on_parent_id" ON "metadata_items" ("parent_id" );
CREATE INDEX 'index_title_sort_icu' ON 'metadata_items' ('title_sort' COLLATE icu_root);
"""
SEARCH = ("CREATE VIRTUAL TABLE fts4_metadata_titles_icu USING fts4(title, title_sort, original_title, "
          "tokenize=collating 'root@colStrength=primary;colAlternate=shifted')")


class PlexFixture:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.create_collation("icu_root", lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold()))
        self.db.execute("PRAGMA page_size=1024")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.execute("PRAGMA writable_schema=ON")    # the tokenizer itself lives inside Plex
        self.db.execute("INSERT INTO sqlite_master VALUES ('table','fts4_metadata_titles_icu',"
                        "'fts4_metadata_titles_icu',0,?)", (SEARCH,))
        self.db.execute("PRAGMA writable_schema=OFF")
        self.account(1, "Owner")

    def _add(self, table, **row):
        columns = ",".join(f'"{name}"' for name in row)
        return self.db.execute(f"INSERT INTO {table}({columns}) VALUES ({','.join('?' * len(row))})",
                               tuple(row.values())).lastrowid

    def account(self, number, name):
        self._add("accounts", id=number, name=name)

    def item(self, kind, title, *files, guid=None, **columns):
        """``files`` are versions; each is (path, size, seconds) or a list of those for a film in parts."""
        number = self._add("metadata_items", metadata_type=kind, title=title, title_sort=title, **columns)
        self.db.execute("UPDATE metadata_items SET guid=? WHERE id=?", (guid or f"plex://test/{number}", number))
        for version in files:
            parts = version if isinstance(version, list) else [version]
            media = self._add("media_items", metadata_item_id=number, size=sum(p[1] for p in parts),
                              duration=int(sum(p[2] for p in parts) * 1000))
            for index, (path, size, seconds) in enumerate(parts):
                self._add("media_parts", media_item_id=media, file=path, index=index, size=size,
                          duration=int(seconds * 1000))
        return number

    def show(self, title, **columns):
        return self.item(2, title, **columns)

    def episode(self, show, season, episode, *files, title="", **columns):
        row = self.db.execute('SELECT id FROM metadata_items WHERE parent_id=? AND "index"=?', (show, season)).fetchone()
        parent = row[0] if row else self.item(3, "", parent_id=show, index=season)
        return self.item(4, title, *files, parent_id=parent, index=episode, **columns)

    def guid(self, number):
        return self.db.execute("SELECT guid FROM metadata_items WHERE id=?", (number,)).fetchone()[0]

    def seen(self, item, account=1, *, count=0, at=0.0, rating=None, last=AT):
        self._add("metadata_item_settings", account_id=account, guid=item if isinstance(item, str) else self.guid(item),
                  view_count=count, view_offset=int(at * 1000) or None, rating=rating, last_viewed_at=last)

    def tag(self, item, tag, kind=314):
        row = self.db.execute("SELECT id FROM tags WHERE tag=?", (tag,)).fetchone()
        number = row[0] if row else self._add("tags", tag=tag, tag_type=kind)
        self._add("taggings", metadata_item_id=item, tag_id=number)

    def playlist(self, title, *items, account=1, uri=None):
        number = self.item(15, title, extra_data=f'{{"pv:owner":"{account}"}}')
        self._add("metadata_item_accounts", account_id=account, metadata_item_id=number)
        for place, item in enumerate(items, 1):
            self._add("play_queue_generators", playlist_id=number, metadata_item_id=item, order=place * 1000.0)
        if uri:
            self._add("play_queue_generators", playlist_id=number, uri=uri, order=0.0)
        return number

    def collection(self, title, *items, section=1, smart=False, old=False):
        """``old`` is how versions before guids in tags wrote them, with a query string for extra data."""
        extra = ("at%3Asmart=1" if old else '{"at:smart":"1"}') if smart else None
        number = self.item(18, title, library_section_id=section, extra_data=extra)
        tag = self._add("tags", tag=title, tag_type=2,
                        extra_data=None if old else f'{{"at:guid":"{self.guid(number)}"}}')
        for item in items:
            self._add("taggings", metadata_item_id=item, tag_id=tag)
        return number

    def save(self):
        """The finished file, as Plex leaves it when stopped."""
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.close()
        return self.path

    def copy_while_running(self, folder):
        """What a copy taken under a running Plex looks like: the newest changes are still in the WAL."""
        self.db.commit()
        folder.mkdir()
        for end in ("", "-wal"):
            shutil.copy(f"{self.path}{end}", folder / (DB_NAME + end))
        return folder / DB_NAME


def row(rel_path, size, duration, **columns):
    """A library index entry, as the real indexer would build it from this name."""
    from types import SimpleNamespace

    import library_folders
    import library_index_v2
    info = SimpleNamespace(st_size=size, st_mtime_ns=1, st_ino=1)
    folder = library_folders.LibraryFolder(id="f", path="/house", label="House")
    entry = library_index_v2.build_entry(folder, rel_path, info, "", {"format": {"duration": str(duration)}} if duration
                                         else {})
    entry["content_key"] = "qh:" + f"{abs(hash((rel_path, size))):032x}"[-32:]
    return {**entry, **columns}


def home(plex):
    """A family's Plex on Windows, and this house's files, reorganised since."""
    plex.account(77, "Kid")                     # a managed user: an account with no plex.tv sign-in
    heat = plex.item(1, "Heat", (r"D:\Films\Heat (1995)\Heat.1995.mkv", 9 * GB, 10200), year=1995)
    alien = plex.item(1, "Alien", (r"D:\Films\Alien (1979)\Alien.mkv", 8 * GB, 7000), year=1979)
    show = plex.show("The Wire", year=2002)
    one = plex.episode(show, 1, 1, (r"\\nas\tv\The Wire\Season 1\The.Wire.S01E01.mkv", 2 * GB, 3700), title="The Target")
    two = plex.episode(show, 1, 2, (r"\\nas\tv\The Wire\Season 1\The.Wire.S01E02.mkv", 2 * GB + 1, 3500))
    plex.item(1, "Never Seen", (r"D:\Films\Never.mkv", 5, 100), year=2000)
    plex.seen(heat, count=3, rating=10)
    plex.seen(alien, at=1234.5)
    plex.seen(one, 77, count=1)
    plex.seen(two, 77, at=600)
    plex.seen(heat, 77, count=1)
    house = [row("Heat (1995)/Heat.1995.mkv", 9 * GB, 10200.2), row("sci-fi/a.mkv", 8 * GB, 7000),
             row("The Wire/S1/The Wire - 1x01.mkv", GB, 3700.4), row("The Wire/Season 1/The.Wire.S01E02.mkv", GB, 3500)]
    return house


def install(monkeypatch, folder, house):
    """Make ``house`` this computer's library index, with its own empty state and cache folders."""
    import library_index_v2
    import paths
    index = folder / "library.sqlite3"
    db = library_index_v2._open(index)
    columns = library_index_v2.ENTRY_COLUMNS
    db.executemany(f"INSERT INTO entries({','.join(columns)},updated_seq) VALUES ({','.join('?' * len(columns))},1)",
                   [tuple(r[c] for c in columns) for r in ({**r, "ino": "1"} for r in house)])
    db.commit()
    db.close()
    monkeypatch.setattr(library_index_v2, "DEFAULT_DB", index)
    monkeypatch.setattr(paths, "state_dir", lambda: folder / "state")
    monkeypatch.setattr(paths, "cache_dir", lambda: folder / "cache")
