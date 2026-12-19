"""
Доменные операции с бронями, которые должны работать одинаково из веба, API и админки.

Сейчас здесь: удаление (одна бронь / вся серия) с архивом, автором и причиной.
"""
from django.db import transaction

from .log_utils import log_booking_action
from .models import Booking, DeletedBooking

ARCHIVE_SCHEMA_VERSION = 2


def booking_snapshot(booking):
    """Полный снимок брони для архива (из него же восстанавливаем)."""
    return {
        'schema_version': ARCHIVE_SCHEMA_VERSION,
        'id': booking.pk,
        'guest_id': booking.guest_id,
        'guest_display_name': booking.guest.display_name if booking.guest_id else None,
        'guest_name': booking.guest_name,
        'guest_room_number': booking.guest_room_number,
        'comment': booking.comment,
        'service_variant_id': booking.service_variant_id,
        'service_variant_name': str(booking.service_variant),
        'specialist_id': booking.specialist_id,
        'specialist_name': booking.specialist.full_name if booking.specialist_id else None,
        'cabinet_id': booking.cabinet_id,
        'cabinet_name': booking.cabinet.name if booking.cabinet_id else None,
        'start_time': booking.start_time.isoformat() if booking.start_time else None,
        'end_time': booking.end_time.isoformat() if booking.end_time else None,
        'status': booking.status,
        'created_by_id': booking.created_by_id,
        'created_by_username': booking.created_by.username if booking.created_by_id else None,
        'series_id': booking.series_id,
        'sequence': booking.sequence,
        'price_at_booking': str(booking.price_at_booking) if booking.price_at_booking is not None else None,
    }


def series_snapshot(series):
    if series is None:
        return None
    return {
        'id': series.pk,
        'start_time': series.start_time.isoformat() if series.start_time else None,
        'frequency': series.frequency,
        'interval': series.interval,
        'occurrence_count': series.occurrence_count,
        'end_date': series.end_date.isoformat() if series.end_date else None,
        'weekdays': list(series.weekdays or []),
        'excluded_dates': [str(d) for d in (series.excluded_dates or [])],
        'created_by_id': series.created_by_id,
    }


def archive_booking(booking, *, user, reason='', scope='single'):
    """Записать бронь в корзину (DeletedBooking). Вызывать перед удалением."""
    return DeletedBooking.objects.create(
        original_id=booking.pk,
        booking_data=booking_snapshot(booking),
        series_id=booking.series_id,
        series_data=series_snapshot(booking.series) if booking.series_id else None,
        deleted_by=user if getattr(user, 'is_authenticated', False) else None,
        deletion_reason=(reason or '').strip()[:500],
        deletion_scope=scope,
    )


def _renumber_series(series):
    remaining = list(series.bookings.order_by('start_time'))
    if not remaining:
        series.delete()
        return
    for index, item in enumerate(remaining, start=1):
        if item.sequence != index:
            Booking.objects.filter(pk=item.pk).update(sequence=index)


def delete_booking(booking, *, user, reason='', scope='single', request=None):
    """
    Удалить бронь (scope='single') или всю её серию (scope='series').
    Каждая удалённая бронь попадает в корзину с автором и причиной, в журнал пишется «Удалено».
    Возвращает количество удалённых броней.
    """
    reason = (reason or '').strip()
    series = booking.series if booking.series_id else None
    with transaction.atomic():
        if scope == 'series' and series is not None:
            targets = list(series.bookings.select_related('series', 'guest', 'specialist', 'cabinet',
                                                          'service_variant', 'created_by'))
        else:
            scope = 'single'
            targets = [booking]
        total = len(targets)
        for item in targets:
            note = f'Удалена вся серия ({total} записей)' if scope == 'series' else 'Бронирование удалено'
            if reason:
                note += f'. Причина: {reason}'
            log_booking_action(booking=item, action='deleted', user=user, message=note, request=request)
            archive_booking(item, user=user, reason=reason, scope=scope)
            item._archived = True  # сигнал pre_delete не должен архивировать повторно
            item.delete()
        if series is not None:
            if scope == 'series':
                series.delete()
            else:
                _renumber_series(series)
    return total



# ---------------------------------------------------------------------------
# Конфликты записи (решение владельца: предупреждать и требовать явного подтверждения)
# ---------------------------------------------------------------------------

def lock_slot(*, specialist_id=None, cabinet_id=None):
    """
    Блокировка на время транзакции: две одновременные записи к одному мастеру/в один кабинет
    выполняются по очереди, и вторая увидит первую при проверке конфликтов.
    """
    from django.db import connection

    if connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        for kind, key in ((1, specialist_id), (2, cabinet_id)):
            if key is not None:
                cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', [kind, int(key)])


def _fmt(dt):
    from django.utils import timezone

    return timezone.localtime(dt).strftime('%H:%M')


