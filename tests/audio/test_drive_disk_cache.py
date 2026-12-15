"""Queued Drive recordings are copied to disk, nearest first (The owner 2026-12-08); the disk copy is checked when read."""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import drive_audio as D


def facts(n, size=64):
    data = bytes([n]) * size
    return dict(name=f't{n}.mp3', file_id=f'f{n}', size=size, sha256=hashlib.sha256(data).hexdigest()), data


class DiskCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.disk = patch.object(D, 'DISK', Path(self.tmp.name) / 'drive-audio')
        self.disk.start()

    def tearDown(self):
        self.disk.stop()
        self.tmp.cleanup()

    def test_nearest_first_and_slower_further_away(self):
        tracks = [facts(i) for i in range(6)]
        data = {f['file_id']: d for f, d in tracks}
        loaded, waits = [], []
        loader = lambda name, fid, size, sha: (loaded.append(fid), data[fid])[1]
        with patch.object(D, 'FILL_ROUND', 10):
            done = D.fill_once([f for f, _ in tracks], loader=loader, sleep=waits.append)
        self.assertEqual(done, 6)
        self.assertEqual(loaded, ['f0', 'f1', 'f2', 'f3', 'f4', 'f5'])
        self.assertEqual(waits, [4.0, 8.0, 12.0])        # the first three back to back, then longer and longer
        self.assertTrue(all(D.on_disk(f) for f, _ in tracks))
        self.assertEqual(D.fill_once([f for f, _ in tracks], loader=loader, sleep=waits.append), 0)

    def test_a_round_stops_after_a_few_downloads(self):
        tracks = [facts(i) for i in range(8)]
        data = {f['file_id']: d for f, d in tracks}
        done = D.fill_once([f for f, _ in tracks], loader=lambda n, fid, s, h: data[fid], sleep=lambda s: None)
        self.assertEqual(done, D.FILL_ROUND)

    def test_damaged_file_is_dropped_not_played(self):
        f, data = facts(1)
        D.write_disk(f, data)
        self.assertEqual(D.read_disk(f), data)
        D._disk_path(f).write_bytes(b'x' * f['size'])
        self.assertIsNone(D.read_disk(f))
        self.assertFalse(D._disk_path(f).exists())

    def test_ram_reads_the_disk_copy_instead_of_drive(self):
        f, data = facts(2)
        D.write_disk(f, data)
        def drive(*a):
            raise AssertionError('Drive must not be asked for a cached file')
        with patch.object(D, 'remote_bytes', drive):
            ram = D.AudioRAM(loader=D.remote_bytes)
            self.assertEqual(ram.get(f['name'], f['file_id'], f['size'], f['sha256']), data)

    def test_trim_drops_unqueued_files_first(self):
        old, old_data = facts(3)
        queued, queued_data = facts(4)
        D.write_disk(old, old_data)
        D.write_disk(queued, queued_data)
        os.utime(D._disk_path(queued), (1, 1))          # the queued file is even older
        D.trim_disk(keep=[queued], budget=64)
        self.assertFalse(D.on_disk(old))
        self.assertTrue(D.on_disk(queued))

    def test_available_counts_disk(self):
        f, data = facts(5)
        self.assertFalse(D.available(f))
        D.write_disk(f, data)
        self.assertTrue(D.available(f))

    def test_one_listing_finds_the_same_recordings_as_asking_about_each(self):
        """Issue 72: what is cached is read from one directory listing plus the RAM keys, not one stat() each."""
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        D.table(con)
        self.assertEqual(D.cached_recordings(con), {})            # no cache folder yet
        held = {}
        for n, vid in enumerate(('disk', 'ram', 'wrong-size', 'half-written', 'nowhere', 'no-extension')):
            f, data = facts(n)
            held[vid] = dict(f, duration=100.0 + n), data
        held['no-extension'][0]['name'] = 'recording'
        held['same-bytes'] = dict(held['disk'][0], duration=7.0), held['disk'][1]
        for vid, (f, _) in held.items():
            D.register_verified(con, vid, f)
        ram = D.AudioRAM(loader=lambda name, file_id, size, sha: held['ram'][1])
        with patch.object(D, 'RAM', ram):
            D.write_disk(*held['disk'])
            D.write_disk(*held['no-extension'])
            ram.get(*(held['ram'][0][key] for key in ('name', 'file_id', 'size', 'sha256')))
            wrong, part = held['wrong-size'][0], held['half-written'][0]
            D._disk_path(wrong).write_bytes(b'x' * (wrong['size'] + 1))
            D._disk_path(part).with_name(D._disk_path(part).name + '.part').write_bytes(held['half-written'][1])
            stray, stray_data = facts(40)
            D.write_disk(stray, stray_data)                       # a cached file no registration points to
            (D.DISK / 'notes.txt').write_text('not a recording', encoding='utf-8')
            every = D.recordings(con)
            expected = {vid: f for vid, f in every.items() if D.available(f)}
            self.assertEqual(set(expected), {'disk', 'ram', 'no-extension', 'same-bytes'})
            self.assertEqual(D.cached_recordings(con), expected)
            with patch.object(Path, 'stat', side_effect=AssertionError('one stat() per recording')):
                self.assertEqual(D.cached_recordings(con), expected)
        self.assertEqual(D.recordings(con, ['ram', 'nowhere', 'unknown']),
                         {vid: every[vid] for vid in ('ram', 'nowhere')})
        self.assertEqual(D.recordings(con, []), {})


if __name__ == '__main__':
    unittest.main()
