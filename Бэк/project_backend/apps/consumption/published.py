"""One consistent publication per consumption request."""
import re
from contextvars import ContextVar

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from rest_framework.exceptions import APIException


class DirectoryUnavailable(APIException):
    status_code = 503
    default_detail = 'Справочник недоступен. Проверьте подключение и публикацию профиля.'


_mapped = ContextVar('mapped_directory', default=None)


def enabled():
    if settings.ENERGY_METADATA_MODE != 'profile':
        return settings.ENERGY_METADATA_MODE == 'published'
    choice = _mapped.get()
    if choice is None:
        raise DirectoryUnavailable()
    return choice


def alias():
    return settings.ENERGY_DIRECTORY_DB_ALIAS


def _schema():
    schema = settings.ENERGY_DIRECTORY_SCHEMA
    if not re.fullmatch('[a-z][a-z0-9_]{0,62}', schema):
        raise DirectoryUnavailable()
    return f'"{schema}"'


def relation():
    return f'{_schema()}.published_directory'


def require_snapshot():
    try:
        with connections[alias()].cursor() as cursor:
            cursor.execute(f'SELECT version FROM {relation()}')
            if not cursor.fetchone():
                raise DirectoryUnavailable()
    except DatabaseError as exc:
        raise DirectoryUnavailable() from exc


def directory_middleware(get_response):
    def handle(request):
        if settings.ENERGY_METADATA_MODE == 'direct' or not request.path.startswith('/api/consumption/'):
            return get_response(request)
        with transaction.atomic(using=alias()):
            try:
                with connections[alias()].cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                    mapped = True
                    if settings.ENERGY_METADATA_MODE == 'profile':
                        # The active profile and its publication must come from the same snapshot.
                        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {_schema()}.profiles "
                                       "WHERE active AND document ? 'datasets')")
                        mapped = cursor.fetchone()[0]
            except (DatabaseError, DirectoryUnavailable):
                from django.http import JsonResponse
                return JsonResponse({'detail': DirectoryUnavailable.default_detail}, status=503)
            token = _mapped.set(mapped)
            try:
                return get_response(request)
            finally:
                _mapped.reset(token)
    return handle


def metadata():
    return f"""
        sensor_metadata AS (
            SELECT d->>'sensor_name' AS data_name, d->>'id' AS sensor_id,
                d->'installation'->>'id' AS sensor_room_id, d->>'room' AS meter_room,
                d->'installation'->>'description' AS meter_room_description,
                d->'feeder'->>'name' AS feeder_name,
                COALESCE(d->'feeder'->>'id', d->'links'->0->>'id') AS feeder_id,
                d->'links' AS links
            FROM {relation()} v CROSS JOIN LATERAL jsonb_array_elements(v.payload->'devices') d
            WHERE d->>'kind'='electricity'
        ),
        consumer_links AS (
            SELECT sm.data_name, sm.feeder_name, link->>'breaker' AS breaker,
                link->>'id' AS consumer_room_id, link->>'room' AS room,
                link->>'floor' AS floor, link->>'building' AS building,
                link->>'description' AS room_description, link->>'unit' AS org_structure
            FROM sensor_metadata sm CROSS JOIN LATERAL jsonb_array_elements(sm.links) link
        ),
    """
