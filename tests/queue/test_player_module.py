"""player.py keeps no code that cannot run or that nothing uses (issue #192).

Leftovers like these hide what the module really does: an import nothing reads, a constant defined twice, a function
nothing calls, a database write after the connection was closed, a table created twice for one event.
"""
import ast
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from unittest.mock import patch

import music
import player
from tests.paths import CACHE, ROOT

TREE = ast.parse((ROOT / 'player.py').read_text(encoding='utf-8'))


def python_sources():
    """The repository's own .py files, tracked or new, without the git-ignored ones (cache, virtual environments)."""
    out = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '*.py'],
                         cwd=ROOT, capture_output=True, check=True).stdout
    paths = sorted({ROOT / name for name in out.decode('utf-8').split('\0') if name})
    return {path: path.read_text(encoding='utf-8', errors='replace') for path in paths if path.is_file()}


class PlayerModuleTests(unittest.TestCase):
    def test_every_import_is_used(self):
        imported = set()
        for node in TREE.body:
            if isinstance(node, ast.Import):
                imported.update((alias.asname or alias.name).split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.update(alias.asname or alias.name for alias in node.names)
        read = {node.id for node in ast.walk(TREE) if isinstance(node, ast.Name)}
        self.assertEqual(sorted(imported - read), [])

    def test_each_module_level_name_is_defined_once(self):
        defined = Counter()
        for node in TREE.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined[node.name] += 1
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                defined.update(name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name))
        self.assertEqual(sorted(name for name, count in defined.items() if count > 1), [])

    def test_every_function_is_used_somewhere(self):
        sources = python_sources()
        self.assertIn(ROOT / 'player.py', sources)
        unused = []
        for node in TREE.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                word = re.compile(rf'\b{re.escape(node.name)}\b')
                if sum(len(word.findall(text)) for text in sources.values()) < 2:   # the definition itself is one
                    unused.append(node.name)
        self.assertEqual(unused, [])

    def test_on_event_does_nothing_with_the_connection_after_closing_it(self):
        on_event = next(node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name == 'on_event')
        closes = [i for i, step in enumerate(on_event.body) if isinstance(step, ast.With)
                  and any('closing(con)' in ast.unparse(item.context_expr) for item in step.items)]
        self.assertTrue(closes, 'on_event no longer closes its connection in a with block at its top level')
        later = [ast.unparse(step).splitlines()[0] for step in on_event.body[closes[-1] + 1:]
                 if any(isinstance(node, ast.Name) and node.id == 'con' for node in ast.walk(step))]
        self.assertEqual(later, [])


class EventTablesTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory(prefix='test-', dir=CACHE))
        self.enterContext(patch.object(music, 'DB', f'{home}/music.sqlite'))
        self.enterContext(patch.object(music, 'log'))

    def test_an_event_prepares_the_plays_table_only_through_its_connection_and_tables(self):
        with patch.object(music, 'plays_table', wraps=music.plays_table) as plays_table:
            con = music.db()
            player._tables(con)
            con.close()
            preparing = plays_table.call_count
            plays_table.reset_mock()
            player.on_event(dict(kind='start', videoId='not-queued'))   # a start of a track the queue never held
        self.assertEqual(plays_table.call_count, preparing)


if __name__ == '__main__':
    unittest.main()
