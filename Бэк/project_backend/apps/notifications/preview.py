from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .curve import evaluate_curve, history_bounds, normalize_rule
from .hourly import load_hours, load_live_hours

from .quality_data import quality_hours


ZONE = ZoneInfo('Europe/Moscow')


# Готовим данные и запускаем расчёт для показа на странице, без писем и записи отчёта.
def preview_curve(day, rule, threshold, now=None):
    now = (now or datetime.now(ZONE)).astimezone(ZONE)
    rule = normalize_rule(rule)
    # За сутки проверяем только прошлые дни; оперативно — только сегодняшний.
    if day > now.date():
        raise ValueError('Будущие дни нельзя проверять')
    if rule['mode']=='daily' and day >= now.date():
        raise ValueError('Выберите завершённые сутки или режим проверки в течение дня')
    if rule['mode']=='live' and day != now.date():
        raise ValueError('Оперативный режим проверяет текущий день')
    # В режиме доступных измерений нужны энергия и точное покрытие времени из источника.
    if rule['data_mode']=='available':
        hours,as_of=quality_hours(day,rule,now)
        # В текущем дне берём только завершённые часы.
        closed=now.hour if rule['mode']=='live' else 24
        result=evaluate_curve(day,hours,rule,threshold,closed)
        result.update(as_of=as_of,threshold_percent=str(threshold))
        return result
    # Прежний строгий режим читает исторические значения из часовых агрегатов.
    begin, finish = history_bounds(day, rule)
    hours = load_hours(begin,finish) if begin < finish else {}
    source = {}
    if rule['mode']=='live':
        # Сегодняшние завершённые часы читаем отдельно через адаптер.
        current, source = load_live_hours()
        if day not in current or source['closed_hours'] != now.hour:
            raise ValueError('Изменилась граница часа. Повторите проверку')
        hours.update(current)
        closed = source['closed_hours']
    else:
        hours.update(load_hours(day,day+timedelta(days=1)))
        closed = 24
    # Математика общая для предварительного показа и фоновых проверок.
    result = evaluate_curve(day,hours,rule,threshold,closed)
    result['as_of'] = source.get('as_of',now.isoformat())
    result['threshold_percent'] = str(threshold)
    return result
