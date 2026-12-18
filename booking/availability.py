"""
Рабочее время специалистов: единый источник правды «можно ли записать к мастеру на это время».

Как считается доступность на дату D (по местному времени салона):
  1. Если на D есть исключения «Особые часы» — работает только в эти часы (их может быть несколько).
  2. Иначе — недельный график на день недели D (рабочее время минус перерыв).
     Нет строки на этот день недели — выходной. Если недельный график не задан совсем,
     записать к специалисту нельзя (кроме дат с «особыми часами»).
  3. Исключения «Не работает» вычитаются: весь день (без времени) или указанные часы.
  Пересекающиеся и смежные окна склеиваются.

Бронь допустима, если интервал [начало, начало + длительность услуги] целиком попадает
в одно рабочее окно. Буфер на уборку в рабочее время мастера не включается.
Работа через полночь не поддерживается: бронь должна начаться и закончиться в один день.
"""
import datetime
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.utils import timezone

DAY_START = datetime.time(0, 0)
DAY_END = datetime.time(23, 59, 59, 999999)


class SpecialistUnavailableError(ValidationError):
    """Попытка записать к специалисту в нерабочее время (жёсткий запрет)."""


@dataclass
class DayAvailability:
    date: datetime.date
    intervals: list = field(default_factory=list)  # [(time, time)] — рабочие окна
    no_schedule: bool = False                        # недельный график не задан — запись запрещена
    off_reasons: list = field(default_factory=list)  # почему окна сужены: выходной, отпуск...
    special_hours: bool = False                      # действуют «особые часы»

    @property
    def is_day_off(self):
        return not self.intervals

    def label(self):
        if self.is_day_off:
            return 'график не задан' if self.no_schedule and not self.off_reasons else 'выходной'
        return ', '.join(f'{a:%H:%M}–{b:%H:%M}' for a, b in self.intervals)

    @property
    def notes(self):
        """Причины изменений дня для людей: «к врачу», «отпуск», «особые часы»; без «выходной по графику»."""
        result = []
        for reason in self.off_reasons:
            if reason in ('выходной по графику', 'выходной'):
                continue
            if reason.startswith('особые часы'):
                # «особые часы 10:00–14:00, обучение» -> «особые часы, обучение» (время уже в label)
                rest = reason.split(',', 1)[1].strip() if ',' in reason else ''
                reason = 'особые часы' + (f', {rest}' if rest else '')
            result.append(reason)
        return result

    def summary(self):
        """Одна строка для экранов: «09:00–20:00», «выходной · к врачу», «09:00–15:00 · 15:00–16:00, врач»."""
        text = self.label()
        notes = self.notes
        return f'{text} · {"; ".join(notes)}' if notes else text


def _subtract(intervals, cut_start, cut_end):
    result = []
    for start, end in intervals:
        if cut_end <= start or cut_start >= end:
            result.append((start, end))
            continue
        if start < cut_start:
            result.append((start, cut_start))
        if cut_end < end:
            result.append((cut_end, end))
    return result


def _merge(intervals):
    """Склеить пересекающиеся и смежные окна: [(10,14),(12,18)] -> [(10,18)]."""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _exception_label(exc):
    """Короткое описание исключения для причины отказа: «отпуск», «15:00–16:00 (врач)», «особые часы 10–14»."""
    parts = []
    if exc.kind == exc.KIND_HOURS:
        parts.append(f'особые часы {exc.start_time:%H:%M}–{exc.end_time:%H:%M}')
    elif exc.start_time:
        parts.append(f'{exc.start_time:%H:%M}–{exc.end_time:%H:%M}')
    if exc.start_date != exc.end_date:
        parts.append(f'{exc.start_date:%d.%m}–{exc.end_date:%d.%m.%Y}')
    if exc.comment:
        parts.append(exc.comment)
    elif exc.kind == exc.KIND_OFF and not exc.start_time:
        parts.append('выходной')
    return ', '.join(parts)


def get_day_availability(specialist, date, *, weekly=None, exceptions=None):
    """
    Рабочие окна специалиста на дату.

    weekly/exceptions можно передать заранее загруженными (чтобы не делать запросы в цикле):
      weekly — список SpecialistSchedule специалиста, exceptions — его исключения.
    """
    from booking.models import SpecialistScheduleException

    if weekly is None:
        weekly = list(specialist.schedules.all())
    if exceptions is None:
        exceptions = list(specialist.schedule_exceptions.filter(start_date__lte=date, end_date__gte=date))
    day_exceptions = [e for e in exceptions if e.start_date <= date <= e.end_date]

    day = DayAvailability(date=date)
    hours = sorted(
        (e for e in day_exceptions if e.kind == SpecialistScheduleException.KIND_HOURS),
        key=lambda e: e.start_time,
    )
    if hours:
        day.special_hours = True
        day.intervals = _merge([(e.start_time, e.end_time) for e in hours])
        day.off_reasons.extend(_exception_label(e) for e in hours)
    elif not weekly:
        day.no_schedule = True
    else:
        row = next((w for w in weekly if w.day_of_week == date.weekday()), None)
        if row is None:
            day.off_reasons.append('выходной по графику')
        else:
            day.intervals = [(row.start_time, row.end_time)]
            if row.break_start and row.break_end:
                day.intervals = _subtract(day.intervals, row.break_start, row.break_end)

    for exc in day_exceptions:
        if exc.kind != SpecialistScheduleException.KIND_OFF:
            continue
        if exc.start_time is None:
            day.intervals = []
        else:
            day.intervals = _subtract(day.intervals, exc.start_time, exc.end_time)
        day.off_reasons.append(_exception_label(exc))
    return day