def slot_conflicts(start, service_variant, specialist, cabinet, *, exclude_ids=()):
    """
    Человекочитаемый список конфликтов для брони (пусто — конфликтов нет).
    Нерабочее время специалиста сюда не входит — это жёсткий запрет (booking/availability.py).
    """
    from datetime import timedelta

    from .models import CabinetClosure, SystemSettings

    buffer = SystemSettings.get_solo().buffer_time_minutes
    end = start + timedelta(minutes=service_variant.duration_minutes + buffer)
    overlapping = (Booking.objects.filter(start_time__lt=end, end_time__gt=start)
                   .exclude(status__in=Booking.NON_BLOCKING_STATUSES)
                   .exclude(pk__in=[pk for pk in exclude_ids if pk])
                   .select_related('specialist', 'cabinet'))
    messages = []
    for other in overlapping:
        when = f'{_fmt(other.start_time)}–{_fmt(other.end_time)}'
        if specialist is not None and other.specialist_id == specialist.pk:
            messages.append(f'{specialist.full_name} уже записан(а) на {when} (гость {other.guest_name}).')
        if cabinet is not None and other.cabinet_id == cabinet.pk:
            messages.append(f'Кабинет «{cabinet.name}» занят {when} (гость {other.guest_name}).')
    if cabinet is not None:
        if not cabinet.is_active:
            messages.append(f'Кабинет «{cabinet.name}» отключён.')
        for closure in CabinetClosure.objects.filter(cabinet=cabinet, start_time__lt=end, end_time__gt=start):
            reason = f' ({closure.reason})' if closure.reason else ''
            messages.append(f'Кабинет «{cabinet.name}» закрыт {_fmt(closure.start_time)}–{_fmt(closure.end_time)}{reason}.')
    if specialist is not None and \
            not specialist.services_can_perform.filter(pk=service_variant.service_id).exists():
        messages.append(f'{specialist.full_name} не выполняет услугу «{service_variant.service.name}».')
    # Порядок сохраняем, дубли убираем.
    return list(dict.fromkeys(messages))


def series_conflicts(occurrences, service_variant, specialist, cabinet, *, exclude_ids=()):
    """Конфликты по датам серии: [(дата, [сообщения])]."""
    result = []
    for start in occurrences:
        found = slot_conflicts(start, service_variant, specialist, cabinet, exclude_ids=exclude_ids)
        if found:
            result.append((start, found))
    return result


def free_cabinet(start, service_variant, *, exclude_ids=()):
    """Первый подходящий для услуги свободный кабинет (не занят, не закрыт, активен) или None."""
    from .models import Cabinet

    candidates = Cabinet.objects.filter(
        cabinet_type__in=service_variant.service.required_cabinet_types.all(), is_active=True,
    ).distinct().order_by('id')
    for cabinet in candidates:
        if not slot_conflicts(start, service_variant, None, cabinet, exclude_ids=exclude_ids):
            return cabinet
    return None


def conflicts_text(conflicts, *, limit=5):
    """Текст для ответа: одиночные сообщения или «дата — сообщение» для серии."""
    from django.utils import timezone

    lines = []
    for item in conflicts[:limit]:
        if isinstance(item, tuple):
            start, msgs = item
            lines.append(f'{timezone.localtime(start):%d.%m.%Y %H:%M} — ' + ' '.join(msgs))
        else:
            lines.append(item)
    if len(conflicts) > limit:
        lines.append(f'…и ещё {len(conflicts) - limit}')
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Правка серии: обновление на месте вместо удаления и пересоздания
# ---------------------------------------------------------------------------

class SeriesRuleError(Exception):
    """Правило серии не даёт ни одной даты."""


class SeriesConflictError(Exception):
    """Конфликты в датах серии — нужна явная проверка/подтверждение (force)."""

    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__(conflicts_text(conflicts))


SERIES_FIELDS = ('guest_name', 'guest_room_number', 'comment', 'status',
                 'service_variant_id', 'specialist_id', 'cabinet_id')


def _rule_changed(series, probe):
    if series is None:
        return True
    keys = ('frequency', 'interval', 'occurrence_count', 'end_date')
    if any(getattr(series, k) != getattr(probe, k) for k in keys):
        return True
    if sorted(series.weekdays or []) != sorted(probe.weekdays or []):
        return True
    norm = lambda values: sorted(str(v).split('T')[0] for v in (values or []))  # noqa: E731
    return norm(series.excluded_dates) != norm(probe.excluded_dates)


