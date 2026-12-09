"""Source collection must progress independently of model startup."""
import ast
from pathlib import Path
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import music
import sources
from sources import common


class SourceWorkerTests(unittest.TestCase):
    def test_worker_runs_and_records_one_step_without_loading_style_model(self):
        stop = threading.Event()
        reached = threading.Event()
        connection = sqlite3.connect(':memory:', check_same_thread=False)
        job = SimpleNamespace(NAME='fixture_home', step=lambda con: (reached.set(), stop.set(), {'feed': {'candidates': 3, 'passed': 2}})[-1])
        with patch.object(music, 'db', return_value=connection), patch.object(music, 'pool_table'), patch.object(sources, 'choose', return_value=job), patch.object(music, 'log'):
            worker = threading.Thread(target=sources.maintain, args=(stop,))
            worker.start()
            worker.join(2)
        self.assertTrue(reached.is_set())
        self.assertFalse(worker.is_alive())

    def test_source_failure_closes_connection_and_waits_instead_of_spinning(self):
        stop = threading.Event()
        con = unittest.mock.Mock()
        def fail(connection):
            stop.set()
            raise RuntimeError('private URL must not be logged')
        job = SimpleNamespace(NAME='fixture', step=fail)
        with patch.object(music, 'db', return_value=con), patch.object(music, 'pool_table'), patch.object(sources, 'choose', return_value=job), patch.object(music, 'log') as log:
            sources.maintain(stop)
        con.close.assert_called_once()
        self.assertNotIn('private URL', str(log.call_args_list))

    def test_open_page_blocks_bulk_source_until_it_closes(self):
        stop = threading.Event()
        con = unittest.mock.Mock()
        job = SimpleNamespace(NAME='fixture', step=lambda con: (stop.set(), {})[-1])
        with patch.object(music, 'preparation_allowed', side_effect=[False, True]), patch.object(stop, 'wait') as wait, patch.object(music, 'db', return_value=con) as connect, patch.object(music, 'pool_table'), patch.object(sources, 'choose', return_value=job), patch.object(common, 'record'), patch.object(music, 'log'):
            sources.maintain(stop)
        wait.assert_called_once_with(1)
        connect.assert_called_once()

    def test_page_presence_gate_uses_the_page_heartbeat(self):
        import sys
        with patch.dict(sys.modules, {'page_bus': SimpleNamespace(alive=lambda: {'pages': 1})}):
            self.assertFalse(music.preparation_allowed())
        with patch.dict(sys.modules, {'page_bus': SimpleNamespace(alive=lambda: {'pages': 0})}):
            self.assertTrue(music.preparation_allowed())

    def test_canonical_worker_starts_source_thread_before_style_warmup(self):
        import worker
        tree = ast.parse(Path(worker.__file__).read_text(encoding='utf-8'))
        functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        run_calls = [ast.unparse(n.func) for n in ast.walk(functions['run']) if isinstance(n, ast.Call)]
        self.assertLess(run_calls.index('_start_background_jobs'), run_calls.index('_warm_up_style_model'))
        jobs = [n for n in ast.walk(functions['_start_background_jobs']) if isinstance(n, ast.Call)]
        self.assertTrue(any(ast.unparse(n.args[0]) == 'sources.maintain' for n in jobs if n.args))
        warmup = [ast.unparse(n.func) for n in ast.walk(functions['_warm_up_style_model']) if isinstance(n, ast.Call)]
        self.assertIn('diversity._encode', warmup)
        self.assertFalse(any(ast.unparse(n.func) == 'src.step' for n in ast.walk(tree) if isinstance(n, ast.Call)))

if __name__ == '__main__':
    unittest.main()
