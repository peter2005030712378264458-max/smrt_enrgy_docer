"""Explicit one-meter maintenance. Never called by preview or the scheduler."""
import argparse
from datetime import date, datetime, time, timedelta
import os
from time import monotonic

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .model import HOURLY_COLUMNS, SUPPORT_COLUMNS, build_rows, fill_missing_hours
from .notification_data import ZONE, electrical_meters, profile_settings, source_hours
from .queries import table
from .runner import fingerprint, target_lock
from .service import Controller, connections
from .store import Store


def complete_day(settings, meter, day, *, apply=False):
    if settings.timezone != 'Europe/Moscow' or day >= datetime.now(ZONE).date():
        raise ValueError('Укажите завершённые московские сутки')
    begin = datetime.combine(day, time.min, ZONE)
    end = begin + timedelta(days=1)
    stats = source_hours(settings, [meter], begin, end, deadline=monotonic()+600, energy_only=False)
    mapping = settings.profile.get('sensor_map', {})
    for row in stats:
        row['sensor_name'] = mapping.get(row['sensor_name'], row['sensor_name'])
        if row['sensor_name'] != meter:
            raise ValueError('Неоднозначное соответствие прибора')
    stats = fill_missing_hours(stats, {meter}, begin, end)
    hourly, _ = build_rows(stats, settings)
    signature = fingerprint(settings)
    relation = table(settings.hourly_table)
    with psycopg.connect(settings.target_dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as conn:
        with target_lock(conn, settings), conn.transaction():
            conn.execute("SET LOCAL lock_timeout='3s'")
            conn.execute("SET LOCAL statement_timeout='15s'")
            rows = conn.execute(sql.SQL("""
                SELECT * FROM {} WHERE sensor_name=%s AND bucket_start >= %s AND bucket_start < %s
                ORDER BY bucket_start {}
            """).format(relation, sql.SQL('FOR UPDATE' if apply else '')), (meter, begin, end)).fetchall()
            if len(rows) != 24:
                raise ValueError('В витрине нужны все 24 часа')
            changes = []
            for old, new, stat in zip(rows, hourly, stats, strict=True):
                if any(old[key] != new[key] for key in HOURLY_COLUMNS):
                    raise ValueError('Данные источника и витрины различаются, запись отменена')
                values = (stat.get('power_seconds_count') or 0, stat.get('power_seconds_sum'), signature)
                existing = tuple(old[key] for key in SUPPORT_COLUMNS)
                if existing == values:
                    continue
                if any(item is not None for item in existing):
                    raise ValueError('Уже есть другое покрытие, запись отменена')
                changes.append((*values, meter, old['bucket_start']))
            if apply and changes:
                with conn.cursor() as cur:
                    cur.executemany(sql.SQL("""
                        UPDATE {} SET power_seconds_count=%s, power_seconds_sum=%s, coverage_profile=%s
                        WHERE sensor_name=%s AND bucket_start=%s
                          AND power_seconds_count IS NULL AND power_seconds_sum IS NULL AND coverage_profile IS NULL
                    """).format(relation), changes)
                    if cur.rowcount != len(changes):
                        raise ValueError('Состав витрины изменился, запись отменена')
    return len(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--meter', required=True)
    parser.add_argument('--day', type=date.fromisoformat, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    controller = Controller(Store(os.getenv('ENERGY_ADAPTER_CONTROL_DSN') or
                                  os.environ['ENERGY_AGG_TARGET_DSN']), connections())
    settings, _ = profile_settings(controller)
    if args.meter not in {r['sensor_name'] for r in electrical_meters(controller, settings)}:
        parser.error('Нет такого электросчётчика')
    count = complete_day(settings, args.meter, args.day, apply=args.apply)
    print(args.day, 'Заполнено часов' if args.apply else 'Можно заполнить часов', count)


if __name__ == '__main__':
    main()
