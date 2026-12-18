"""
Изменение графика специалиста (недельные часы, выходные/отпуска, особые часы).

Правила (решение владельца, 2026-12-18):
  * изменения действуют сразу и пишутся в журнал ScheduleChangeLog;
  * нельзя сделать нерабочим время, на которое у специалиста уже есть активные брони —
    сначала администратор переносит эти брони. Брони, которые и раньше были вне графика,
    изменению не мешают (блокируют только «новые» нарушения).
"""
from django.db import transaction
from django.utils import timezone

from booking.availability import future_bookings_outside_availability
from booking.models import ScheduleChangeLog, SpecialistSchedule, SpecialistScheduleException

DAY_SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']


class ScheduleConflictError(Exception):
    """Изменение графика оставило бы существующие брони в нерабочем времени."""

    def __init__(self, bookings):
        self.bookings = bookings  # [(Booking, причина)]
        super().__init__(f'{len(bookings)} бронирований попадают на нерабочее время')


def _guarded(specialist, change, user, message_builder):
    """
    Выполнить change() в транзакции; если появились брони вне рабочего времени — откатить.
    message_builder() вызывается после изменения и возвращает текст для журнала (или '').
    """
    before = {b.pk for b, _ in future_bookings_outside_availability(specialist)}
    with transaction.atomic():
        change()
        after = future_bookings_outside_availability(specialist)
        new_problems = [(b, reason) for b, reason in after if b.pk not in before]
        if new_problems:
            transaction.set_rollback(True)
            raise ScheduleConflictError(new_problems)
        message = message_builder()
        if message:
            ScheduleChangeLog.objects.create(specialist=specialist, user=user, message=message)
    return message


def _describe_row(row):
    if row is None:
        return 'выходной'
    text = f'{row["start_time"]:%H:%M}–{row["end_time"]:%H:%M}'
    if row.get('break_start'):
        text += f' (перерыв {row["break_start"]:%H:%M}–{row["break_end"]:%H:%M})'
    return text


def _row_from_model(schedule):
    if schedule is None:
        return None
    return {
        'start_time': schedule.start_time,
        'end_time': schedule.end_time,
        'break_start': schedule.break_start,
        'break_end': schedule.break_end,
    }


def save_weekly_schedule(specialist, days, user, log_prefix=''):
    """
    days: {0..6: None | {'start_time', 'end_time', 'break_start', 'break_end'}}.
    None — выходной по этому дню недели.
    """
    existing = {row.day_of_week: row for row in specialist.schedules.all()}
    old = {day: _row_from_model(existing.get(day)) for day in range(7)}
    if not existing:
        changes = ['график задан: ' + '; '.join(f'{DAY_SHORT[d]} {_describe_row(days.get(d))}' for d in range(7))]
        if all(days.get(d) is None for d in range(7)):
            changes = []
    else:
        changes = [
            f'{DAY_SHORT[day]}: {_describe_row(old[day])} → {_describe_row(days.get(day))}'
            for day in range(7) if old[day] != days.get(day)
        ]
    if not changes:
        return ''

    def change():
        for day in range(7):
            new = days.get(day)
            if new is None:
                SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=day).delete()
            else:
                SpecialistSchedule.objects.update_or_create(
                    specialist=specialist, day_of_week=day, defaults=new,
                )

    return _guarded(specialist, change, user, lambda: f'{log_prefix}Недельный график: ' + '; '.join(changes))


def current_weekly_days(specialist):
    """Текущий недельный график в формате save_weekly_schedule: {день: None | {...}}."""
    existing = {row.day_of_week: row for row in specialist.schedules.all()}
    return {day: _row_from_model(existing.get(day)) for day in range(7)}


def apply_template(specialist, template, user):
    """
    Применить шаблон: дни шаблона заменяют соответствующие дни графика, остальные дни не меняются
    (как и раньше). Проходит ту же проверку броней и пишется в журнал.
    """
    days = current_weekly_days(specialist)
    for template_day in template.days.all():
        days[template_day.day_of_week] = {
            'start_time': template_day.start_time, 'end_time': template_day.end_time,
            'break_start': None, 'break_end': None,
        }
    save_weekly_schedule(specialist, days, user, log_prefix=f'Применён шаблон «{template.name}». ')
    return template.days.count()


def copy_weekly_schedule(source, target, user):
    """Скопировать рабочие дни source в target (дни, которых у source нет, у target не трогаются)."""
    days = current_weekly_days(target)
    for day, row in current_weekly_days(source).items():
        if row is not None:
            days[day] = row
    return save_weekly_schedule(target, days, user, log_prefix=f'Скопирован график специалиста {source.full_name}. ')


def describe_exception(exc):
    if exc.start_date == exc.end_date:
        period = f'{exc.start_date:%d.%m.%Y}'
    else:
        period = f'{exc.start_date:%d.%m.%Y}–{exc.end_date:%d.%m.%Y}'
    if exc.kind == SpecialistScheduleException.KIND_OFF:
        text = f'не работает {period}'
        if exc.start_time:
            text += f' с {exc.start_time:%H:%M} до {exc.end_time:%H:%M}'
    else:
        text = f'особые часы {period}: {exc.start_time:%H:%M}–{exc.end_time:%H:%M}'
    if exc.comment:
        text += f' ({exc.comment})'
    return text


def add_exception(specialist, user, **fields):
    exc = SpecialistScheduleException(specialist=specialist, created_by=user, **fields)

    def change():
        exc.save()

    _guarded(specialist, change, user, lambda: 'Добавлено: ' + describe_exception(exc))
    return exc


def delete_exception(exc, user):
    specialist = exc.specialist
    text = describe_exception(exc)

    def change():
        exc.delete()

    # Удаление «особых часов» может сузить рабочее время — тоже проверяем брони.
    return _guarded(specialist, change, user, lambda: 'Удалено: ' + text)


def upcoming_days(specialist, days=14):
    """Предпросмотр рабочего времени на ближайшие дни (для страницы графика)."""
    from booking.availability import get_day_availability
    from booking.models import Booking

    today = timezone.localdate()
    last = today + timezone.timedelta(days=days - 1)
    weekly = list(specialist.schedules.all())
    exceptions = list(specialist.schedule_exceptions.filter(end_date__gte=today, start_date__lte=last))
    bookings_by_day = {}
    for booking in (Booking.objects.filter(specialist=specialist, start_time__date__gte=today,
                                           start_time__date__lte=last + timezone.timedelta(days=1))
                    .exclude(status='canceled')):
        bookings_by_day.setdefault(timezone.localtime(booking.start_time).date(), []).append(booking)
    result = []
    for offset in range(days):
        date = today + timezone.timedelta(days=offset)
        availability = get_day_availability(specialist, date, weekly=weekly, exceptions=exceptions)
        result.append({
            'date': date,
            'availability': availability,
            'bookings_count': len(bookings_by_day.get(date, [])),
        })
    return result
