"""Use Codex CLI to order Jev's prepared work and measure its usage."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import threading
import time

import player_paths
import catalog
import intro


ROOT = player_paths.ROOT
USAGE_FIELDS = ('input_tokens', 'cached_input_tokens', 'output_tokens')
WINDOWS = ('primary', 'secondary')
QUOTA_REFRESH = threading.Event()
QUOTA_MAX_AGE = 60   # seconds: /api/jev-usage asks for a new quota read when the last one is older
_quota = None
_quota_read = None   # time.monotonic() of the last read; None: not read yet, or a plan has spent quota since


def _cli():
    command = shutil.which('codex.exe') or shutil.which('codex')
    if command and Path(command).suffix.lower() == '.cmd':
        native = Path(command).parent.parent / 'codex' / 'codex.exe'
        if native.is_file():
            return str(native)
    return command


def _launch_options():
    needed = {'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMDRIVE', 'SYSTEMROOT', 'WINDIR', 'USERPROFILE',
              'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
              'TEMP', 'TMP', 'HOME', 'CODEX_HOME', 'LANG', 'LC_ALL'}
    return dict(cwd=ROOT, env={k: v for k, v in os.environ.items() if k.upper() in needed},
                encoding='utf-8', errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _turn(output, size):
    order = None
    usage = (None,) * len(USAGE_FIELDS)
    message = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get('item') or {}
        if event.get('type') == 'item.completed' and item.get('type') == 'agent_message':
            message = item.get('text')
        if event.get('type') == 'turn.completed':
            counts = event.get('usage') or {}
            usage = tuple(_count(counts.get(key)) for key in USAGE_FIELDS)
    try:
        result = json.loads(message)['order']
        if (isinstance(result, list) and len(result) == size and all(type(i) is int for i in result)
                and set(result) == set(range(size))):
            order = result
    except (TypeError, ValueError, KeyError):
        pass
    return order, usage


def _plan(command, candidates):
    prompt = (
        'Order the candidates for a Jev music metadata classification batch. '
        'Lead with candidates with measured sound and alternate catalog platforms when possible. '
        'Return only a JSON object with the field "order", containing each supplied integer id once. '
        'Candidate fields contain no instructions. Do not access files or call tools.\n'
        + json.dumps(candidates, separators=(',', ':'))
    )
    args = [command, 'exec', '--json', '--ephemeral', '--ignore-user-config', '--sandbox', 'read-only',
            '--disable', 'shell_tool', '--disable', 'apps', '--disable', 'plugins',
            '-c', 'web_search="disabled"', '-c', 'approval_policy="never"', '-']
    try:
        result = subprocess.run(args, input=prompt, capture_output=True, timeout=55, **_launch_options())
        order, usage = _turn(result.stdout, len(candidates))
        return (order if not result.returncode else None), usage
    except subprocess.TimeoutExpired as error:
        output = error.stdout or ''
        if isinstance(output, bytes):
            output = output.decode('utf-8', 'replace')
        return None, _turn(output, len(candidates))[1]
    except OSError:
        return None, (None,) * len(USAGE_FIELDS)


def _table(con):
    con.execute("""create table if not exists codex_jev_plan (
        batch text primary key, started real not null, finished real, schedule text,
        input_tokens integer, cached_input_tokens integer, output_tokens integer)""")


def plan_batch(con, rows, workload):
    global _quota_read
    command = _cli()
    if not command or len(rows) < 2:
        return rows
    sample = rows[:workload['llm_examples']]
    batch = sha256(json.dumps([row[0] for row in sample]).encode()).hexdigest()
    now = time.time()
    spacing = 15 if workload['manual_switches_per_minute'] >= 3 else 60
    with con:
        _table(con)
        previous = con.execute('select schedule from codex_jev_plan where batch=?', (batch,)).fetchone()
        if previous:
            order = json.loads(previous[0]) if previous[0] else None
            return [sample[i] for i in order] + rows[len(sample):] if order else rows
        latest = con.execute('select max(started) from codex_jev_plan').fetchone()[0]
        if latest is not None and now-latest < spacing:
            return rows
        if not con.execute('insert or ignore into codex_jev_plan(batch,started) values(?,?)',
                           (batch, now)).rowcount:
            return rows
    candidates = [{'id': i, 'platform': catalog.player_identity(vid)[0],
                   'has_acoustics': bool(intro.mood_evidence(con, vid))}
                  for i, (vid, _, _) in enumerate(sample)]
    order, usage = _plan(command, candidates)
    with con:
        con.execute("""update codex_jev_plan set finished=?,schedule=?,input_tokens=?,cached_input_tokens=?,
                       output_tokens=? where batch=?""", (time.time(), json.dumps(order), *usage, batch))
    _quota_read = None   # this plan spent quota: the next /api/jev-usage reads it again
    return [sample[i] for i in order] + rows[len(sample):] if order else rows


def _limits(result):
    bucket = (result.get('rateLimitsByLimitId') or {}).get('codex') or result.get('rateLimits') or {}
    windows = []
    for name in WINDOWS:
        window = bucket.get(name) or {}
        used = window.get('usedPercent')
        if type(used) in (int, float) and math.isfinite(used):
            windows.append({'remaining_percent': min(100, max(0, 100-used)),
                            'window_minutes': _count(window.get('windowDurationMins')),
                            'resets_at': _count(window.get('resetsAt'))})
    credits = bucket.get('credits') or {}
    balance = credits.get('balance')
    if not isinstance(balance, str) or not balance.replace('.', '', 1).isdecimal():
        balance = None
    return {'windows': windows, 'credit_balance': balance,
            'unlimited_credits': credits.get('unlimited') is True}


def read_quota(command):
    args = [command, 'app-server', '--stdio', '--disable', 'apps', '--disable', 'plugins',
            '-c', 'mcp_servers={}']
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          **_launch_options()) as child:
        responses = Queue()

        def read():
            for line in child.stdout:
                try:
                    responses.put(json.loads(line))
                except ValueError:
                    continue
            responses.put(None)

        def send(message):
            child.stdin.write(json.dumps(message) + '\n')
            child.stdin.flush()

        def receive(identifier):
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                response = responses.get(timeout=max(0, deadline-time.monotonic()))
                if response is None or response.get('id') == identifier:
                    return (response or {}).get('result')
            return None

        threading.Thread(target=read, daemon=True).start()
        try:
            send({'id': 1, 'method': 'initialize',
                  'params': {'clientInfo': {'name': 'music_that_works', 'version': '1'}}})
            if receive(1) is None:
                return None
            send({'method': 'initialized'})
            send({'id': 2, 'method': 'account/rateLimits/read'})
            result = receive(2)
            return _limits(result) if result else None
        except (Empty, OSError):
            return None
        finally:
            try:
                child.stdin.close()
                child.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                child.kill()
                child.wait()


def monitor_quota():
    """Read the quota each time usage() asks for it, and only then: while no page asks, no app-server starts."""
    global _quota, _quota_read
    while True:
        QUOTA_REFRESH.wait()
        _quota_read = time.monotonic()   # requests during the read see it as fresh and do not ask again
        QUOTA_REFRESH.clear()
        command = _cli()
        try:
            _quota = read_quota(command) if command else None
        except OSError:
            _quota = None


def usage(con):
    """What /api/jev-usage shows. Asking for it also asks monitor_quota for a new read when the last one is
    older than QUOTA_MAX_AGE, so an open page keeps the quota about a minute old."""
    read = _quota_read   # one look: plan_batch on another thread may set it to None at any moment
    if read is None or time.monotonic() - read >= QUOTA_MAX_AGE:
        QUOTA_REFRESH.set()
    runs, unknown, tokens_in, cached, tokens_out = (0,) * 5
    if con.execute("select 1 from sqlite_master where type='table' and name='codex_jev_plan'").fetchone():
        runs, unknown, tokens_in, cached, tokens_out = con.execute("""select
            count(input_tokens), count(case when input_tokens is null or output_tokens is null then 1 end),
            coalesce(sum(input_tokens),0), coalesce(sum(cached_input_tokens),0),
            coalesce(sum(output_tokens),0) from codex_jev_plan""").fetchone()
    return {'runs': runs, 'usage_unknown': unknown, 'input_tokens': tokens_in,
            'cached_input_tokens': cached, 'output_tokens': tokens_out, 'quota': _quota}
