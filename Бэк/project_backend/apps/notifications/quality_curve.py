"""Available-energy comparison: exact time coverage, fixed per-hour meter subsets."""
from decimal import Decimal, localcontext
from .curve import history_bounds, same_group, fitted_value


WARNING = ('Сравнивается энергия по доступным данным. Покрытие времени может отличаться; '
           'часть отклонения может быть вызвана пропусками. Полная энергия не восстанавливается.')


# Извлекаем энергию и проверяем, достаточно ли времени покрыто показаниями.
def reading(value, minimum):
    if not isinstance(value,dict): return None
    try:
        energy = Decimal(str(value['energy']))
        seconds = Decimal(str(value['covered_seconds']))
    except (KeyError,ValueError,ArithmeticError): return None
    if not energy.is_finite() or not seconds.is_finite() or not 0 < seconds <= 3600:
        return None
    # 3600 секунд — 100%, поэтому деление на 36 переводит секунды в проценты.
    if seconds/36 < minimum: return None
    return energy, seconds/36


# Для каждого часа сравниваем только пригодные счётчики с теми же счётчиками в истории.
def evaluate_available(day,hours,rule,threshold,closed_hours):
    begin,end = history_bounds(day,rule)
    candidates = sorted((d for d in hours if begin <= d < end and same_group(d,day,rule['day_group'])), reverse=True)
    if rule['window_mode']=='last_n': candidates=candidates[:rule['history_days']]
    # Исходный выбор сохраняем: долю доступных считаем от него.
    selected=set(rule['meters'])
    minimum=Decimal(rule['min_time_percent'])
    minimum_group=Decimal(rule['min_meters_percent'])
    points,training=[],{d.isoformat():[] for d in candidates}
    with localcontext() as context:
        context.prec=50
        for hour in range(24):
            values=hours.get(day,{}).get(hour,{}) if hour<closed_hours else {}
            # Сначала отсеиваем счётчики с недостаточным покрытием часа.
            valid={m:r for m in selected if (r:=reading(values.get(m),minimum)) is not None}
            subset=set(valid)
            # Например, 9 пригодных из 10 выбранных — это 90%.
            proportion=Decimal(len(subset))*100/len(selected)
            usable=bool(subset) and proportion>=minimum_group and hour<closed_hours
            actual=sum((r[0] for r in valid.values()),Decimal(0)) if usable else None
            # Для показа берём известную энергию даже при провале порогов сравнения.
            displayed=[]
            for m in selected:
                r=reading(values.get(m),Decimal(0))
                if r is not None: displayed.append(r[0])
            display=sum(displayed,Decimal(0)) if displayed else None
            samples,examples=[],[]
            for previous in candidates:
                historic=hours[previous].get(hour,{})
                # В истории проверяем ровно текущий пригодный состав, не уменьшаем его ещё раз.
                old={m:reading(historic.get(m),minimum) for m in subset}
                # Нет хотя бы одного из этих приборов — этот исторический пример не подходит.
                accepted=usable and all(r is not None for r in old.values())
                value=sum((r[0] for r in old.values()),Decimal(0)) if accepted else None
                training[previous.isoformat()].append(value)
                if value is not None:
                    samples.append((previous,value))
                    examples.append({'day':previous.isoformat(),'energy_kwh':value,
                        'coverage_percent':{m:r[1] for m,r in old.items()}})
            expected,slope=None,None
            # По подходящим примерам считаем среднее, медиану или тренд этого часа.
            needed=max(rule['minimum_days'],2 if rule['method']=='linear' else 1)
            if len(samples)>=needed: expected,slope=fitted_value(samples,day,rule['method'])
            # Допустимая разница — больший из процентного и абсолютного порогов.
            tolerance=None if expected is None else max(abs(expected)*threshold/100,Decimal(rule['absolute_threshold']))
            anomaly=False;deviation=None
            if actual is not None and expected is not None:
                difference=actual-expected
                deviation=difference/abs(expected)*100 if expected else (Decimal(0) if actual==0 else None)
                # Модуль разницы учитывает и рост, и падение потребления.
                anomaly=abs(difference)>0 and abs(difference)>=tolerance
            # Причину исключения часа покажем в таблице рядом с графиком.
            reason=('Час ещё не завершён' if hour>=closed_hours else
                    'Нет счётчиков с достаточным покрытием времени' if not subset else
                    'Недостаточная доля пригодных счётчиков группы' if not usable else
                    'Недостаточно сопоставимой истории тех же счётчиков' if expected is None else '')
            # Одна запись — одна точка графика плюс состав и покрытие счётчиков.
            points.append({'hour':hour,'time':f'{hour:02}:00','actual_kwh':actual,'display_kwh':display,
                'expected_kwh':expected,'lower':None if expected is None else expected-tolerance,
                'upper':None if expected is None else expected+tolerance,'sample_count':len(samples),
                'deviation_percent':deviation,'anomaly':anomaly,'reason':reason,'slope_kwh_per_day':slope,
                'selected_meters':len(selected),'participating_meters':sorted(subset),
                'excluded_meters':sorted(selected-subset),'meters_percent':proportion,
                'coverage_percent':{m:(r[1] if (r:=reading(values.get(m),Decimal(0))) is not None else None) for m in sorted(selected)},'reference_samples':examples})
        # Отсутствие сравнения не означает норму: для него есть insufficient.
        checked=[p for p in points[:closed_hours] if p['actual_kwh'] is not None and p['expected_kwh'] is not None]
        alerts=[p for p in checked if p['anomaly']]
        status='critical' if alerts else 'normal' if closed_hours and len(checked)==closed_hours else 'insufficient'
        # Итог по всем проверяемым часам неизвестен, если хотя бы один факт недоступен.
        actual=sum((p['actual_kwh'] for p in points[:closed_hours]),Decimal(0)) if closed_hours and all(p['actual_kwh'] is not None for p in points[:closed_hours]) else None
        expected=sum((p['expected_kwh'] for p in points[:closed_hours]),Decimal(0)) if closed_hours and all(p['expected_kwh'] is not None for p in points[:closed_hours]) else None
        peak=max(checked,key=lambda p:abs(p['deviation_percent']) if p['deviation_percent'] is not None else Decimal('Infinity')) if checked else None
        return {'day':day.isoformat(),'rule':rule,'status':status,'energy_kwh':actual,'average_kwh':expected,
            'deviation_percent':peak['deviation_percent'] if peak else None,'baseline_dates':[str(d) for d in sorted(candidates)],
            'baseline_days':min((p['sample_count'] for p in points[:closed_hours]),default=0),
            'meter_count':len(selected),'closed_hours':closed_hours,'checked_hours':len(checked),
            'anomaly_hours':[p['hour'] for p in alerts],'curve':points,
            'reference_days':[{'day':d,'hours':v} for d,v in sorted(training.items())],
            'warning':WARNING,'data_mode':'available',
            'explanation':f'Проверено часов: {len(checked)} из {closed_hours}. Превышений: {len(alerts)}.',
            'data_problem': '; '.join(sorted({p['reason'] for p in points[:closed_hours] if p['reason']}))}