def unavailability_reason(specialist, start, duration_minutes, *, weekly=None, exceptions=None):
    """
    None — если специалист работает весь интервал брони, иначе понятная причина отказа.
    """
    local_start = timezone.localtime(start) if timezone.is_aware(start) else start
    local_end = local_start + datetime.timedelta(minutes=duration_minutes)
    name = specialist.full_name

    # Заявка и отключённый сотрудник запрещают только будущие записи. Прошлые брони (история,
    # восстановление из корзины, исправления) остаются редактируемыми.
    now = timezone.now() if timezone.is_aware(start) else timezone.localtime().replace(tzinfo=None)
    if start >= now:
        status = getattr(specialist, 'status', 'active')
        if status == 'pending':
            return f'{name}: заявка сотрудника ещё не одобрена — записать к нему нельзя.'
        user = getattr(specialist, 'user', None)
        if status == 'inactive' or (user is not None and not user.is_active):
            return f'{name} отключён (не работает в салоне) — записать к нему нельзя.'

    if local_end.date() != local_start.date() and local_end.time() != datetime.time(0, 0):
        return f'{name}: запись не может переходить через полночь.'

    day = get_day_availability(specialist, local_start.date(), weekly=weekly, exceptions=exceptions)
    start_t = local_start.time()
    end_t = DAY_END if local_end.date() != local_start.date() else local_end.time()
    for window_start, window_end in day.intervals:
        if window_start <= start_t and end_t <= window_end:
            return None

    when = f'{local_start:%d.%m.%Y} {local_start:%H:%M}–{local_end:%H:%M}'
    if day.is_day_off:
        if day.no_schedule and not day.off_reasons:
            return (f'У специалиста {name} не задан график работы — записать к нему нельзя. '
                    'Задайте рабочие дни на странице «График специалистов» → «Изменить график».')
        why = '; '.join(day.off_reasons) or 'выходной'
        return f'{name} не работает {local_start:%d.%m.%Y} ({why}). Запись на это время невозможна.'
    windows = day.label()
    extra = f' Исключения: {"; ".join(day.off_reasons)}.' if day.off_reasons else ''
    return f'{name} не работает {when}. Рабочее время в этот день: {windows}.{extra}'


def occurrences_unavailability_message(occurrences, specialist, duration_minutes):
    """Для серии: текст со списком дат в нерабочее время (до 5) или None, если все даты рабочие."""
    weekly = list(specialist.schedules.all())
    exceptions = list(specialist.schedule_exceptions.all())
    blocked = [dt for dt in occurrences
               if unavailability_reason(specialist, dt, duration_minutes, weekly=weekly, exceptions=exceptions)]
    if not blocked:
        return None
    if not weekly and len(blocked) == len(occurrences):
        return unavailability_reason(specialist, blocked[0], duration_minutes, weekly=weekly, exceptions=exceptions)
    dates = ', '.join(timezone.localtime(dt).strftime('%d.%m.%Y %H:%M') for dt in blocked[:5])
    more = f' и ещё {len(blocked) - 5}' if len(blocked) > 5 else ''
    return (f'{specialist.full_name} не работает в часть дат серии: {dates}{more}. '
            'Измените даты серии или график специалиста.')


def ensure_specialist_available(specialist, start, duration_minutes):
    """Бросает SpecialistUnavailableError, если время нерабочее."""
    if getattr(specialist, 'pk', None):
        # Статус и вход перечитываются: сотрудника могли отключить после загрузки формы.
        from .models import SpecialistProfile
        fresh = SpecialistProfile.objects.select_related('user').filter(pk=specialist.pk).first()
        if fresh is not None:
            specialist.status = fresh.status
            specialist.user = fresh.user
    reason = unavailability_reason(specialist, start, duration_minutes)
    if reason:
        raise SpecialistUnavailableError(reason, code='specialist_unavailable')


def future_bookings_outside_availability(specialist, *, since=None):
    """
    Будущие активные брони специалиста, которые НЕ попадают в его рабочее время
    (по текущему состоянию графика в БД). Возвращает список (booking, причина).
    """
    from booking.models import Booking

    since = since or timezone.now()
    bookings = list(
        # end_time > since: учитываем и сеанс, который идёт прямо сейчас.
        Booking.objects.filter(specialist=specialist, end_time__gt=since)
        .exclude(status='canceled')
        .select_related('service_variant')
        .order_by('start_time')
    )
    if not bookings:
        return []
    weekly = list(specialist.schedules.all())
    first_day = timezone.localtime(bookings[0].start_time).date()
    exceptions = list(specialist.schedule_exceptions.filter(end_date__gte=first_day))
    result = []
    for booking in bookings:
        reason = unavailability_reason(
            specialist, booking.start_time, booking.service_variant.duration_minutes,
            weekly=weekly, exceptions=exceptions,
        )
        if reason:
            result.append((booking, reason))
    return result
