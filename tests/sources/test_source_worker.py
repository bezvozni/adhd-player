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

    def test_worker_start_logs_how_long_the_database_preparation_kept_the_server_waiting(self):
        # The page gets no answer while the database is prepared (#89); the log says for how long.
        import sys
        import worker

        class Stop(Exception):
            pass
        calls = []
        readings = iter([90.0, 100.0, 102.5])

        def monotonic():
            calls.append('clock')
            return next(readings)
        with patch.object(worker, '_prepare_process', side_effect=lambda: calls.append('process')), \
                patch.object(worker.desktop, 'single_instance', return_value=object()), \
                patch.dict(sys.modules, {'updates': SimpleNamespace(watch=lambda: calls.append('updates'),
                                                               serving=lambda: calls.append('serving'))}), \
                patch.object(worker, '_prepare_database', side_effect=lambda: calls.append('database')), \
                patch.object(worker, '_start_background_jobs', side_effect=lambda started: calls.append(f'server {started}')), \
                patch.object(worker, '_keys_watch', side_effect=Stop), \
                patch.object(worker, 'time', SimpleNamespace(monotonic=monotonic)), \
                patch.object(music, 'log', side_effect=lambda *a: calls.append(' '.join(map(str, a)))):
            with self.assertRaises(Stop):
                worker.run()
        # The first reading is the process start, which the server gets for "worker up" (test_worker_start.py).
        # The update moments count from the server's start (updates.serving, #368).
        self.assertEqual(calls, ['clock', 'process', 'updates', 'clock', 'database', 'clock', 'server 90.0',
                                 'serving', 'worker: database prepared in 2.5 s before the server started'])

if __name__ == '__main__':
    unittest.main()
