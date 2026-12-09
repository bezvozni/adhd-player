"""Conservative cross-provider metadata checks; never proof of acoustic identity."""
import json
import math
import re


def normal(value):
    return ' '.join(re.findall(r'\w+', str(value or '').casefold()))


def duration(row):
    for key, scale in (('duration_s', 1), ('duration_seconds', 1), ('duration_ms', .001), ('full_duration', .001), ('lengthSeconds', 1)):
        try:
            value = float(row.get(key, 0)) * scale
        except (ValueError, TypeError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    value = row.get('duration')
    if isinstance(value, str) and re.fullmatch(r'\d+(?::[0-5]\d){1,2}', value):
        result = 0
        for part in value.split(':'):
            result = result * 60 + int(part)
        return result or None
    if row.get('user') and type(value) in (int, float) and math.isfinite(value) and value > 0:
        return value / 1000
    return None


def artists(row):
    values = row.get('artists')
    if isinstance(values, list):
        return {normal(x.get('name')) for x in values if isinstance(x, dict) and x.get('name')}
    if not values:
        values = (row.get('publisher_metadata') or {}).get('artist') or (row.get('user') or {}).get('username')
    return {normal(x) for x in str(values or '').split(',') if normal(x)}


def isrc(row):
    value = row.get('isrc') or (row.get('external_ids') or {}).get('isrc') or (row.get('publisher_metadata') or {}).get('isrc')
    value = re.sub(r'[-\s]', '', str(value or '')).upper()
    return value if re.fullmatch(r'[A-Z]{2}[A-Z0-9]{3}\d{7}', value) else None


def compatible(origin, candidate):
    title = normal(origin.get('title') or origin.get('name'))
    if not title or title != normal(candidate.get('title') or candidate.get('name')):
        return False
    credits = artists(origin)
    if not credits or credits != artists(candidate):
        return False
    left_code, right_code = isrc(origin), isrc(candidate)
    if left_code and right_code and left_code != right_code:
        return False
    left, right = duration(origin), duration(candidate)
    if left is not None and right is not None:
        if abs(left - right) > max(2., .01 * left):
            return False
        return True
    return bool(left_code and left_code == right_code)


def enrich(con, row):
    """Reuse raw provider observations; never borrow the counterpart's facts."""
    import catalog
    identity = row.get('videoId') or row.get('id')
    if not identity or not con.execute("select 1 from sqlite_master where name='catalog_observation'").fetchone():
        return dict(row)
    platform, external = catalog.player_identity(identity)
    observations = con.execute("""select o.metadata_json from catalog_entity e join catalog_observation o on o.entity_id=e.id
        where e.platform=? and e.kind='track' and e.external_id=? order by o.last_seen desc,o.id desc limit 8""", (platform, external)).fetchall()
    result = dict(row)
    for (raw,) in observations:
        data = json.loads(raw)
        if duration(result) is None and duration(data) is not None:
            result['duration_s'] = duration(data)
        if not isrc(result) and isrc(data):
            result['isrc'] = isrc(data)
    return result
