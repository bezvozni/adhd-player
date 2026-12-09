"""Local evidence for offering a later passage in the same recording."""
import json
import collections
import math
import re


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def source_markers(info, duration):
    marks = []
    for chapter in info.get('chapters') or []:
        if not isinstance(chapter, dict):
            continue
        at = chapter.get('start_time')
        if _number(at) and 0 <= at < duration and re.search(r'\b(chorus|refrain|припев|приспів)\b', str(chapter.get('title')), re.I):
            if not re.search(r'\b(pre|post)[ -]?(chorus|refrain)\b', str(chapter.get('title')), re.I):
                marks.append(dict(offset=at, kind='marked_chorus', strength=.92))
    heat = [b for b in info.get('heatmap') or [] if isinstance(b, dict) and
            _number(b.get('start_time')) and 0 < b['start_time'] < duration-6 and _number(b.get('value'))]
    for bucket in sorted(heat, key=lambda b: -b['value']):
        if bucket['value'] < .8 or any(m['kind']=='replay_peak' and abs(m['offset']-bucket['start_time'])<10 for m in marks):
            continue
        marks.append(dict(offset=bucket['start_time'], kind='replay_peak', strength=min(1., bucket['value'])))
        if sum(m['kind']=='replay_peak' for m in marks)>=3:
            break
    return marks


def lyric_markers(lrc):
    """Find distinctive lines in time-aligned lyrics. Store no lyric text."""
    rows = []
    for line in lrc.splitlines():
        stamps = re.findall(r'\[(\d+):(\d{2}(?:\.\d+)?)\]', line)
        words = set(re.findall(r'[^\W\d_]{3,}', re.sub(r'\[[^]]*\]', ' ', line).casefold()))
        if len(words)>=4:
            for minutes, seconds in stamps:
                rows.append((60*int(minutes)+float(seconds), words))
    if len(rows)<5:
        return []
    freq=collections.Counter(word for _,words in rows for word in words)
    ranked=sorted(rows,key=lambda row: -sum(math.log((1+len(rows))/freq[w]) for w in row[1])/math.sqrt(len(row[1])))
    result=[]
    for offset, _ in ranked:
        if offset>=6 and all(abs(m['offset']-offset)>10 for m in result):
            result.append(dict(offset=offset,kind='lyric_candidate',strength=.56))
            if len(result)==2:
                break
    return result


def ensure(con):
    con.execute('create table if not exists section_index(videoId text primary key, audio_key text not null)')
    con.execute('''create table if not exists track_section(audio_key text, ms integer, kind text, strength real,
                primary key(audio_key,ms,kind)) without rowid''')
    con.execute('''create table if not exists section_listen(queue_id integer primary key, videoId text,
                ms integer, heard real)''')


def save(con, vid, key, markers):
    if not key:
        return
    ensure(con)
    con.execute('insert or replace into section_index values(?,?)', (vid,key))
    con.executemany('insert or replace into track_section values(?,?,?,?)', [
        (key, round(m['offset']*1000), m['kind'], max(0., min(1., m['strength']))) for m in markers
        if _number(m.get('offset')) and m['offset']>=0 and _number(m.get('strength'))])


def for_tracks(con, ids, guest=False):
    import intro
    ids=list(dict.fromkeys(ids))
    result=collections.defaultdict(list)
    if not ids:
        return result
    slots=json.dumps(ids)  # one JSON parameter: any number of tracks (SQLite allows ~32k '?' at most)
    tables={r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    rows=[]
    if {'intro_track','intro_moment'} <= tables:
        rows.extend(con.execute(f'''select t.videoId,m.offset_ms,'sound_change',m.prominence
            from intro_track t join intro_moment m using(audio_key)
            where t.videoId in (select value from json_each(?)) and m.version=?''', (slots,intro.VERSION)))
    if {'section_index','track_section'} <= tables:
        rows.extend(con.execute(f'''select t.videoId,s.ms,s.kind,s.strength from section_index t
            join track_section s using(audio_key) where t.videoId in (select value from json_each(?))''', (slots,)))
    listens={}
    if not guest and 'section_listen' in tables:
        listens={(v,ms):(n,held) for v,ms,n,held in con.execute(f'''select videoId,ms,count(*),sum(heard>=5)
            from section_listen where videoId in (select value from json_each(?)) group by videoId,ms''', (slots,))}
    for vid,ms,kind,strength in sorted(rows,key=lambda row:-row[3]):
        mark=dict(offset=ms/1000,kind=kind,strength=strength)
        if (vid,ms) in listens:
            mark['tries'],mark['held']=listens[vid,ms]
        result[vid].append(mark)
    return result


def observe(con, event):
    offset=event.get('chance_offset')
    qid,vid=event.get('queue_id'),event.get('videoId')
    if not _number(offset) or type(qid) is not int or not vid or event.get('kind') not in ('early','alt_x','end'):
        return
    if not any(abs(m['offset']-offset)<.01 for m in for_tracks(con,[vid],guest=True)[vid]):
        return
    ranges=event.get('played') or []
    heard=max((max(0,b-max(a,offset)) for item in ranges if isinstance(item,list) and len(item)==2
               for a,b in [item] if _number(a) and _number(b) and a-.25 <= offset <= b+.25),default=0)
    ensure(con)
    con.execute('insert or ignore into section_listen values(?,?,?,?)',(qid,vid,round(offset*1000),min(60,heard)))
