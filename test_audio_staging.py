"""Owned recommendation staging survives a process crash without keeping audio."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import audio_staging


class AudioStagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'cache')
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.root = self.home / 'cache/audio'
        self.root.mkdir(parents=True)

    def test_active_staging_is_preserved_and_normal_exit_removes_audio(self):
        with audio_staging.directory(self.home) as folder:
            (folder / 'audio.webm.part').write_bytes(b'partial')
            self.assertEqual(audio_staging.cleanup(self.home), 0)
            self.assertTrue((folder / 'audio.webm.part').exists())
        self.assertFalse(folder.exists())

    def test_abrupt_process_exit_releases_ownership_for_cleanup(self):
        script = (
            "import os,sys,audio_staging\n"
            "with audio_staging.directory(sys.argv[1]) as folder:\n"
            "    (folder / 'audio.webm.part').write_bytes(b'partial')\n"
            "    print(folder,flush=True)\n"
            "    os._exit(0)\n"
        )
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.home)],
                                cwd=Path(__file__).parent, capture_output=True, text=True,
                                timeout=10, check=True,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        folder = Path(result.stdout.strip())
        self.assertTrue((folder / 'audio.webm.part').exists())
        self.assertEqual(audio_staging.cleanup(self.home), 1)
        self.assertFalse(folder.exists())

    def test_unmarked_foreign_and_incomplete_ownership_are_preserved(self):
        for name, marker in [('recommendation-abcdefgh', None),
                             ('recommendation-12345678', b'incomplete'),
                             ('other-audio', audio_staging.MARKER)]:
            folder = self.root / name
            folder.mkdir()
            (folder / 'audio.webm').write_bytes(b'keep')
            if marker is not None:
                (folder / audio_staging.OWNER).write_bytes(marker)
        self.assertEqual(audio_staging.cleanup(self.home), 0)
        self.assertEqual(len(list(self.root.iterdir())), 3)

    def test_failed_transfer_cleans_its_own_files(self):
        with self.assertRaisesRegex(RuntimeError, 'transfer failed'):
            with audio_staging.directory(self.home) as folder:
                (folder / 'audio.webm.part').write_bytes(b'partial')
                raise RuntimeError('transfer failed')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cleanup_rechecks_resolved_target_before_recursive_delete(self):
        outside = self.home / 'unrelated'
        outside.mkdir()
        (outside / 'keep').write_bytes(b'keep')
        with patch.object(audio_staging.Path, 'resolve', return_value=outside), \
             patch.object(audio_staging.shutil, 'rmtree') as remove:
            with self.assertRaises(ValueError):
                audio_staging._remove(self.root / 'recommendation-abcdefgh', self.root)
        remove.assert_not_called()
        self.assertTrue((outside / 'keep').exists())


if __name__ == '__main__':
    unittest.main()
