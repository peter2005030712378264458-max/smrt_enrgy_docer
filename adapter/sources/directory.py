"""Build a deterministic directory before publishing a profile."""
from collections import Counter
import hashlib
import json

from . import provider
from .profile import CATALOG
from .records import identifier, projections


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def room_labels(rooms):
    numbers = Counter(r['number'] for r in rooms.values())
    candidates = {}
    for key, room in rooms.items():
        number = room['number']
        building = room.get('building')
        candidates[key] = f'{number} · {building}' if numbers[number] > 1 and building else number
    counts = Counter(candidates.values())
    labels = {key: r['number'] for key, r in rooms.items() if numbers[r['number']] == 1}
    used = set(labels.values())
    for key in sorted(rooms.keys() - labels.keys()):
        label = candidates[key]
        if counts[label] > 1 or label in used:
            label += f' [{key}]'
        while label in used:
            label += f' [{key}]'
        labels[key] = label
        used.add(label)
    return labels


def assemble(profile, read):
    sets = profile['datasets']
    tables = {}
    seen = {}
    for entity in CATALOG.keys() - {'links'}:
        table = tables[entity] = {}
        if entity not in sets:
            continue
        for row in read(sets[entity]):
            key = identifier(row.get('id'), seen.setdefault(entity, {}))
            required = CATALOG[entity][0].split()
            for field in required:
                identifier(row.get(field))
            item = {k: identifier(v) for k, v in row.items() if v is not None and str(v).strip()}
            if table.setdefault(key, item) != item:
                raise ValueError(f'{entity}: конфликт ID')
    devices = tables['devices']
    if not devices or len({d['name'] for d in devices.values()}) != len(devices):
        raise ValueError('Справочник пуст или имена неоднозначны')

    def ref(entity, key):
        if key is None:
            return {}
        key = identifier(key)
        if key not in tables[entity]:
            raise ValueError(f'{entity}: ссылка на отсутствующую запись')
        return tables[entity][key]

    rooms = {}
    for key, r in tables['rooms'].items():
        rooms[key] = dict(id=key, number=r['number'], floor=r.get('floor'), description=r.get('description'),
                          building=ref('buildings', r.get('building')).get('name'),
                          unit=ref('units', r.get('unit')).get('name'))
    for key, label in room_labels(rooms).items():
        rooms[key]['room'] = label
    for b in tables['breakers'].values():
        ref('feeders', b['feeder'])
    links = set()
    if 'links' in sets:
        for link in read(sets['links']):
            room = identifier(link['room'])
            ref('rooms', room)
            via = next(k for k in ('device', 'breaker', 'feeder') if k in link)
            key = identifier(link[via])
            item = ref(via+'s', key)
            if via == 'device':
                owners = [key]
            else:
                feeder = item['feeder'] if via == 'breaker' else key
                owners = [k for k, d in devices.items() if d.get('feeder') == feeder]
                if not owners:
                    raise ValueError('Линия связи не назначена устройству')
            for owner in owners:
                links.add((owner, room, item['name'] if via == 'breaker' else ''))
    output = []
    for key, d in sorted(devices.items()):
        model = ref('types', d['type'])['name'] if 'types' in sets else d['type']
        kind = profile.get('device_types', {}).get(model, model)
        feeder = ref('feeders', d.get('feeder'))
        if 'room' in d:
            ref('rooms', d['room'])
        output.append(dict(id=key, sensor_name=d['name'], kind=kind, device_type=model,
                           model_id=d['type'], model=model, room=rooms.get(d.get('room'), {}).get('room'),
                           installation=rooms.get(d.get('room')), feeder=feeder,
                           links=[dict(rooms[r], breaker=b or feeder.get('name') or d['name'])
                                  for owner, r, b in sorted(links) if owner == key]))
    return {'devices': output, 'entities': tables}


def directory(profile, registry):
    alias = profile.get('directory_connection') or profile['connection']
    source = provider(registry[alias])
    if any(v['kind'] != source.kind for k, v in profile['datasets'].items() if k in CATALOG):
        raise ValueError('Тип подключения справочника не совпадает с профилем')
    with projections(source) as read:
        return assemble(profile, read)


def published(controller, profile_id):
    row = controller.store.query('SELECT * FROM published_directory WHERE profile_id=%s AND current',
                                 (profile_id,), one=True)
    if not row:
        raise ValueError('Активируйте проверенную версию справочника')
    return row
