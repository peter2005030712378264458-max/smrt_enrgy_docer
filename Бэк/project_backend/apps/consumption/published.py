"""One consistent publication per consumption request."""
import re

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from rest_framework.exceptions import APIException


class DirectoryUnavailable(APIException):
    status_code = 503
    default_detail = 'Справочник недоступен. Проверьте подключение и публикацию профиля.'


def enabled():
    return settings.ENERGY_METADATA_MODE == 'published'


def alias():
    return settings.ENERGY_DIRECTORY_DB_ALIAS


def relation():
    schema = settings.ENERGY_DIRECTORY_SCHEMA
    if not re.fullmatch('[a-z][a-z0-9_]{0,62}', schema):
        raise DirectoryUnavailable()
    return f'"{schema}".published_directory'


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
        if not enabled() or not request.path.startswith('/api/consumption/'):
            return get_response(request)
        with transaction.atomic(using=alias()):
            with connections[alias()].cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            return get_response(request)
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