def update_series(*, old, new, recurrence_payload, user, force=False, request=None, build_series=None):
    """
    Применить правку брони ко всей серии (от этой брони и дальше).

    old — бронь из БД до правки; new — тот же объект с новыми значениями (ещё не сохранён).
    * Правило повтора не менялось: меняются только реально изменённые поля, а сдвиг времени
      (new.start_time - old.start_time) применяется ко всем будущим броням серии. id, статусы
      и собственные комментарии остальных броней сохраняются (если их не меняли).
    * Правило изменилось: будущие брони сопоставляются с новыми датами по дню и обновляются
      на месте; недостающие даты создаются, лишние брони уходят в корзину с причиной.
    Перед сохранением: жёсткая проверка рабочего времени и конфликты (SeriesConflictError без force).
    """
    from django.utils import timezone

    from .availability import SpecialistUnavailableError, unavailability_reason
    from .log_utils import get_booking_changes

    existing_series = old.series if old.series_id else None
    changed = {f for f in SERIES_FIELDS if getattr(old, f) != getattr(new, f)}
    delta = new.start_time - old.start_time

    if existing_series is not None:
        future = list(existing_series.bookings.filter(start_time__gte=old.start_time)
                      .exclude(pk=old.pk).order_by('start_time'))
    else:
        future = []

    probe = build_series(new.start_time, recurrence_payload, series=None)
    if existing_series is not None and not _rule_changed(existing_series, probe):
        series = existing_series
        planned = [(new, new.start_time)] + [(b, b.start_time + delta) for b in future]
        creates, deletes = [], []
        if delta and old.start_time <= existing_series.start_time:
            series.start_time = existing_series.start_time + delta
    else:
        series = build_series(new.start_time, recurrence_payload, series=existing_series,
                              created_by=(existing_series.created_by if existing_series else user))
        occurrences = series.generate_datetimes()
        if not occurrences:
            raise SeriesRuleError('Не удалось построить повторяющиеся даты — проверьте правило повтора.')
        by_day = {}
        for b in future:
            by_day.setdefault(timezone.localtime(b.start_time).date(), b)
        anchor_day = timezone.localtime(new.start_time).date()
        planned, creates = [], []
        for occurrence in occurrences:
            day = timezone.localtime(occurrence).date()
            if day == anchor_day and not any(item is new for item, _ in planned):
                planned.append((new, occurrence))
                continue
            match = by_day.pop(day, None)
            if match is not None:
                planned.append((match, occurrence))
            else:
                creates.append(occurrence)
        if not any(item is new for item, _ in planned):
            planned.insert(0, (new, new.start_time))
        deletes = list(by_day.values())

    # 1) Нерабочее время специалиста — запрет.
    times = [t for _, t in planned] + creates
    blocked = [t for t in times if unavailability_reason(new.specialist, t, new.service_variant.duration_minutes)]
    if blocked:
        dates = ', '.join(f'{timezone.localtime(t):%d.%m.%Y %H:%M}' for t in blocked[:5])
        raise SpecialistUnavailableError(f'{new.specialist.full_name} не работает в часть дат серии: {dates}.')

    # 2) Конфликты (кроме броней самой серии, которые двигаются вместе).
    own_ids = [b.pk for b in future] + [old.pk] + [b.pk for b in deletes]
    found = series_conflicts(times, new.service_variant, new.specialist, new.cabinet, exclude_ids=own_ids)
    if found and not force:
        raise SeriesConflictError(found)

    with transaction.atomic():
        lock_slot(specialist_id=new.specialist_id, cabinet_id=new.cabinet_id)
        series.save()
        for victim in deletes:
            delete_booking(victim, user=user, reason='Дата не входит в изменённое правило серии', request=request)
        updated = 0
        for booking, start in planned:
            before = Booking.objects.get(pk=booking.pk)
            if booking is not new:
                for field in changed:
                    setattr(booking, field, getattr(new, field))
                booking._silent = True  # одно письмо на правку серии, а не на каждую бронь
            booking.start_time = start
            booking.series = series
            booking.save()
            old_values, new_values = get_booking_changes(before, booking)
            if old_values:
                updated += 1
                if booking is not new:
                    log_booking_action(booking=booking, action='series_updated', user=user,
                                       message='Изменено вместе с серией', old_values=old_values,
                                       new_values=new_values, request=request)
        for start in creates:
            extra = Booking(
                guest=new.guest, guest_name=new.guest_name, guest_room_number=new.guest_room_number,
                comment=new.comment, service_variant=new.service_variant, specialist=new.specialist,
                cabinet=new.cabinet, start_time=start, created_by=user,
                status=new.status if 'status' in changed else 'confirmed', series=series,
            )
            extra._silent = True
            extra.save()
        for index, item in enumerate(series.bookings.order_by('start_time'), start=1):
            if item.sequence != index:
                Booking.objects.filter(pk=item.pk).update(sequence=index)

    parts = [f'изменено записей: {updated}']
    if creates:
        parts.append(f'добавлено: {len(creates)}')
    if deletes:
        parts.append(f'убрано в корзину: {len(deletes)}')
    warning = ('Сохранено несмотря на конфликты:\n' + conflicts_text(found)) if found else None
    return 'Серия обновлена (' + ', '.join(parts) + ')', warning
