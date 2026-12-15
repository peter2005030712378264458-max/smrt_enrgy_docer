"""Declarative source format 2. Legacy documents are validated separately."""
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..mapping import FIELDS
from ..model import table_parts

ENV_FIELDS = {
    'climate': ('co2', 'humidity', 'light', 'motion', 'temperature'),
    'meteo': ('baropressure', 'dewpoint', 'humidity', 'temperature', 'winddirection', 'windspeed'),
}
MEASUREMENTS = {'electricity': FIELDS[2:], **ENV_FIELDS}
# Required fields, optional fields
CATALOG = {
    'devices': ('id name type', 'room feeder'),
    'rooms': ('id number', 'floor building unit description'),
    'buildings': ('id name', ''),
    'units': ('id name', ''),
    'types': ('id name', ''),
    'feeders': ('id name', 'description'),
    'breakers': ('id name feeder', ''),
    'links': ('room', 'device feeder breaker'),
}
PATH = re.compile(r'[\w-]+(?:\.[\w-]+){0,11}')


def validate_sets(value):
    sets = value.get('datasets')
    if value.get('version') != 2 or not isinstance(sets, dict) or not {'electricity', 'devices'} <= sets.keys():
        raise ValueError('Профиль версии 2 требует electricity и devices')
    try:
        ZoneInfo(value['source_timezone'])
    except (KeyError, TypeError, ZoneInfoNotFoundError):
        raise ValueError('Укажите часовой пояс источника') from None
    kinds = value.get('device_types', {})
    if not isinstance(kinds, dict) or any(not k or v not in MEASUREMENTS for k, v in kinds.items()):
        raise ValueError('Некорректные типы приборов')
    for key, spec in sets.items():
        if key not in CATALOG and key not in MEASUREMENTS:
            raise ValueError('Неизвестный набор данных')
        options = {'kind', 'object', 'fields', 'array'}
        if key in MEASUREMENTS:
            options.add('time')
        if not isinstance(spec, dict) or set(spec) - options:
            raise ValueError(f'{key}: неизвестные настройки набора')
        obj, fields = spec.get('object'), spec.get('fields')
        if not isinstance(fields, dict) or not isinstance(obj, str):
            raise ValueError(f'{key}: укажите объект и поля')
        if key in MEASUREMENTS:
            required = {'ts', 'sensor_name'}
            allowed = required.union(MEASUREMENTS[key])
            if spec.get('time') not in ('date', 'iso', 'seconds', 'milliseconds'):
                raise ValueError(f'{key}.ts: укажите формат времени')
        else:
            req, extra = CATALOG[key]
            required = set(req.split())
            allowed = required.union(extra.split())
        if key == 'links' and len(set(fields) & {'device', 'feeder', 'breaker'}) != 1:
            raise ValueError('links: выберите один ключ связи с помещением')
        if not required <= fields.keys() or set(fields) - allowed:
            raise ValueError(f'{key}: проверьте поля {sorted((required-set(fields)) | (set(fields)-allowed))}')
        if spec.get('kind') == 'postgresql':
            table_parts(obj)
            if 'array' in spec:
                raise ValueError(f'{key}: массив возможен только в MongoDB')
        elif spec.get('kind') == 'mongodb':
            from .mongo import collection_name
            collection_name(obj)
            if 'array' in spec and not (isinstance(spec['array'], str) and PATH.fullmatch(spec['array'])):
                raise ValueError(f'{key}: укажите один путь к массиву')
        else:
            raise ValueError(f'{key}: неизвестная СУБД')
        for field, path in fields.items():
            if not isinstance(path, str) or not path or '\x00' in path:
                raise ValueError(f'{key}.{field}: некорректное поле')
            if spec['kind'] == 'mongodb':
                prefix, _, tail = path.partition('.')
                if prefix not in ('root', 'item') or not PATH.fullmatch(tail) or (prefix == 'item' and 'array' not in spec):
                    raise ValueError(f'{key}.{field}: некорректный путь')
        if key in MEASUREMENTS and len(set(fields.values())) != len(fields):
            raise ValueError(f'{key}: неоднозначное назначение показаний')
    if not isinstance(value.get('connection'), str) or not value['connection']:
        raise ValueError('Нужно подключение')
    # Internal names only. Source paths never enter the aggregation SQL.
    value['source_table'] = 'pg_temp.source_readings'
    value['columns'] = {field: field for field in sets['electricity']['fields']}
    return value
