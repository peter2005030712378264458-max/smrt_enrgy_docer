"""Bounded projections shared by directory, ingestion and report readers."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from bson import Decimal128, ObjectId
from psycopg import sql

from ..model import table_parts
from ..mapping import column_types


def identifier(value, seen=None):
    if isinstance(value, bool) or not isinstance(value, (str, int, ObjectId)) or not str(value).strip():
        raise ValueError('Пустой или недопустимый ключ')
    key = str(value)
    if seen is not None:
        kind = 'int' if isinstance(value, int) else type(value).__name__
        if seen.setdefault(key, kind) != kind:
            raise ValueError('Коллизия типов идентификаторов')
    return key


def timestamp(value, fmt, zone):
    try:
        if fmt == 'iso' and isinstance(value, str) and len(value) >= 16:
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        elif fmt in ('seconds', 'milliseconds') and isinstance(value, int) and not isinstance(value, bool):
            value = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(**{fmt: value})
        elif fmt != 'date' or not isinstance(value, datetime):
            raise ValueError()
        if value.tzinfo is None:
            value = value.replace(tzinfo=ZoneInfo(zone))
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError, TypeError):
        raise ValueError('Нет корректного времени измерения') from None


def number(value):
    if value is None:
        return None
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError('Ожидается числовое измерение')
    result = Decimal(str(value))
    return result if result.is_finite() else None


def lookup(obj, path):
    for key in path.split('.'):
        if obj is None:
            return None
        if not isinstance(obj, dict):
            raise ValueError('Неверная вложенность поля')
        obj = obj.get(key)
    return obj


def expand(doc, spec):
    items = lookup(doc, spec['array']) if 'array' in spec else [{}]
    if not isinstance(items, list):
        raise ValueError('Ожидается массив объектов')
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Неверная форма элемента массива')
        yield {field: lookup(item if path.startswith('item.') else doc, path.split('.', 1)[1])
               for field, path in spec['fields'].items()}


@contextmanager
def projections(source):
    if source.kind == 'postgresql':
        with source.reader(120) as conn, conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')

            def rows(spec):
                types = column_types(conn, {'source_table': spec['object']})
                fields = spec['fields']
                expressions = []
                for key, name in fields.items():
                    if name not in types and key not in ('ts', 'sensor_name') and 'time' in spec:
                        expr = sql.SQL('NULL')
                    else:
                        if name not in types:
                            raise ValueError(f'Нет доступа к полю {key}')
                        expr = sql.Identifier(name)
                    expressions.append(sql.SQL('{} AS {}').format(expr, sql.Identifier(key)))
                query = sql.SQL('SELECT {} FROM {}').format(sql.SQL(',').join(expressions),
                                                            sql.Identifier(*table_parts(spec['object'])))
                with conn.cursor(name='projection') as cursor:
                    cursor.execute(query)
                    yield from cursor

            yield rows
    else:
        with source.snapshot() as (db, session):
            names = set(db.list_collection_names(filter={'type': 'collection'}))

            def rows(spec):
                if spec['object'] not in names:
                    raise ValueError('Коллекция недоступна')
                projection = {'_id': 0}
                for path in spec['fields'].values():
                    if path.startswith('root.'):
                        projection[path.split('.')[1]] = 1
                if 'array' in spec:
                    projection[spec['array'].split('.')[0]] = 1
                with db[spec['object']].find({}, projection, session=session, batch_size=256) as cursor:
                    for doc in cursor:
                        yield from expand(doc, spec)

            yield rows
