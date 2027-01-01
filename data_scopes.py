"""M37 / M38: tell the shared music catalog apart from one listener's private data in cache/music.sqlite.

One SQLite file still holds both. This module does not split it physically (M37/M38 ask to plan and test a
reversible separation first); it gives every table an explicit scope and the safe operations around it:

    python -B data_scopes.py report                 which table is catalog / private / machine-local, with row counts
    python -B data_scopes.py export-private OUT.json   the listener's own data, for backup or moving elsewhere
    python -B data_scopes.py forget-private --yes      remove the listener's own data (a full backup is written first);
                                                       catalog facts stay
    python -B data_scopes.py export-catalog OUT.sqlite a depersonalized copy of the catalog only — never the mixed file

Scopes:
    catalog   musical facts and identities: recordings, artists, releases, sound/section features, catalog graph
    private   the listener: plays, likes, dislikes, taste, bets, moods, queue, feedback, reactions, own libraries,
              recommendation history
    local     machine-local working state: search cursors, cooldowns, crawl queues, where the audio is stored
              (never exported; forget-private keeps it)
A table not listed here is reported as "unclassified" and treated as private for export; forget never touches it.
tests/core/test_data_scopes.py finds every `create table` in the sources and fails on a table without a scope.
"""
import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import player_paths

CATALOG = frozenset({
    'tracks', 'artists', 'albums', 'artist_debut', 'catalog_entity', 'catalog_observation', 'catalog_relation',
    'emb', 'temb', 'intro_signature', 'intro_moment', 'intro_onset', 'intro_track', 'section_index', 'track_section',
    'pl', 'pl_tr', 'audio_features',
})
PRIVATE = frozenset({
    'plays', 'liked', 'disliked', 'taste', 'arm', 'bet_forecast', 'bet_correction', 'intro_exposure', 'section_listen',
    'served', 'feedback', 'platform_feedback', 'jev_mood', 'play_queue', 'queue_policy', 'queue_transitions',
    'exploratory_starts', 'seeds', 'seed_artists', 'lib_artists', 'rec_seen', 'rec_state', 'volume_burst',
    'volume_changes', 'motif_skip', 'codex_jev_plan', 'local_audio', 'tiktok_audio', 'pool', 'sources', 'track_sources',
    'catalog_refresh', 'recommendation_frontier', 'recommendation_source_edges', 'recommendation_seen',
    'recommendation_audio',
})
# drive_audio maps each archived recording to its Drive file. forget-private keeps it: without it the recordings
# stay on Drive unreachable, and the archive would upload them again.
LOCAL = frozenset({'search_cache', 'q', 'q_pl', 'fq', 'st_q', 'feed_state', 'source_stats', 'unplayable',
                   'drive_audio', 'audio_storage', 'audio_retention',
                   'snippet'})   # snippets.py keeps it in its own file beside the database (#543)
# No current code creates these; older databases may still hold them, so they keep their scope.
LEGACY = frozenset({'motif_skip', 'volume_burst', 'feedback'})

# Personal judgements stored next to musical facts (e.g. a dev-mode tag set tracks.verdict/reason before #524).
PERSONAL_COLUMNS = {'tracks': {'verdict', 'reason', 'checked_at'}}
# Observations of the listener's own account (their library, likes, follows) are private provenance.
ACCOUNT_SOURCE_MARKS = ('me/', 'library', 'liked', 'saved', 'follow', 'account', 'history')


def scope(table):
    if table in CATALOG:
        return 'catalog'
    if table in PRIVATE:
        return 'private'
    if table in LOCAL:
        return 'local'
    return 'unclassified'


def tables(con):
    return [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name")]


def report(con):
    out = {'catalog': {}, 'private': {}, 'local': {}, 'unclassified': {}}
    for table in tables(con):
        out[scope(table)][table] = con.execute(f'select count(*) from "{table}"').fetchone()[0]
    return out


def _rows(con, table):
    cur = con.execute(f'select * from "{table}"')
    names = [d[0] for d in cur.description]
    for row in cur:
        yield {n: (v.hex() if isinstance(v, bytes) else v) for n, v in zip(names, row)}


def export_private(con, path):
    """Write private and unclassified tables as JSON {table: [rows]}; blobs become hex. Returns row counts."""
    data = {t: list(_rows(con, t)) for t in tables(con) if scope(t) in ('private', 'unclassified')}
    Path(path).write_text(json.dumps({'exported_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'tables': data},
                                     ensure_ascii=False, indent=1), encoding='utf-8')
    return {t: len(rows) for t, rows in data.items()}


def backup(con, path):
    with closing(sqlite3.connect(path)) as target:
        con.backup(target)


def forget_private(con, backup_path):
    """Back up the whole database, then delete rows of known private tables. Catalog and local stay."""
    backup(con, backup_path)
    removed = {}
    with con:
        for table in tables(con):
            if scope(table) == 'private':
                removed[table] = con.execute(f'delete from "{table}"').rowcount
    return removed


def _account_observation(source):
    source = (source or '').lower()
    return any(mark in source for mark in ACCOUNT_SOURCE_MARKS)


def export_catalog(con, path):
    """Copy catalog tables into a new SQLite file without personal columns or account-scoped observations."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f'{path} exists; choose a new file')
    counts = {}
    with closing(sqlite3.connect(path)) as out:
        for table in tables(con):
            if scope(table) != 'catalog':
                continue
            sql = con.execute("select sql from sqlite_master where type='table' and name=?", (table,)).fetchone()[0]
            columns = [r[1] for r in con.execute(f'pragma table_info("{table}")')]
            keep = [c for c in columns if c not in PERSONAL_COLUMNS.get(table, ())]
            if keep == columns:
                out.execute(sql)
            else:
                out.execute(f'create table "{table}"(' + ','.join(f'"{c}"' for c in keep) + ')')
            rows = con.execute(f'select {",".join(chr(34) + c + chr(34) for c in keep)} from "{table}"').fetchall()
            if table == 'catalog_observation':
                source_at = keep.index('source')
                rows = [r for r in rows if not _account_observation(r[source_at])]
            out.executemany(f'insert into "{table}" values({",".join("?" * len(keep))})', rows)
            counts[table] = len(rows)
        if 'catalog_relation' in counts and 'catalog_observation' in counts:
            out.execute('delete from catalog_relation where observation_id not in (select id from catalog_observation)')
            counts['catalog_relation'] = out.execute('select count(*) from catalog_relation').fetchone()[0]
        out.commit()
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('report', 'export-private', 'forget-private', 'export-catalog'))
    parser.add_argument('path', nargs='?')
    parser.add_argument('--db', default=None, help='database (default: cache/music.sqlite)')
    parser.add_argument('--yes', action='store_true', help='confirm forget-private')
    args = parser.parse_args(argv)
    db = args.db or player_paths.DB
    with closing(sqlite3.connect(db)) as con:
        if args.command == 'report':
            result = report(con)
        elif args.command == 'export-private':
            if not args.path:
                parser.error('export-private needs OUT.json')
            result = export_private(con, args.path)
        elif args.command == 'export-catalog':
            if not args.path:
                parser.error('export-catalog needs OUT.sqlite')
            result = export_catalog(con, args.path)
        else:
            if not args.yes:
                parser.error('forget-private deletes your listening data; repeat with --yes (a backup is written first)')
            target = args.path or str(Path(db).with_name(f'backup-before-forget-{time.strftime("%Y%m%d-%H%M%S")}.sqlite'))
            result = {'backup': target, 'removed': forget_private(con, target)}
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == '__main__':
    main()
