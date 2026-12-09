"""Online correction of retention forecasts from confirmed playback occurrences."""
import json
import math


def ensure(con):
    con.execute("""create table if not exists bet_forecast(
        queue_id integer primary key, videoId text not null, bet real,
        arms text not null, reward real)""")
    con.execute("""create table if not exists bet_correction(
        arm text primary key, bias real not null)""")


def start(con, event, arms):
    """Caller has accepted this start; freeze precisely the bet shown by that player."""
    bet = event.get('bet_score')
    if type(bet) not in (float, int) or not math.isfinite(bet):
        bet = None
    source = con.execute('select source from pool where videoId=?', (event['videoId'],)).fetchone()
    keys = sorted(arms(dict(event, source=source[0] if source else '')))
    con.execute('insert or ignore into bet_forecast(queue_id,videoId,bet,arms) values(?,?,?,?)',
                (event['queue_id'], event['videoId'], bet, json.dumps(keys)))


def settle(con, event, reward):
    """Apply the signed error once. False means a known occurrence already settled."""
    identity = (event.get('queue_id'), event.get('videoId'))
    if con.execute("select 1 from plays where queue_id=? and videoId=? and outcome='unheard' limit 1",
                   identity).fetchone():
        return False  # An unheard occurrence has no musical outcome, including after a late callback.
    row = con.execute("""update bet_forecast set reward=? where queue_id=? and videoId=?
                         and reward is null returning bet,arms""", (reward, *identity)).fetchone()
    if row is None:
        return con.execute('select 1 from bet_forecast where queue_id=? and videoId=?', identity).fetchone() is None
    bet, keys = row
    if bet is None:
        return True
    # Take one eighth of the residual toward the heard outcome on the same [-1, 1] scale.
    step = (reward - max(-1., min(1., bet))) / 8
    if step:
        con.executemany("""insert into bet_correction(arm,bias) values(?,?)
            on conflict(arm) do update set bias=max(-1.,min(1.,bias+excluded.bias))""",
                        ((key, step) for key in json.loads(keys)))
    return True


def placed(con, event):
    row = con.execute('select bet from bet_forecast where queue_id=? and videoId=?',
                      (event.get('queue_id'), event.get('videoId'))).fetchone()
    return row[0] if row else event.get('bet_score')


def corrections(con, keys):
    result = {}
    keys = list(keys)
    for start in range(0, len(keys), 500):
        chunk = keys[start:start + 500]
        slots = ','.join('?' for _ in chunk)
        result.update(con.execute(f'select arm,bias from bet_correction where arm in ({slots})', chunk))
    return result
