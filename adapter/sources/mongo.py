"""MongoDB reader. Never pass user-supplied query documents to the driver."""
from contextlib import contextmanager
import re

from pymongo import MongoClient, timeout
from pymongo.errors import ConnectionFailure, PyMongoError


class SourceUnavailable(ValueError):
    """Transient driver failure with no connection details."""


def collection_name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[\w-]+(?:\.[\w-]+)*', name) or name.startswith('system.'):
        raise ValueError('Недопустимое имя коллекции')
    return name


def describe(documents):
    types, counts = {}, {}
    size = 0

    def visit(obj, prefix, seen, depth):
        if depth > 12:
            return
        for key, value in obj.items():
            if not re.fullmatch(r'[\w-]+', key):
                continue
            path = prefix + key
            types.setdefault(path, set()).add(type(value).__name__)
            if len(types) > 512:
                raise ValueError('Слишком много полей для обследования')
            seen.add(path)
            if isinstance(value, dict):
                visit(value, path + '.', seen, depth + 1)
            elif isinstance(value, list):
                for item in value[:50]:
                    if isinstance(item, dict):
                        visit(item, path + '[].', seen, depth + 1)

    for doc in documents:
        seen = set()
        visit(doc, '', seen, 0)
        size += 1
        for path in seen:
            counts[path] = counts.get(path, 0) + 1
    columns = [dict(name=p, type=' | '.join(sorted(types[p])), readable=True,
                    present=counts[p], missing=size-counts[p]) for p in sorted(types)]
    return dict(columns=columns, sample=[], suggestions={}, warnings=[], sample_size=size,
                notice='До 100 документов, 50 элементов массива и 12 уровней. Подтвердите пути и типы.')


class MongoDB:
    kind = 'mongodb'

    def __init__(self, entry, *, tls=True, timeout_ms=5000):
        self._entry = entry
        self._tls = tls
        self._timeout = timeout_ms

    @contextmanager
    def database(self):
        e = self._entry
        try:
            with MongoClient(host=e['host'], port=e['port'], username=e['user'],
                             password=e['password'], authSource=e['database'], tls=self._tls,
                             directConnection=True, serverSelectionTimeoutMS=self._timeout,
                             connectTimeoutMS=self._timeout, socketTimeoutMS=self._timeout,
                             tz_aware=True) as client:
                yield client[e['database']]
        except ConnectionFailure:
            raise SourceUnavailable('Потеряно подключение к MongoDB') from None
        except PyMongoError:
            raise ValueError('Ошибка чтения MongoDB. Проверьте доступ, TLS и поддержку снимков') from None

    @contextmanager
    def snapshot(self):
        with self.database() as db:
            hello = db.client.admin.command('hello')
            if not (hello.get('setName') or hello.get('msg') == 'isdbgrid') or hello.get('maxWireVersion', 0) < 13:
                raise ValueError('Требуется MongoDB со снимками и набором реплик или mongos')
            with db.client.start_session(snapshot=True) as session:
                yield db, session

    def probe(self):
        with timeout(self._timeout / 1000), self.snapshot() as (db, session):
            names = db.list_collection_names(filter={'type': 'collection'})
            if not names:
                raise ValueError('Нет доступных коллекций для проверки чтения')
            db[names[0]].find_one({}, {'_id': 1}, session=session)

    def objects(self):
        with timeout(10), self.database() as db:
            names = db.list_collection_names(filter={'type': 'collection'})
            return [{'name': name} for name in sorted(names) if not name.startswith('system.')][:500]

    def inspect(self, name):
        collection_name(name)
        with timeout(15), self.snapshot() as (db, session):
            if name not in db.list_collection_names(filter={'type': 'collection'}):
                raise ValueError('Коллекция недоступна')
            with db[name].find({}, session=session, limit=100, batch_size=10) as cursor:
                return dict(describe(cursor), source_table=name, kind=self.kind)
