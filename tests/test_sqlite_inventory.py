"""Every runtime sqlite3.connect owner is listed in docs/SQLITE.md (#5758)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sqlite_connect_owners_are_inventoried():
    doc = (ROOT / "docs" / "SQLITE.md").read_text(encoding="utf-8")
    owners = {p.relative_to(ROOT).as_posix()
              for p in (ROOT / "src").rglob("*.py")
              if re.search(r"\bsqlite3\.connect\(", p.read_text(encoding="utf-8"))}
    assert owners
    missing = sorted(o for o in owners if f"`{o}`" not in doc)
    assert not missing, f"add to docs/SQLITE.md inventory: {missing}"


# #8578/#8616: public rich metadata tables have one owner. The only existing
# non-owner SQL is the narrowly enumerated read-only runtime alias bridge.
_METADATA_TABLE = re.compile(
    r"\bexternal_metadata_(?:v\d+|aliases_v\d+|alias_conflicts_v\d+|fts)\b", re.I)
_PROVIDER_ENTRY = "catalogue_title_metadata"
_ALIAS_READS = frozenset({
    "select name from sqlite_master where type='table' and name in "
    "('external_metadata_aliases_v1', 'external_metadata_alias_conflicts_v1')",
    "external_metadata_aliases_v1",
    "external_metadata_alias_conflicts_v1",
    "select 1 from external_metadata_alias_conflicts_v1 where alias=? and expires_at>?",
    "select identity_id from external_metadata_aliases_v1 where alias=? and expires_at>?",
    "select alias from external_metadata_aliases_v1 where identity_id=? and expires_at>? "
    "order by observed_at desc, alias limit 64",
})
# Existing adapters may import the transport in their resolver's scope and
# invoke it only from the callback wired to that resolver.
_ADAPTERS = {
    ("headless_external.py", "ExternalPlayback._schedule_sender_catalogue.work"): "lookup",
    ("external_duration_observation.py", "Observation._lookup"): "lookup_metadata",
}


def _scope(node, parents):
    names = []
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
    return ".".join(reversed(names))


def metadata_authority_violations(relative, source):
    """Static ownership ratchet, not an attempt at dynamic Python/SQL analysis."""
    if "external_metadata_" not in source.casefold() and _PROVIDER_ENTRY not in source:
        return []
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    parents = {child: parent for parent in nodes for child in ast.iter_child_nodes(parent)}
    wired = set()
    for node in nodes:
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id != "resolve_public_catalogue":
            continue
        scope = _scope(node, parents)
        callback = _ADAPTERS.get((relative, scope))
        if callback and any(k.arg == "lookup" and isinstance(k.value, ast.Name)
                            and k.value.id == callback for k in node.keywords):
            wired.add(scope)
    problems = set()
    for node in nodes:
        scope = _scope(node, parents)
        literal = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
        if relative != "external_metadata_cache.py" and _METADATA_TABLE.search(literal):
            allowed = (relative == "media_knowledge.py" and scope == "MediaKnowledge._external_family"
                       and " ".join(literal.casefold().split()) in _ALIAS_READS)
            if not allowed:
                problems.add((node.lineno, "canonical metadata SQL ownership"))
        if isinstance(node, ast.alias):
            reference = node.name == _PROVIDER_ENTRY
            permitted = scope in wired
        else:
            reference = ((isinstance(node, ast.Name) and node.id == _PROVIDER_ENTRY)
                         or (isinstance(node, ast.Attribute) and node.attr == _PROVIDER_ENTRY)
                         or literal == _PROVIDER_ENTRY)
            parent_scope, _, callback = scope.rpartition(".")
            permitted = (parent_scope in wired
                         and _ADAPTERS.get((relative, parent_scope)) == callback)
        if reference and not permitted:
            problems.add((node.lineno, "catalogue provider bypasses canonical resolver"))
    return sorted(problems)


def test_canonical_metadata_authority_has_no_new_bypasses():
    src = ROOT / "src"
    problems = []
    for path in sorted(src.rglob("*.py")):
        relative = path.relative_to(src).as_posix()
        problems.extend(f"{relative}:{line}: {rule}" for line, rule in
                        metadata_authority_violations(relative, path.read_text(encoding="utf-8")))
    assert not problems, "Route public catalogue evidence through MetadataCache/resolve_public_catalogue:\n" + "\n".join(problems)


def test_metadata_authority_ratchet_rejects_parallel_sql_owner():
    source = '''
def ingest(db):
    db.execute("INSERT INTO external_metadata_v2 VALUES (?)", (1,))
    db.execute("SELECT * FROM external_metadata_fts")
'''
    assert metadata_authority_violations("new_service.py", source) == [
        (3, "canonical metadata SQL ownership"), (4, "canonical metadata SQL ownership")]
    assert metadata_authority_violations("external_metadata_cache.py", source) == []
    assert metadata_authority_violations("new_service.py", source.upper().replace("DEF ", "def ")) == [
        (3, "canonical metadata SQL ownership"), (4, "canonical metadata SQL ownership")]


def test_metadata_authority_ratchet_limits_existing_alias_bridge_to_known_reads():
    source = '''
class MediaKnowledge:
    def _external_family(self, db):
        db.execute("SELECT identity_id FROM external_metadata_aliases_v1 "
                   "WHERE alias=? AND expires_at>?", ("x", 1))
'''
    assert metadata_authority_violations("media_knowledge.py", source) == []
    changed = source.replace("SELECT identity_id FROM", "DELETE FROM")
    assert metadata_authority_violations("media_knowledge.py", changed) == [
        (4, "canonical metadata SQL ownership")]
    assert metadata_authority_violations("another_service.py", source) == [
        (4, "canonical metadata SQL ownership")]


def test_metadata_authority_ratchet_requires_provider_callback_wired_to_resolver():
    source = '''
class Observation:
    def _lookup(self, query, cancelled):
        from link_acquisition import catalogue_title_metadata
        def lookup_metadata(q, stopped):
            return catalogue_title_metadata(q, stopped)
        return resolve_public_catalogue(query, lookup=lookup_metadata, cancelled=cancelled)
'''
    assert metadata_authority_violations("external_duration_observation.py", source) == []
    assert metadata_authority_violations("new_service.py", source) == [
        (4, "catalogue provider bypasses canonical resolver"),
        (6, "catalogue provider bypasses canonical resolver")]
    bypass = source.replace("resolve_public_catalogue(query, lookup=lookup_metadata, cancelled=cancelled)",
                            "catalogue_title_metadata(query, cancelled)")
    assert metadata_authority_violations("external_duration_observation.py", bypass) == [
        (4, "catalogue provider bypasses canonical resolver"),
        (6, "catalogue provider bypasses canonical resolver"),
        (7, "catalogue provider bypasses canonical resolver")]


def test_metadata_authority_ratchet_rejects_aliased_and_dynamic_provider_reference():
    source = '''
from link_acquisition import catalogue_title_metadata as fetch
def direct(provider):
    return getattr(provider, "catalogue_title_metadata")()
'''
    assert metadata_authority_violations("new_service.py", source) == [
        (2, "catalogue provider bypasses canonical resolver"),
        (4, "catalogue provider bypasses canonical resolver")]
