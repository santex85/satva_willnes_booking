from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from django.views.generic import DeleteView
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.forms import modelformset_factory
from django.core.exceptions import PermissionDenied
from django.db import transaction, models
from django.db.models import Count, Sum, Min, Max, Avg
from django.utils import timezone
from django.contrib import messages
from django.template.loader import render_to_string
import datetime
import logging
import csv
from decimal import Decimal

from django.contrib.auth.models import User, Group
from .models import (
    Booking,
    SpecialistProfile,
    Cabinet,
    ServiceVariant,
    SpecialistSchedule,
    ScheduleTemplate,
    BookingSeries,
    CabinetClosure,
    CalendarNote,
    SystemSettings,
    DeletedBooking,
    BookingLog,
    Guest,
)
from .decorators import admin_required, specialist_required, staff_required
from .utils import find_available_slots, check_booking_conflicts
from .availability import SpecialistUnavailableError, unavailability_reason
from .booking_service import (
    SeriesConflictError, SeriesRuleError, conflicts_text, free_cabinet, lock_slot, series_conflicts, slot_conflicts,
)
from .restore_utils import restore_booking, restore_series, check_restore_conflicts
from .signals import set_current_user, clear_thread_locals
from .log_utils import log_booking_action, get_booking_changes
from .forms import (
    QuickBookingForm,
    SelectServiceForm,
    SpecialistScheduleForm,
    ReportForm,
    BookingEditForm,
    SpecialistRegistrationForm,
    CabinetClosureForm,
    CalendarNoteForm,
)

from collections import defaultdict

logger = logging.getLogger(__name__)


class RecurrenceError(Exception):
    """Исключение для ошибок работы с сериями бронирований."""


def build_series_from_payload(start_time, recurrence_payload, *, created_by=None, series=None):
    """
    Создает (или обновляет) экземпляр BookingSeries из данных формы.
    """
    target_series = series or BookingSeries()
    target_series.start_time = start_time
    target_series.frequency = recurrence_payload['frequency']
    target_series.interval = recurrence_payload['interval']
    if recurrence_payload['end_type'] == 'count':
        target_series.occurrence_count = recurrence_payload['occurrences']
        target_series.end_date = None
    else:
        target_series.end_date = recurrence_payload['end_date']
        target_series.occurrence_count = None
    target_series.weekdays = recurrence_payload.get('weekdays', [])
    target_series.excluded_dates = recurrence_payload.get('excluded_dates', [])
    if created_by is not None:
        target_series.created_by = created_by
    return target_series


def _unavailable_json(reason):
    """Ответ для жёсткого запрета записи в нерабочее время специалиста."""
    return JsonResponse({'success': False, 'error': reason, 'code': 'specialist_unavailable'}, status=400)


def _conflict_json(conflicts, title):
    """
    409: бронь не сохранена из-за конфликтов. Клиент показывает список и может повторить
    запрос с force=1 («Всё равно создать») — решение владельца: предупреждать и подтверждать.
    """
    return JsonResponse({
        'success': False,
        'code': 'booking_conflict',
        'needs_confirmation': True,
        'error': f'{title}:\n{conflicts_text(conflicts)}',
        'conflicts': [c if isinstance(c, str) else f'{timezone.localtime(c[0]):%d.%m.%Y %H:%M} — ' + ' '.join(c[1])
                      for c in conflicts],
    }, status=409)


def _occurrences_unavailability(occurrences, specialist, service_variant):
    """Текст ошибки, если хоть одно повторение серии попадает на нерабочее время, иначе None."""
    from .availability import occurrences_unavailability_message
    return occurrences_unavailability_message(occurrences, specialist, service_variant.duration_minutes)


def detect_occurrence_conflicts(occurrences, service_variant, specialist, cabinet, exclude_ids=None):
    """
    Проверяет конфликты для списка дат.
    """
    issues = []
    for index, start_dt in enumerate(occurrences, start=1):
        exclude_id = None
        if exclude_ids and index - 1 < len(exclude_ids):
            exclude_id = exclude_ids[index - 1]
        conflicts = check_booking_conflicts(
            start_time=start_dt,
            service_variant=service_variant,
            specialist=specialist,
            cabinet=cabinet,
            exclude_booking_id=exclude_id
        )
        if conflicts:
            issues.append((index, start_dt, conflicts))
    return issues


def format_conflict_message(conflicts):
    parts = []
    if conflicts.get('specialist_busy'):
        parts.append('специалист занят')
    if conflicts.get('cabinet_busy'):
        parts.append('кабинет занят')
    if conflicts.get('specialist_not_available'):
        parts.append('специалист не работает')
    if conflicts.get('cabinet_not_available'):
        parts.append('кабинет недоступен')
    return ', '.join(parts)


def handle_single_booking_update(booking, updated_booking, recurrence_enabled, user):
    with transaction.atomic():
        updated_booking.created_by = updated_booking.created_by or user
        if booking.series and not recurrence_enabled:
            series = booking.series
            updated_booking.series = None
            updated_booking.sequence = 1
            updated_booking.save()
            # Обновляем последовательность оставшихся бронирований серии
            remaining = list(series.bookings.order_by('start_time'))
            if not remaining:
                series.delete()
            else:
                for index, item in enumerate(remaining, start=1):
                    if item.sequence != index:
                        item.sequence = index
                        item.save(update_fields=['sequence'])
            return 'Бронирование обновлено (повтор отключён)'
        else:
            if booking.series:
                updated_booking.series = booking.series
                updated_booking.sequence = booking.sequence
            else:
                updated_booking.series = None
                updated_booking.sequence = 1
            updated_booking.save()
    return 'Бронирование обновлено'


def handle_series_booking_update(booking, updated_booking, recurrence_payload, user, *,
                                 old_booking=None, force=False, request=None):
    """
    Правка с «Применить ко всей серии». Возвращает (сообщение, предупреждение|None).
    Брони серии обновляются на месте (booking_service.update_series) — статусы оплаты,
    индивидуальные переносы и история сохраняются.
    """
    from .booking_service import delete_booking, update_series

    old = old_booking or Booking.objects.get(pk=booking.pk)
    existing_series = old.series if old.series_id else None

    if recurrence_payload is None:
        if not existing_series:
            updated_booking.series = None
            updated_booking.sequence = 1
            updated_booking.created_by = updated_booking.created_by or user
            updated_booking.save()
            return 'Бронирование обновлено', None
        with transaction.atomic():
            future = list(existing_series.bookings.filter(start_time__gte=old.start_time).exclude(pk=old.pk))
            for item in future:
                delete_booking(item, user=user, reason='Повтор отключён', request=request)
            existing_series.bookings.filter(start_time__lt=old.start_time).update(series=None, sequence=1)
            updated_booking.series = None
            updated_booking.sequence = 1
            updated_booking.save()
            BookingSeries.objects.filter(pk=existing_series.pk).delete()
        return f'Повтор отключён: {len(future)} будущих записей перенесены в корзину', None

    return update_series(old=old, new=updated_booking, recurrence_payload=recurrence_payload, user=user,
                         force=force, request=request, build_series=build_series_from_payload)


@login_required
def index_view(request):
    """Главная: администратора — в календарь, специалиста — в «Мои записи»."""
    from .permissions import is_admin_user, is_specialist_user

    if is_admin_user(request.user):
        return redirect('calendar')
    if is_specialist_user(request.user):
        return redirect('my_schedule')
    return render(request, 'booking/no_role.html')


def _calendar_hours(settings_obj):
    """
    Часы сетки календаря: от самого раннего до самого позднего из часов работы салона,
    графиков специалистов, особых часов и реальных броней ±60 дней (раньше было жёстко 08–22,
    и ранние/поздние брони пропадали из вида).
    """
    from django.db.models import Max, Min

    from .models import SpecialistScheduleException

    def as_time(value):
        return datetime.time.fromisoformat(value) if isinstance(value, str) else value

    starts = [as_time(settings_obj.spa_open_time)] if settings_obj.spa_open_time else []
    ends = [as_time(settings_obj.spa_close_time)] if settings_obj.spa_close_time else []
    agg = SpecialistSchedule.objects.aggregate(lo=Min('start_time'), hi=Max('end_time'))
    starts.append(agg['lo'])
    ends.append(agg['hi'])
    today = timezone.localdate()
    agg = SpecialistScheduleException.objects.filter(kind='hours', end_date__gte=today).aggregate(
        lo=Min('start_time'), hi=Max('end_time'))
    starts.append(agg['lo'])
    ends.append(agg['hi'])
    window = Booking.objects.filter(start_time__date__gte=today - datetime.timedelta(days=60),
                                    start_time__date__lte=today + datetime.timedelta(days=60))
    for booking_start, booking_end in window.values_list('start_time', 'end_time'):
        starts.append(timezone.localtime(booking_start).time())
        local_end = timezone.localtime(booking_end)
        ends.append(local_end.time() if local_end.date() == timezone.localtime(booking_start).date()
                    else datetime.time(23, 59))
    lo = min((t for t in starts if t), default=datetime.time(8, 0))
    hi = max((t for t in ends if t), default=datetime.time(22, 0))
    lo_hour = max(0, min(lo.hour, 8))
    hi_hour = min(24, max(hi.hour + (1 if hi.minute else 0), 20))
    return f'{lo_hour:02d}:00:00', f'{hi_hour:02d}:00:00'


@login_required
def calendar_view(request):
    """
    Страница календаря для администраторов. Специалиста перенаправляем в «Мои записи».
    """
    from .permissions import is_admin_user, is_specialist_user

    if not is_admin_user(request.user):
        if is_specialist_user(request.user):
            return redirect('my_schedule')
        raise PermissionDenied
    # Добавляем форму для модального окна
    quick_form = QuickBookingForm()
    
    # Получаем список услуг и кабинетов
    services_qs = ServiceVariant.objects.select_related('service').prefetch_related('service__required_cabinet_types').order_by('service__name', 'duration_minutes')
    services = list(services_qs)
    cabinets = list(Cabinet.objects.filter(is_active=True).select_related('cabinet_type').order_by('id'))
    service_groups = build_service_variant_groups(services, cabinets)
    quick_form.fields['service_variant'].queryset = services_qs
    cabinet_colors = generate_cabinet_colors(cabinets)
    
    # Добавляем цвета к кабинетам для отображения в легенде
    cabinets_with_colors = []
    for cabinet in cabinets:
        colors = cabinet_colors.get(cabinet.id, {'bg': '#3788d8', 'border': '#2e6da4'})
        cabinets_with_colors.append({
            'cabinet': cabinet,
            'bg_color': colors['bg'],
            'border_color': colors['border']
        })
    
    can_manage_closures = True  # роль Админ (проверено выше)
    closure_form = None
    if can_manage_closures:
        closure_form = CabinetClosureForm(auto_id="closure_%s")
        closure_form.fields['cabinet'].queryset = Cabinet.objects.filter(is_active=True).order_by('name')

    can_manage_notes = True
    note_form = None
    if can_manage_notes:
        note_form = CalendarNoteForm()

    settings_obj = SystemSettings.get_solo()
    copy_shortcuts_enabled = getattr(settings_obj, 'enable_booking_copy_shortcuts', True)
    slot_min_time, slot_max_time = _calendar_hours(settings_obj)

    return render(request, 'calendar.html', {
        'slot_min_time': slot_min_time,
        'slot_max_time': slot_max_time,
        'quick_form': quick_form,
        'service_groups': service_groups,
        'cabinets_with_colors': cabinets_with_colors,
        'closure_form': closure_form,
        'can_manage_closures': can_manage_closures,
        'note_form': note_form,
        'can_manage_notes': can_manage_notes,
        'copy_shortcuts_enabled': copy_shortcuts_enabled,
    })


@admin_required
def specialists_overview_view(request):
    """
    Рабочее время всех специалистов на текущую неделю (или ?week=+1/-1):
    недельный график с перерывами, выходные, отпуска и особые часы.
    """
    from .availability import get_day_availability
    from .models import SpecialistScheduleException

    try:
        week_offset = max(-52, min(52, int(request.GET.get('week', 0))))
    except (TypeError, ValueError):
        week_offset = 0
    today = timezone.localdate()
    week_start = today - datetime.timedelta(days=today.weekday()) + datetime.timedelta(weeks=week_offset)
    dates = [week_start + datetime.timedelta(days=i) for i in range(7)]
    week_days = [(d.weekday(), d) for d in dates]

    specialists = (
        SpecialistProfile.objects
        .select_related('user')
        .prefetch_related('services_can_perform', 'schedules')
        .order_by('full_name')
    )
    exceptions_by_specialist = {}
    for exc in SpecialistScheduleException.objects.filter(start_date__lte=dates[-1], end_date__gte=dates[0]):
        exceptions_by_specialist.setdefault(exc.specialist_id, []).append(exc)

    specialists_data = []
    for specialist in specialists:
        weekly = list(specialist.schedules.all())
        exceptions = exceptions_by_specialist.get(specialist.id, [])
        day_entries = []
        for date in dates:
            availability = get_day_availability(specialist, date, weekly=weekly, exceptions=exceptions)
            day_entries.append({
                'date': date,
                'is_today': date == today,
                'availability': availability,
                'has_exception': any(e.start_date <= date <= e.end_date for e in exceptions),
            })

        specialists_data.append({
            'specialist': specialist,
            'services': list(specialist.services_can_perform.all()),
            'day_entries': day_entries,
            'weekly_missing': not weekly,
        })

    context = {
        'week_days': week_days,
        'specialists_data': specialists_data,
        'week_offset': week_offset,
        'week_start': dates[0],
        'week_end': dates[-1],
    }

    return render(request, 'specialists_overview.html', context)


@login_required
def my_schedule_view(request):
    """
    Страница графика для специалистов - показываем бронирования на неделю.
    """
    specialist = SpecialistProfile.objects.filter(user=request.user).first()
    if specialist is None:
        return render(request, 'booking/no_role.html', {
            'title': 'У вас нет профиля специалиста',
            'message': 'Страница «Мои записи» доступна специалистам. Обратитесь к администратору, '
                       'если вы проводите процедуры.',
        })
    try:
        week_offset = max(-52, min(52, int(request.GET.get('week', 0))))
    except (TypeError, ValueError):
        week_offset = 0
    today = timezone.localdate() + datetime.timedelta(weeks=week_offset)
    week_end = today + datetime.timedelta(days=6)

    bookings = (Booking.objects.filter(specialist=specialist, start_time__date__range=[today, week_end])
                .select_related('service_variant__service', 'cabinet').order_by('start_time'))

    bookings_by_date = {}
    for booking in bookings:
        # Конец услуги без уборки — то, что важно специалисту.
        booking.service_end = booking.start_time + datetime.timedelta(minutes=booking.service_variant.duration_minutes)
        bookings_by_date.setdefault(timezone.localtime(booking.start_time).date(), []).append(booking)

    real_today = timezone.localdate()
    week_days = []
    for i in range(7):
        day = today + datetime.timedelta(days=i)
        week_days.append({'date': day, 'bookings': bookings_by_date.get(day, []), 'is_today': day == real_today})

    total_bookings = sum(1 for b in bookings if b.status != 'canceled')

    # Получаем все услуги, которые может выполнять специалист
    services = specialist.services_can_perform.all().order_by('name')
    
    return render(request, 'specialist_schedule.html', {
        'week_offset': week_offset,
        'has_bookings': bool(bookings_by_date),
        'week_days': week_days,
        'today': today,
        'week_end': week_end,
        'total_bookings': total_bookings,
        'specialist': specialist,
        'services': services
    })


# Calendar feed and resources
@admin_required
def calendar_feed_view(request):
    """
    Возвращает события для FullCalendar в формате JSON.
    """
    start = request.GET.get('start')
    end = request.GET.get('end')
    
    try:
        start_date = timezone.datetime.fromisoformat(start.replace('Z', '+00:00'))
        end_date = timezone.datetime.fromisoformat(end.replace('Z', '+00:00'))
    except (ValueError, AttributeError) as e:
        logger.error(f"Invalid date format in calendar_feed_view: {e}")
        return JsonResponse({'error': 'Invalid date format'}, status=400)
    
    # Пересечение с окном (а не только начало в окне): бронь, начатая до окна, тоже видна.
    bookings = Booking.objects.filter(
        start_time__lt=end_date, end_time__gt=start_date
    ).select_related('service_variant', 'specialist', 'cabinet').order_by('start_time')
    
    # Получаем все уникальные кабинеты для генерации цветов
    cabinets = Cabinet.objects.filter(is_active=True).order_by('id')
    cabinet_colors = generate_cabinet_colors(cabinets)
    
    events = []
    for b in bookings:
        # Показываем клиенту "чистое" время без буфера
        end_time = b.start_time + datetime.timedelta(minutes=b.service_variant.duration_minutes)
        
        # Получаем цвета для кабинета
        colors = cabinet_colors.get(b.cabinet.id, {'bg': '#3788d8', 'border': '#2e6da4', 'text': '#ffffff'})
        
        # Формируем название с индикатором статуса, именем гостя, специалистом и услугой
        status_icons = {
            'unconfirmed': '? ',
            'confirmed': '',
            'paid': '$ ',
            'completed': '✓ ',
            'canceled': '✗ '
        }
        status_icon = status_icons.get(b.status, '')
        # Формат: [статус] Гость - Специалист (услуга); комментарий отдаём в extendedProps и выводим в календаре отдельно
        specialist_short = b.specialist.full_name.split()[0]  # Только имя
        title = f"{status_icon}{b.guest_name} - {specialist_short} ({b.service_variant.name_suffix})"
        comment_text = (b.comment or '').strip()
        
        events.append({
            'id': b.id,
            'title': title.strip(),
            'start': b.start_time.isoformat(),
            'end': end_time.isoformat(),
            'resourceId': b.specialist.id,  # Для вида "по специалистам"
            'extendedProps': {
                'eventType': 'booking',
                'cabinetId': b.cabinet.id,  # Для вида "по кабинетам"
                'status': b.status,
                'specialist': b.specialist.full_name,
                'cabinet': b.cabinet.name,
                'guest_name': b.guest_name,
                'guest_room': b.guest_room_number,
                'comment': comment_text,
                'seriesId': b.series_id or None
            },
            'backgroundColor': colors['bg'],
            'borderColor': colors['border'],
            'textColor': colors['text']
        })

    # Технические записи (информационные заметки)
    notes = CalendarNote.objects.filter(
        start_time__lt=end_date,
        end_time__gt=start_date
    ).order_by('start_time')
    for note in notes:
        raw_comment = (note.comment or '').strip()
        title = (raw_comment[:50] + '…') if len(raw_comment) > 50 else (raw_comment or 'Техническая запись')
        events.append({
            'id': f'note-{note.pk}',
            'title': title,
            'start': note.start_time.isoformat(),
            'end': note.end_time.isoformat(),
            'extendedProps': {
                'eventType': 'technical_note',
                'noteId': note.pk,
                'comment': note.comment,
            },
            'className': 'technical-note-event',
            'backgroundColor': '#6c757d',
            'borderColor': '#495057',
            'textColor': '#ffffff'
        })

    response = JsonResponse(events, safe=False)
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    return response


@staff_required
def cabinet_closure_feed_view(request):
    """
    Возвращает события-закрытия кабинетов для FullCalendar.
    """
    start = request.GET.get('start')
    end = request.GET.get('end')

    try:
        start_date = timezone.datetime.fromisoformat(start.replace('Z', '+00:00'))
        end_date = timezone.datetime.fromisoformat(end.replace('Z', '+00:00'))
    except (ValueError, AttributeError) as e:
        logger.error(f"Invalid date format in cabinet_closure_feed_view: {e}")
        return JsonResponse({'error': 'Invalid date format'}, status=400)

    closures = CabinetClosure.objects.filter(
        start_time__lt=end_date,
        end_time__gt=start_date
    ).select_related('cabinet').order_by('start_time')

    can_delete = request.user.is_staff or request.user.is_superuser
    events = []
    for closure in closures:
        events.append({
            'id': closure.id,
            'title': f"Кабинет {closure.cabinet.name} закрыт",
            'start': closure.start_time.isoformat(),
            'end': closure.end_time.isoformat(),
            'allDay': False,
            'editable': False,
            'backgroundColor': '#adb5bd',
            'borderColor': '#6c757d',
            'textColor': '#212529',
            'classNames': ['cabinet-closure-event'],
            'extendedProps': {
                'eventType': 'closure',
                'cabinet': closure.cabinet.name,
                'reason': closure.reason or '',
                'canDelete': can_delete,
            }
        })

    return JsonResponse(events, safe=False)


def generate_cabinet_colors(cabinets):
    """
    Генерирует уникальные цвета для каждого кабинета.
    Возвращает словарь {cabinet_id: {'bg': '#color', 'border': '#color', 'text': '#color'}}
    """
    # Палитра красивых цветов
    color_palette = [
        {'bg': '#3498db', 'border': '#2980b9', 'text': '#ffffff'},  # Синий
        {'bg': '#e74c3c', 'border': '#c0392b', 'text': '#ffffff'},  # Красный
        {'bg': '#2ecc71', 'border': '#27ae60', 'text': '#ffffff'},  # Зеленый
        {'bg': '#f39c12', 'border': '#d68910', 'text': '#ffffff'},  # Оранжевый
        {'bg': '#9b59b6', 'border': '#8e44ad', 'text': '#ffffff'},  # Фиолетовый
        {'bg': '#1abc9c', 'border': '#16a085', 'text': '#ffffff'},  # Бирюзовый
        {'bg': '#e67e22', 'border': '#d35400', 'text': '#ffffff'},  # Морковный
        {'bg': '#34495e', 'border': '#2c3e50', 'text': '#ffffff'},  # Темно-серый
        {'bg': '#16a085', 'border': '#138d75', 'text': '#ffffff'},  # Зелено-синий
        {'bg': '#c0392b', 'border': '#a93226', 'text': '#ffffff'},  # Темно-красный
        {'bg': '#2980b9', 'border': '#2471a3', 'text': '#ffffff'},  # Темно-синий
        {'bg': '#8e44ad', 'border': '#7d3c98', 'text': '#ffffff'},  # Темно-фиолетовый
        {'bg': '#d35400', 'border': '#ba4a00', 'text': '#ffffff'},  # Темно-оранжевый
        {'bg': '#27ae60', 'border': '#229954', 'text': '#ffffff'},  # Темно-зеленый
        {'bg': '#2c3e50', 'border': '#1b2631', 'text': '#ffffff'},  # Почти черный
    ]
    
    cabinet_colors = {}
    for idx, cabinet in enumerate(cabinets):
        # Используем цвета по кругу
        color_idx = idx % len(color_palette)
        cabinet_colors[cabinet.id] = color_palette[color_idx]
    
    return cabinet_colors


@admin_required
def specialist_resources_view(request):
    """
    Возвращает список специалистов как ресурсы для FullCalendar.
    """
    specialists = SpecialistProfile.objects.all()
    resources = [{'id': s.id, 'title': s.full_name} for s in specialists]
    return JsonResponse(resources, safe=False)


@admin_required
def cabinet_resources_view(request):
    """
    Возвращает список кабинетов как ресурсы для FullCalendar.
    """
    cabinets = Cabinet.objects.filter(is_active=True)
    resources = [{'id': c.id, 'title': c.name} for c in cabinets]
    return JsonResponse(resources, safe=False)


@admin_required
def get_specialists_for_service_view(request):
    """
    Возвращает список специалистов, которые могут выполнить указанную услугу.
    """
    service_variant_id = request.GET.get('service_variant_id')
    
    if not service_variant_id:
        return JsonResponse({'error': 'Не указан ID варианта услуги'}, status=400)
    
    if not str(service_variant_id).isdigit():
        return JsonResponse({'error': 'Неверный ID варианта услуги'}, status=400)
    service_variant = get_object_or_404(ServiceVariant, id=service_variant_id)
    specialists = (SpecialistProfile.objects
                   .filter(services_can_perform=service_variant.service, user__is_active=True)
                   .order_by('full_name'))
    start = None
    datetime_str = request.GET.get('datetime')
    if datetime_str:
        try:
            start = timezone.make_aware(datetime.datetime.strptime(datetime_str[:16], '%Y-%m-%dT%H:%M'))
        except ValueError:
            start = None
    result = []
    for specialist in specialists:
        item = {'id': specialist.id, 'full_name': specialist.full_name, 'available': True, 'reason': ''}
        if start is not None:
            reason = unavailability_reason(specialist, start, service_variant.duration_minutes)
            if reason:
                item.update(available=False, reason=reason)
        result.append(item)
    # Сначала доступные в выбранное время.
    result.sort(key=lambda item: (not item['available'], item['full_name']))
    return JsonResponse(result, safe=False)


@admin_required
def get_available_cabinets_view(request):
    """
    Возвращает список доступных кабинетов для указанного времени, специалиста и услуги.
    
    Примечание: @admin_required уже проверяет авторизацию через request.user,
    поэтому @login_required не нужен.
    """
    logger.info(f"get_available_cabinets_view called: path={request.path}, method={request.method}, user={request.user}")
    service_variant_id = request.GET.get('service_variant_id')
    specialist_id = request.GET.get('specialist_id')
    datetime_str = request.GET.get('datetime')
    exclude_booking_id = request.GET.get('exclude_booking_id')  # ID бронирования для исключения из проверки
    
    if not service_variant_id or not specialist_id or not datetime_str:
        logger.warning(f"Missing parameters: service_variant_id={service_variant_id}, specialist_id={specialist_id}, datetime={datetime_str}")
        return JsonResponse({'error': 'Не указаны обязательные параметры'}, status=400)
    
    try:
        service_variant = get_object_or_404(ServiceVariant, id=service_variant_id)
        specialist = get_object_or_404(SpecialistProfile, id=specialist_id)
        
        # Парсим datetime (формат: YYYY-MM-DDTHH:MM в локальном времени)
        try:
            # Парсим как naive datetime (локальное время)
            naive_dt = datetime.datetime.strptime(datetime_str, '%Y-%m-%dT%H:%M')
            # Делаем aware используя текущую timezone Django
            start_datetime = timezone.make_aware(naive_dt)
        except ValueError:
            # Попробуем ISO формат
            try:
                start_datetime = timezone.datetime.fromisoformat(datetime_str.replace('Z', '+00:00'))
                if timezone.is_naive(start_datetime):
                    start_datetime = timezone.make_aware(start_datetime)
            except ValueError:
                logger.warning(f"Invalid datetime format: {datetime_str}")
                return JsonResponse({'error': 'Неверный формат даты и времени'}, status=400)
        
        # Получаем все кабинеты подходящего типа для услуги (без проверки конфликтов)
        service = service_variant.service
        required_cabinet_types = service.required_cabinet_types.all()
        valid_cabinets = Cabinet.objects.filter(
            cabinet_type__in=required_cabinet_types,
            is_active=True
        ).order_by('name')
        
        # Статус каждого кабинета в это время: свободен / занят / закрыт (занятый можно выбрать,
        # но сохранение потребует подтверждения конфликта).
        exclude = [int(exclude_booking_id)] if str(exclude_booking_id or '').isdigit() else []
        cabinets_data = []
        for cab in valid_cabinets:
            problems = slot_conflicts(start_datetime, service_variant, None, cab, exclude_ids=exclude)
            status_value = 'free'
            if any('закрыт' in p or 'отключён' in p for p in problems):
                status_value = 'closed'
            elif problems:
                status_value = 'busy'
            cabinets_data.append({'id': cab.id, 'name': cab.name, 'status': status_value,
                                  'note': ' '.join(problems)})
        cabinets_data.sort(key=lambda item: item['status'] != 'free')
        
        if not cabinets_data:
            logger.warning(f"No suitable cabinets for service {service_variant_id}")
            return JsonResponse({'error': 'Нет подходящих кабинетов для данной услуги'}, status=404)
        
        logger.debug(f"Returning {len(cabinets_data)} suitable cabinets for service")
        return JsonResponse({'cabinets': cabinets_data}, safe=False)
        
    except (ValueError, ServiceVariant.DoesNotExist, SpecialistProfile.DoesNotExist) as e:
        logger.error(f"Error getting available cabinets: {e}", exc_info=True)
        return JsonResponse({'error': 'Ошибка при получении доступных кабинетов'}, status=500)


@staff_required
@require_POST
def create_cabinet_closure_view(request):
    """
    Создание закрытия кабинета.
    """
    form = CabinetClosureForm(request.POST)
    if form.is_valid():
        closure = form.save(commit=False)
        closure.created_by = request.user
        closure.save()
        logger.info(
            "Cabinet closure created by %s: cabinet=%s, start=%s, end=%s",
            request.user.username,
            closure.cabinet_id,
            closure.start_time,
            closure.end_time,
        )
        return JsonResponse({
            'success': True,
            'message': 'Закрытие кабинета создано',
            'closure_id': closure.id,
        })

    logger.warning("Cabinet closure form invalid: %s", form.errors)
    return JsonResponse({'success': False, 'errors': form.errors}, status=400)


@staff_required
@require_POST
def delete_cabinet_closure_view(request, pk):
    """
    Удаление закрытия кабинета.
    """
    closure = get_object_or_404(CabinetClosure, pk=pk)
    closure.delete()
    logger.info(
        "Cabinet closure %s deleted by %s",
        pk,
        request.user.username,
    )
    return JsonResponse({'success': True, 'message': 'Закрытие кабинета удалено'})


# Calendar notes (technical / informational)
@staff_required
@require_POST
def create_calendar_note_view(request):
    """
    Создание технической записи в календаре.
    Если end_time не передан, по умолчанию start_time + 2 часа.
    """
    form = CalendarNoteForm(request.POST)
    if form.is_valid():
        note = form.save(commit=False)
        if not note.end_time and note.start_time:
            note.end_time = note.start_time + datetime.timedelta(hours=2)
        note.created_by = request.user
        note.save()
        logger.info(
            "Calendar note created by %s: pk=%s, start=%s",
            request.user.username, note.pk, note.start_time,
        )
        return JsonResponse({
            'success': True,
            'message': 'Заметка создана',
            'note_id': note.pk,
        })
    return JsonResponse({'success': False, 'errors': form.errors}, status=400)


@staff_required
def edit_calendar_note_view(request, pk):
    """
    Редактирование технической записи (GET — форма, POST — сохранение).
    """
    note = get_object_or_404(CalendarNote, pk=pk)
    if request.method == 'POST':
        form = CalendarNoteForm(request.POST, instance=note)
        if form.is_valid():
            form.save()
            logger.info("Calendar note %s updated by %s", pk, request.user.username)
            return JsonResponse({
                'success': True,
                'message': 'Заметка сохранена',
                'note_id': note.pk,
            })
        return JsonResponse({'success': False, 'errors': form.errors}, status=400)
    form = CalendarNoteForm(instance=note)
    html = render_to_string('booking/partials/calendar_note_form.html', {
        'form': form,
        'note': note,
        'is_edit': True,
    }, request=request)
    return JsonResponse({'html': html, 'note_id': note.pk})


@staff_required
@require_POST
def delete_calendar_note_view(request, pk):
    """Удаление технической записи."""
    note = get_object_or_404(CalendarNote, pk=pk)
    note.delete()
    logger.info("Calendar note %s deleted by %s", pk, request.user.username)
    return JsonResponse({'success': True, 'message': 'Заметка удалена'})


# Booking wizard views
@admin_required
def select_service_view(request):
    """
    Шаг 1: Выбор услуги и даты.
    """
    if request.method == 'GET':
        services_qs = ServiceVariant.objects.select_related('service').prefetch_related('service__required_cabinet_types').order_by('service__name', 'duration_minutes')
        services = list(services_qs)
        cabinets = list(Cabinet.objects.filter(is_active=True).select_related('cabinet_type').order_by('cabinet_type__name', 'name'))
        service_groups = build_service_variant_groups(services, cabinets)

        form = SelectServiceForm()
        form.fields['service_variant'].queryset = services_qs

        return render(request, 'booking/select_service.html', {
            'form': form,
            'service_groups': service_groups
        })
    return redirect('select_service')


@admin_required
def select_slot_view(request):
    """
    Шаг 2: Выбор доступного слота.
    """
    service_variant_id = request.GET.get('service_variant')
    date_str = request.GET.get('date')
    
    if not service_variant_id or not date_str:
        return redirect('select_service')
    
    if not str(service_variant_id).isdigit():
        return redirect('select_service')
    service_variant = get_object_or_404(ServiceVariant, id=service_variant_id)
    try:
        date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        messages.error(request, 'Неверная дата')
        return redirect('select_service')

    # Используем функцию поиска слотов из utils.py
    available_slots = find_available_slots(date, service_variant)
    
    # Группируем слоты по специалистам
    slots_by_specialist = {}
    for slot in available_slots:
        specialist = slot['specialist']
        if specialist.id not in slots_by_specialist:
            slots_by_specialist[specialist.id] = {
                'specialist': specialist,
                'slots': []
            }
        slots_by_specialist[specialist.id]['slots'].append(slot)
    
    # Преобразуем в список и сортируем по имени специалиста
    grouped_slots = sorted(slots_by_specialist.values(), key=lambda x: x['specialist'].full_name)
    
    context = {
        'slots': available_slots,  # Оставляем для обратной совместимости
        'grouped_slots': grouped_slots,  # Новая структура для группировки
        'form_data': request.GET,
        'service_variant': service_variant,
        'date': date,
        # Данные гостя из неудачной попытки — чтобы не вводить заново.
        'draft': request.session.pop(WIZARD_DRAFT_KEY, {}),
    }
    return render(request, 'booking/select_slot.html', context)


WIZARD_DRAFT_KEY = 'booking_wizard_draft'


@admin_required
@require_POST
def create_booking_view(request):
    """
    Шаг 3: создание бронирования. Любая ошибка возвращает на шаг выбора слота
    (та же услуга и дата) с сохранёнными гостем, комнатой и комментарием.
    """
    draft = {
        'guest_name': ' '.join((request.POST.get('guest_name') or '').split()),
        'guest_room_number': (request.POST.get('guest_room_number') or '').strip(),
        'comment': (request.POST.get('comment') or '').strip(),
    }
    service_variant_id = request.POST.get('service_variant') or ''

    def back(message):
        request.session[WIZARD_DRAFT_KEY] = draft
        messages.error(request, message)
        selected = (request.POST.get('selected_slot') or '').split('|')[0]
        date_part = selected[:10] if len(selected) >= 10 else ''
        if service_variant_id.isdigit() and date_part:
            return redirect(f"{reverse('select_slot')}?service_variant={service_variant_id}&date={date_part}")
        return redirect('select_service')

    if len(draft['guest_name']) < 2:
        return back('Укажите имя гостя (минимум 2 символа).')
    if len(draft['guest_name']) > 200:
        return back('Имя гостя слишком длинное (максимум 200 символов).')
    if len(draft['guest_room_number']) > 20:
        return back('Номер комнаты слишком длинный (максимум 20 символов).')

    try:
        parts = (request.POST.get('selected_slot') or '').split('|')
        start_time = timezone.datetime.fromisoformat(parts[0])
        if timezone.is_naive(start_time):
            start_time = timezone.make_aware(start_time)
        specialist_id = int(parts[1])
        cabinet_id = int(parts[2]) if len(parts) >= 3 and parts[2] else None
        service_variant = ServiceVariant.objects.select_related('service').get(id=int(service_variant_id))
        specialist = SpecialistProfile.objects.get(id=specialist_id)
    except (ValueError, IndexError, TypeError, ServiceVariant.DoesNotExist, SpecialistProfile.DoesNotExist):
        return back('Выберите время и специалиста.')

    with transaction.atomic():
        lock_slot(specialist_id=specialist_id, cabinet_id=cabinet_id)
        # Повторная проверка под блокировкой: две одновременные отправки не создадут две брони.
        slot = next((item for item in find_available_slots(timezone.localtime(start_time).date(), service_variant)
                     if item['specialist'].id == specialist_id and item['start_time'] == start_time), None)
        if slot is None:
            return back('Это время уже занято или недоступно — выберите другой слот.')
        free_ids = [cab.id for cab in slot.get('available_cabinets', [])]
        if cabinet_id is None:
            cabinet_id = free_ids[0] if free_ids else None
        if cabinet_id not in free_ids:
            return back('Выбранный кабинет занят в это время — выберите другой.')
        try:
            booking = Booking.objects.create(
                guest_name=draft['guest_name'],
                guest_room_number=draft['guest_room_number'],
                comment=draft['comment'],
                service_variant=service_variant,
                specialist=specialist,
                cabinet_id=cabinet_id,
                start_time=start_time,
                created_by=request.user,
                status='confirmed'
            )
        except SpecialistUnavailableError as error:
            return back(error.message)
        log_booking_action(
            booking=booking,
            action='created',
            user=request.user,
            message=f'Создано бронирование для гостя {booking.guest_name}',
            request=request
        )

    request.session.pop(WIZARD_DRAFT_KEY, None)
    messages.success(request, 'Бронирование успешно создано')
    return redirect('calendar')


# Booking detail view
@admin_required
def booking_detail_view(request, pk):
    """
    Детальная страница бронирования с возможностью редактирования
    """
    booking = get_object_or_404(Booking, pk=pk)
    
    ajax_request = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    if request.method == 'POST':
        form = BookingEditForm(request.POST, instance=booking)
    else:
        form = BookingEditForm(instance=booking)

    context = {
        'booking': booking,
        'form': form,
        'form_action': reverse('booking_detail', args=[booking.pk]),
        'calendar_url': reverse('calendar'),
        'back_url': reverse('calendar'),
        'validate_url': reverse('validate_booking_edit', args=[booking.pk]),
        'logs_url': reverse('booking_logs', args=[booking.pk]),
        'available_cabinets_url': reverse('available_cabinets'),
        'specialists_url': reverse('specialists_for_service'),
        'delete_url': reverse('booking_delete', args=[booking.pk]),
        'show_back_button': not ajax_request,
        'submit_via_ajax': ajax_request,
        'show_delete_button': ajax_request,
    }
    if booking.series:
        context['series'] = booking.series
        context['series_count'] = booking.series.bookings.count()
    else:
        context['series'] = None
        context['series_count'] = 0

    if request.method == 'POST':
        if form.is_valid():
            # Проверяем наличие предупреждений о конфликтах
            conflicts_warning = form.cleaned_data.get('conflicts_warning')
            
            updated_booking = form.save(commit=False)
            recurrence_payload = form.cleaned_data.get('recurrence_payload')
            recurrence_enabled = form.cleaned_data.get('recurrence_enabled')
            apply_scope = form.cleaned_data.get('apply_scope') or 'single'

            if not booking.series and recurrence_payload:
                apply_scope = 'series'

            try:
                # Сохраняем старые значения для логирования
                old_booking = Booking.objects.get(pk=booking.pk)
                
                if apply_scope == 'series':
                    message_text, series_warning = handle_series_booking_update(
                        booking=booking,
                        updated_booking=updated_booking,
                        recurrence_payload=recurrence_payload,
                        user=request.user,
                        old_booking=old_booking,
                        force=bool(form.cleaned_data.get('confirm_conflicts')),
                        request=request,
                    )
                    if series_warning:
                        conflicts_warning = series_warning
                    action = 'series_updated'
                else:
                    message_text = handle_single_booking_update(
                        booking=booking,
                        updated_booking=updated_booking,
                        recurrence_enabled=recurrence_enabled,
                        user=request.user
                    )
                    action = 'updated'
                
                # Получаем обновленное бронирование
                booking.refresh_from_db()
                
                # Определяем изменения
                old_values, new_values = get_booking_changes(old_booking, booking)
                
                # Определяем тип изменений для более детального сообщения
                changes = []
                if old_values.get('start_time') != new_values.get('start_time'):
                    changes.append('время')
                if old_values.get('specialist_id') != new_values.get('specialist_id'):
                    changes.append('специалист')
                if old_values.get('cabinet_id') != new_values.get('cabinet_id'):
                    changes.append('кабинет')
                if old_values.get('service_variant_id') != new_values.get('service_variant_id'):
                    changes.append('услуга')
                if old_values.get('status') != new_values.get('status'):
                    changes.append('статус')
                    action = 'status_changed'
                if old_values.get('guest_name') != new_values.get('guest_name'):
                    changes.append('имя гостя')
                
                change_text = ', '.join(changes) if changes else 'данные'
                log_message = f'Обновлено бронирование: изменено {change_text}'
                
                # Логируем обновление
                log_booking_action(
                    booking=booking,
                    action=action,
                    user=request.user,
                    message=log_message,
                    old_values=old_values if old_values else None,
                    new_values=new_values if new_values else None,
                    request=request
                )

                logger.info(f"Booking {booking.id} updated by {request.user.username} scope={apply_scope}")
                
                # Показываем предупреждение если есть конфликты
                if conflicts_warning:
                    if ajax_request:
                        return JsonResponse({
                            'success': True, 
                            'message': message_text,
                            'warning': conflicts_warning
                        })
                    messages.warning(request, f'{message_text}. Внимание: {conflicts_warning}')
                else:
                    if ajax_request:
                        return JsonResponse({'success': True, 'message': message_text})
                    messages.success(request, message_text)
                
                return redirect('calendar')

            except SeriesConflictError as conflict_error:
                form.add_error(None, 'Конфликты в датах серии:\n' + str(conflict_error))
                form.show_conflict_confirm = True
                if ajax_request:
                    context['form'] = form
                    html = render_to_string('booking/partials/booking_edit_form.html', context, request=request)
                    return JsonResponse({'success': False, 'html': html, 'code': 'booking_conflict'}, status=409)
                messages.error(request, 'Конфликты в датах серии — подтвердите сохранение в форме.')
            except (RecurrenceError, SeriesRuleError, SpecialistUnavailableError) as recur_error:
                error_message = getattr(recur_error, 'message', None) or str(recur_error)
                logger.warning(f"Recurrence error for booking {booking.id}: {error_message}")
                if ajax_request:
                    context['form'] = form
                    html = render_to_string('booking/partials/booking_edit_form.html', context, request=request)
                    return JsonResponse({'success': False, 'html': html, 'error': error_message}, status=400)
                messages.error(request, error_message)
            except Exception as e:
                logger.error(f"Error updating booking {booking.id}: {e}", exc_info=True)
                if ajax_request:
                    context['form'] = form
                    html = render_to_string('booking/partials/booking_edit_form.html', context, request=request)
                    return JsonResponse({'success': False, 'html': html, 'error': 'Ошибка при обновлении бронирования. Попробуйте еще раз.'}, status=500)
                messages.error(request, 'Ошибка при обновлении бронирования. Попробуйте еще раз.')
        else:
            logger.warning(f"Form validation errors for booking {booking.id}: {form.errors}")
            if ajax_request:
                context['form'] = form
                html = render_to_string('booking/partials/booking_edit_form.html', context, request=request)
                return JsonResponse({'success': False, 'html': html, 'errors': form.errors}, status=400)
            messages.error(request, 'Ошибка при обновлении бронирования. Проверьте введенные данные.')
    
    if ajax_request and request.method == 'GET':
        html = render_to_string('booking/partials/booking_edit_form.html', context, request=request)
        return JsonResponse({'success': True, 'html': html})

    context['show_delete_button'] = False
    return render(request, 'booking/booking_detail.html', context)


@admin_required
def validate_booking_edit_view(request, pk):
    """
    AJAX endpoint для валидации редактирования бронирования без сохранения
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Только POST запросы'}, status=405)
    
    booking = get_object_or_404(Booking, pk=pk)
    
    try:
        # Получаем данные из запроса
        start_datetime_str = request.POST.get('start_datetime')
        service_variant_id = request.POST.get('service_variant')
        specialist_id = request.POST.get('specialist')
        cabinet_id = request.POST.get('cabinet')
        
        if not all([start_datetime_str, service_variant_id, specialist_id, cabinet_id]):
            return JsonResponse({
                'valid': False,
                'error': 'Не указаны все обязательные поля'
            }, status=400)
        
        # Парсим datetime
        try:
            naive_dt = datetime.datetime.strptime(start_datetime_str, '%Y-%m-%dT%H:%M')
            if timezone.is_naive(naive_dt):
                start_time = timezone.make_aware(naive_dt)
            else:
                start_time = naive_dt
        except ValueError:
            return JsonResponse({
                'valid': False,
                'error': 'Неверный формат даты и времени'
            }, status=400)
        
        # Получаем объекты
        service_variant = get_object_or_404(ServiceVariant, id=service_variant_id)
        specialist = get_object_or_404(SpecialistProfile, id=specialist_id)
        cabinet = get_object_or_404(Cabinet, id=cabinet_id)

        # Нерабочее время специалиста — это запрет, а не предупреждение
        # (если время/специалист/услуга меняются — как и при сохранении).
        slot_changed = (
            booking.start_time != start_time
            or booking.specialist_id != specialist.id
            or booking.service_variant_id != service_variant.id
        )
        if slot_changed:
            reason = unavailability_reason(specialist, start_time, service_variant.duration_minutes)
            if reason:
                return JsonResponse({'valid': False, 'error': reason, 'code': 'specialist_unavailable'})

        # Проверяем конфликты (только для предупреждения, не блокируем)
        conflicts = check_booking_conflicts(
            start_time=start_time,
            service_variant=service_variant,
            specialist=specialist,
            cabinet=cabinet,
            exclude_booking_id=booking.id
        )
        if conflicts and not slot_changed:
            conflicts['specialist_not_available'] = False
        
        # Формируем предупреждение если есть конфликты, но не блокируем
        warning = None
        if conflicts:
            conflict_messages = []
            if conflicts.get('specialist_busy'):
                conflict_messages.append('Специалист занят в это время')
            if conflicts.get('cabinet_busy'):
                conflict_messages.append('Кабинет занят в это время')
            if conflicts.get('specialist_not_available'):
                conflict_messages.append('Специалист не работает в это время')
            if conflicts.get('cabinet_not_available'):
                conflict_messages.append('Кабинет недоступен в это время')
            
            warning = '; '.join(conflict_messages) if conflict_messages else 'Выбранное время имеет конфликты'
        
        # Проверяем что специалист может выполнять услугу
        service = service_variant.service
        if not specialist.services_can_perform.filter(id=service.id).exists():
            return JsonResponse({
                'valid': False,
                'error': 'Выбранный специалист не может выполнять данную услугу'
            })
        
        # Проверяем что кабинет подходит для услуги
        required_cabinet_types = service.required_cabinet_types.all()
        if cabinet.cabinet_type not in required_cabinet_types:
            return JsonResponse({
                'valid': False,
                'error': 'Выбранный кабинет не подходит для данной услуги'
            })
        
        response_data = {
            'valid': True,
            'message': 'Данные валидны'
        }
        
        # Добавляем предупреждение если есть конфликты
        if warning:
            response_data['warning'] = warning
            response_data['conflicts'] = conflicts
        
        return JsonResponse(response_data)
        
    except Exception as e:
        logger.error(f"Error validating booking edit {pk}: {e}", exc_info=True)
        return JsonResponse({
            'valid': False,
            'error': 'Ошибка при проверке данных'
        }, status=500)


@admin_required
def booking_logs_view(request, pk):
    """
    API endpoint для получения логов бронирования
    """
    booking = get_object_or_404(Booking, pk=pk)
    
    from .models import BookingLog
    logs = BookingLog.objects.filter(booking=booking).select_related('user').order_by('-created_at')[:50]
    
    logs_data = []
    for log in logs:
        logs_data.append({
            'id': log.id,
            'action': log.action,
            'action_display': log.get_action_display(),
            'message': log.message,
            'user': log.user.username if log.user else 'Система',
            'user_full_name': log.user.get_full_name() if log.user and hasattr(log.user, 'get_full_name') else (log.user.username if log.user else 'Система'),
            'created_at': timezone.localtime(log.created_at).strftime('%d.%m.%Y %H:%M:%S'),
            'ip_address': str(log.ip_address) if log.ip_address else None,
            'old_values': log.old_values,
            'new_values': log.new_values,
        })
    
    return JsonResponse({
        'success': True,
        'logs': logs_data,
        'count': len(logs_data)
    })


@admin_required
def quick_create_booking_view(request):
    """
    Быстрое создание бронирования через AJAX (модальное окно)
    """
    if request.method == 'POST':
        form = QuickBookingForm(request.POST)
        if form.is_valid():
            try:
                # Получаем данные из формы
                service_variant = form.cleaned_data['service_variant']
                specialist = form.cleaned_data['specialist']
                guest_name = form.cleaned_data['guest_name']
                guest_room_number = form.cleaned_data.get('guest_room_number', '')
                comment = (form.cleaned_data.get('comment') or '').strip()
                start_datetime = form.cleaned_data['start_datetime']
                
                # Убеждаемся, что дата timezone-aware
                if timezone.is_naive(start_datetime):
                    start_datetime = timezone.make_aware(start_datetime)
                
                # Используем время из формы напрямую (без проверки слотов)
                final_start_time = start_datetime
                
                logger.info(f"Quick booking attempt: date={timezone.localtime(start_datetime).date()}, time={timezone.localtime(start_datetime).time()}, specialist={specialist.id}, service={service_variant.id}")
                
                # Определяем кабинет
                selected_cabinet = form.cleaned_data.get('cabinet')
                service = service_variant.service
                required_cabinet_types = service.required_cabinet_types.all()
                
                if selected_cabinet:
                    # Проверяем что выбранный кабинет подходит для услуги
                    if selected_cabinet.cabinet_type not in required_cabinet_types:
                        return JsonResponse({
                            'error': 'Выбранный кабинет не подходит для данной услуги'
                        }, status=400)
                    cabinet = selected_cabinet
                else:
                    # Кабинет не выбран — берём первый СВОБОДНЫЙ подходящий; если свободных нет,
                    # первый подходящий (это станет конфликтом, требующим подтверждения).
                    cabinet = free_cabinet(final_start_time, service_variant) or Cabinet.objects.filter(
                        cabinet_type__in=required_cabinet_types,
                        is_active=True
                    ).order_by('id').first()

                    if not cabinet:
                        return JsonResponse({
                            'error': 'Нет доступных кабинетов для данной услуги'
                        }, status=400)

                force = request.POST.get('force') == '1'
                recurrence_payload = form.cleaned_data.get('recurrence_payload')

                if not recurrence_payload:
                    reason = unavailability_reason(specialist, final_start_time, service_variant.duration_minutes)
                    if reason:
                        return _unavailable_json(reason)

                with transaction.atomic():
                    lock_slot(specialist_id=specialist.pk, cabinet_id=cabinet.pk)
                    if recurrence_payload:
                        series = build_series_from_payload(
                            start_time=final_start_time,
                            recurrence_payload=recurrence_payload,
                            created_by=request.user
                        )
                        occurrences = series.generate_datetimes()
                        if not occurrences:
                            return JsonResponse({
                                'error': 'Не удалось построить расписание повторов'
                            }, status=400)
                        series_block = _occurrences_unavailability(occurrences, specialist, service_variant)
                        if series_block:
                            return _unavailable_json(series_block)

                        found = series_conflicts(occurrences, service_variant, specialist, cabinet)
                        if found and not force:
                            return _conflict_json(found, f'Конфликты в {len(found)} из {len(occurrences)} дат серии')
                        conflict_warning = None
                        if found:
                            conflict_warning = 'Создано несмотря на конфликты:\n' + conflicts_text(found)

                        series.save()
                        created_bookings = []
                        for index, start_dt in enumerate(occurrences, start=1):
                            booking = Booking.objects.create(
                                guest_name=guest_name,
                                guest_room_number=guest_room_number,
                                comment=comment,
                                service_variant=service_variant,
                                specialist=specialist,
                                cabinet=cabinet,
                                start_time=start_dt,
                                created_by=request.user,
                                status='confirmed',
                                series=series,
                                sequence=index
                            )
                            created_bookings.append(booking)

                        created_count = len(created_bookings)
                        logger.info(f"Created booking series #{series.id} with {created_count} items by {request.user.username}")
                        
                        # Логируем создание серии
                        for position, booking in enumerate(created_bookings, start=1):
                            log_booking_action(
                                booking=booking,
                                action='series_created',
                                user=request.user,
                                message=f'Создано бронирование в серии ({position} из {created_count})',
                                request=request
                            )
                        
                        response_data = {
                            'success': True,
                            'message': f'Создано {created_count} повторяющихся бронирований',
                            'booking_id': created_bookings[0].id,
                            'series_id': series.id
                        }
                        # Добавляем предупреждение если есть конфликты
                        if conflict_warning:
                            response_data['warning'] = conflict_warning
                        return JsonResponse(response_data)
                    else:
                        found = slot_conflicts(final_start_time, service_variant, specialist, cabinet)
                        if found and not force:
                            return _conflict_json(found, 'Есть конфликты')
                        booking = Booking.objects.create(
                            guest_name=guest_name,
                            guest_room_number=guest_room_number,
                            comment=comment,
                            service_variant=service_variant,
                            specialist=specialist,
                            cabinet=cabinet,
                            start_time=final_start_time,
                            created_by=request.user,
                            status='confirmed'
                        )
                        
                        # Логируем создание
                        log_booking_action(
                            booking=booking,
                            action='created',
                            user=request.user,
                            message=f'Быстрое создание бронирования для гостя {guest_name}',
                            request=request
                        )
                        
                        logger.info(f"Quick booking created: {booking.id} by {request.user.username}")
                        return JsonResponse({
                            'success': True,
                            'message': 'Бронирование успешно создано',
                            'booking_id': booking.id
                        })
                
            except SpecialistUnavailableError as e:
                return _unavailable_json(e.message)
            except Exception as e:
                logger.error(f"Error creating quick booking: {e}", exc_info=True)
                import traceback
                logger.error(traceback.format_exc())
                return JsonResponse({'error': f'Ошибка при создании бронирования: {str(e)}'}, status=500)
        else:
            logger.error(f"Form validation errors: {form.errors}")
            return JsonResponse({'error': 'Неверные данные формы', 'errors': form.errors}, status=400)
    
    return JsonResponse({'error': 'Метод не поддерживается'}, status=405)


@admin_required
@require_POST
def duplicate_booking_view(request):
    """
    Дублирование одиночного бронирования на новую дату и время.
    """
    booking_id = request.POST.get('booking_id')
    start_datetime_str = request.POST.get('start_datetime')

    if not booking_id or not start_datetime_str:
        return JsonResponse({'success': False, 'error': 'Не переданы обязательные параметры'}, status=400)

    try:
        original_booking = Booking.objects.select_related(
            'service_variant',
            'specialist',
            'cabinet'
        ).get(pk=booking_id)
    except Booking.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Бронирование не найдено'}, status=404)

    if original_booking.series_id:
        return JsonResponse({
            'success': False,
            'error': 'Нельзя копировать бронирования, входящие в серию'
        }, status=400)

    try:
        if 'T' in start_datetime_str and len(start_datetime_str) == 16:
            naive_dt = datetime.datetime.strptime(start_datetime_str, '%Y-%m-%dT%H:%M')
            target_start = timezone.make_aware(naive_dt)
        else:
            iso_str = start_datetime_str.replace('Z', '+00:00')
            target_start = timezone.datetime.fromisoformat(iso_str)
            if timezone.is_naive(target_start):
                target_start = timezone.make_aware(target_start)
            target_start = timezone.localtime(target_start)
            naive_local = timezone.localtime(target_start).replace(tzinfo=None)
            target_start = timezone.make_aware(naive_local)
    except ValueError:
        return JsonResponse({'success': False, 'error': 'Неверный формат даты'}, status=400)

    reason = unavailability_reason(
        original_booking.specialist, target_start, original_booking.service_variant.duration_minutes
    )
    if reason:
        return _unavailable_json(reason)

    force = request.POST.get('force') == '1'
    conflict_warning = None

    try:
        with transaction.atomic():
            lock_slot(specialist_id=original_booking.specialist_id, cabinet_id=original_booking.cabinet_id)
            found = slot_conflicts(target_start, original_booking.service_variant,
                                   original_booking.specialist, original_booking.cabinet)
            if found and not force:
                return _conflict_json(found, 'Копия не создана — есть конфликты')
            if found:
                conflict_warning = 'Скопировано несмотря на конфликты:\n' + conflicts_text(found)
            # Копия — новая запись: статус «Подтверждено» (не «Оплачено»/«Выполнено» оригинала).
            duplicated_booking = Booking.objects.create(
                guest=original_booking.guest,
                guest_name=original_booking.guest_name,
                guest_room_number=original_booking.guest_room_number,
                comment=original_booking.comment,
                service_variant=original_booking.service_variant,
                specialist=original_booking.specialist,
                cabinet=original_booking.cabinet,
                start_time=target_start,
                created_by=request.user,
                status='confirmed'
            )
            
            # Логируем копирование
            log_booking_action(
                booking=duplicated_booking,
                action='duplicated',
                user=request.user,
                message=f'Скопировано из бронирования #{original_booking.id}',
                request=request
            )
            
            # Логируем в оригинальное бронирование
            log_booking_action(
                booking=original_booking,
                action='duplicated',
                user=request.user,
                message=f'Создана копия: бронирование #{duplicated_booking.id}',
                request=request
            )
    except SpecialistUnavailableError as exc:
        return _unavailable_json(exc.message)
    except Exception as exc:
        logger.error(
            f"Unable to duplicate booking #{original_booking.id}: {exc}",
            exc_info=True
        )
        return JsonResponse({'success': False, 'error': 'Не удалось создать копию бронирования'}, status=500)

    logger.info(
        "Booking duplicated: %s -> %s by %s",
        original_booking.id,
        duplicated_booking.id,
        request.user.username
    )

    response_data = {
        'success': True,
        'message': 'Бронирование скопировано',
        'booking_id': duplicated_booking.id
    }
    
    # Добавляем предупреждение если есть конфликты
    if conflict_warning:
        response_data['warning'] = conflict_warning
    
    return JsonResponse(response_data)


@admin_required
@require_POST
def update_booking_time_view(request):
    """
    Обновление времени бронирования через AJAX (drag & drop)
    """
    try:
        booking_id = request.POST.get('booking_id')
        start_datetime_str = request.POST.get('start_datetime')
        
        if not booking_id or not start_datetime_str:
            return JsonResponse({'error': 'Не указаны обязательные параметры'}, status=400)
        
        # Получаем бронирование
        booking = get_object_or_404(Booking, pk=booking_id)
        
        # Парсим дату (может быть в ISO формате с Z или без)
        try:
            # Пробуем парсить как naive datetime (локальное время) - формат YYYY-MM-DDTHH:MM
            if 'T' in start_datetime_str and len(start_datetime_str) == 16:
                naive_dt = datetime.datetime.strptime(start_datetime_str, '%Y-%m-%dT%H:%M')
                new_start_time = timezone.make_aware(naive_dt)
            else:
                # Пробуем ISO формат (может быть с Z или timezone offset)
                iso_str = start_datetime_str.replace('Z', '+00:00')
                new_start_time = timezone.datetime.fromisoformat(iso_str)
                if timezone.is_naive(new_start_time):
                    new_start_time = timezone.make_aware(new_start_time)
                # Конвертируем UTC в локальное время
                new_start_time = timezone.localtime(new_start_time)
                # Делаем aware снова для работы с БД (сохраняем локальное время)
                naive_local = timezone.localtime(new_start_time).replace(tzinfo=None)
                new_start_time = timezone.make_aware(naive_local)
            
            logger.debug(f"Parsed datetime: {start_datetime_str} -> {new_start_time} (local: {timezone.localtime(new_start_time)})")
        except ValueError as e:
            logger.error(f"Invalid datetime format in update_booking_time_view: {start_datetime_str}, error: {e}")
            return JsonResponse({'error': 'Неверный формат даты и времени'}, status=400)

        # Нерабочее время специалиста — жёсткий запрет (в отличие от конфликтов).
        reason = unavailability_reason(booking.specialist, new_start_time, booking.service_variant.duration_minutes)
        if reason:
            return _unavailable_json(reason)

        force = request.POST.get('force') == '1'
        conflict_warning = None
        # Сохраняем старое время для логирования
        old_start_time = booking.start_time
        
        with transaction.atomic():
            lock_slot(specialist_id=booking.specialist_id, cabinet_id=booking.cabinet_id)
            found = slot_conflicts(new_start_time, booking.service_variant, booking.specialist, booking.cabinet,
                                   exclude_ids=[booking.pk])
            if found and not force:
                return _conflict_json(found, 'Время не изменено — есть конфликты')
            if found:
                conflict_warning = 'Перенесено несмотря на конфликты:\n' + conflicts_text(found)
            booking.start_time = new_start_time
            booking.save()
        
        # Логируем изменение времени
        log_booking_action(
            booking=booking,
            action='time_changed',
            user=request.user,
            message=f'Время изменено с {timezone.localtime(old_start_time).strftime("%d.%m.%Y %H:%M")} на {timezone.localtime(new_start_time).strftime("%d.%m.%Y %H:%M")}',
            old_values={'start_time': old_start_time.isoformat()},
            new_values={'start_time': new_start_time.isoformat()},
            request=request
        )
        
        logger.info(f"Booking time updated: {booking.id} by {request.user.username}, new time: {new_start_time}")
        
        response_data = {
            'success': True,
            'message': 'Время бронирования успешно изменено'
        }
        
        # Добавляем предупреждение если есть конфликты
        if conflict_warning:
            response_data['warning'] = conflict_warning
        
        return JsonResponse(response_data)
        
    except SpecialistUnavailableError as e:
        return _unavailable_json(e.message)
    except (ValueError, TypeError) as e:
        logger.error(f"Error updating booking time: {e}", exc_info=True)
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)
    except Exception as e:
        logger.error(f"Error updating booking time: {e}", exc_info=True)
        return JsonResponse({'error': 'Ошибка при обновлении времени'}, status=500)


# Delete booking view
@method_decorator(admin_required, name='dispatch')
class BookingDeleteView(DeleteView):
    """Удаление бронирования"""
    model = Booking
    template_name = 'booking/booking_confirm_delete.html'
    success_url = reverse_lazy('calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        booking = self.object
        series = booking.series
        if series:
            context['series'] = series
            context['series_count'] = series.bookings.count()
        else:
            context['series'] = None
            context['series_count'] = 0
        return context

    def form_valid(self, form):
        """
        Django 4+ вызывает form_valid() (а не delete()) для POST — раньше логика удаления
        в delete() не выполнялась: терялись серия, автор и причина.
        """
        from .booking_service import delete_booking

        booking = self.object
        scope = self.request.POST.get('scope', 'single')
        reason = self.request.POST.get('deletion_reason', '')
        count = delete_booking(booking, user=self.request.user, reason=reason, scope=scope, request=self.request)
        if count > 1:
            messages.success(self.request, f'Удалена серия из {count} бронирований')
        else:
            messages.success(self.request, 'Бронирование удалено')
        return redirect(self.get_success_url())


# Manage schedules view
@admin_required
def manage_schedules_view(request):
    """
    Старая страница управления графиками. Редактирование графика теперь только на странице
    «Рабочее время» специалиста (с проверкой броней и журналом) — перенаправляем туда.
    """
    specialist_id = request.GET.get('specialist') or request.POST.get('specialist')
    if specialist_id and str(specialist_id).isdigit():
        specialist = get_object_or_404(SpecialistProfile, id=specialist_id)
        return redirect('specialist_working_hours', specialist_id=specialist.id)
    return redirect('specialists_overview')


def _schedule_conflict_json(error):
    first = error.bookings[0]
    return JsonResponse({
        'success': False,
        'code': 'schedule_conflict',
        'error': (f'Изменение не сохранено: {len(error.bookings)} записей окажутся в нерабочем времени '
                  f'(например, {timezone.localtime(first[0].start_time):%d.%m.%Y %H:%M}). '
                  'Сначала перенесите эти записи.'),
    }, status=409)


@admin_required
@require_POST
def copy_schedule_view(request):
    """Копирование недельного графика от одного специалиста к другому (через проверку броней)."""
    from .schedule_service import ScheduleConflictError, copy_weekly_schedule

    source_specialist_id = request.POST.get('source_specialist_id')
    target_specialist_id = request.POST.get('target_specialist_id')
    if not source_specialist_id or not target_specialist_id:
        return JsonResponse({'error': 'Не указаны специалисты'}, status=400)
    if source_specialist_id == target_specialist_id:
        return JsonResponse({'error': 'Нельзя копировать расписание к самому себе'}, status=400)

    source_specialist = get_object_or_404(SpecialistProfile, id=source_specialist_id)
    target_specialist = get_object_or_404(SpecialistProfile, id=target_specialist_id)
    try:
        changed = copy_weekly_schedule(source_specialist, target_specialist, request.user)
    except ScheduleConflictError as error:
        return _schedule_conflict_json(error)
    return JsonResponse({
        'success': True,
        'message': 'Расписание скопировано' if changed else 'Расписание уже совпадает',
    })


@admin_required
@require_POST
def apply_template_view(request):
    """Применение шаблона расписания к специалисту (через проверку броней)."""
    from .schedule_service import ScheduleConflictError, apply_template

    specialist_id = request.POST.get('specialist_id')
    template_id = request.POST.get('template_id')
    if not specialist_id or not template_id:
        return JsonResponse({'error': 'Не указаны специалист или шаблон'}, status=400)
    specialist = get_object_or_404(SpecialistProfile, id=specialist_id)
    template = get_object_or_404(ScheduleTemplate, id=template_id)
    try:
        applied_count = apply_template(specialist, template, request.user)
    except ScheduleConflictError as error:
        return _schedule_conflict_json(error)
    return JsonResponse({
        'success': True,
        'message': f'Шаблон "{template.name}" успешно применен ({applied_count} дней)'
    })


# Reports view
@admin_required
def reports_view(request):
    """
    Страница отчетов.
    """
    form = ReportForm(request.GET or None)
    service_popularity = None
    specialist_load = None
    guest_statistics = None
    guest_bookings = {}
    guest_bookings_js = {}

    if form.is_valid():
        start = form.cleaned_data['start_date']
        end = form.cleaned_data['end_date']
        specialist = form.cleaned_data.get('specialist')

        # Фильтр для всех запросов по дате (показываем все бронирования в диапазоне дат)
        # Включаем все статусы кроме отмененных
        bookings_filter = Booking.objects.filter(
            start_time__date__range=[start, end]
        ).exclude(status='canceled')

        if specialist:
            bookings_filter = bookings_filter.filter(specialist=specialist)

        service_popularity = bookings_filter.values('service_variant__service__name').annotate(
            count=Count('id')
        ).order_by('-count')

        specialist_load_qs = bookings_filter.values('specialist__full_name').annotate(
            total_duration=Sum('service_variant__duration_minutes')
        ).order_by('-total_duration')

        specialist_load = []
        for item in specialist_load_qs:
            minutes = item.get('total_duration') or 0
            if minutes >= 60:
                hours = minutes // 60
                remaining_minutes = minutes % 60
                if remaining_minutes:
                    display = f"{hours} ч {remaining_minutes} мин"
                else:
                    display = f"{hours} ч"
            else:
                display = f"{minutes} мин"

            specialist_load.append({
                **item,
                'total_duration_display': display,
                'total_duration_minutes': minutes
            })

        # Статистика по гостям (группировка по Guest модели, с fallback на guest_name)
        try:
            # Разделяем бронирования на две группы: с guest и без guest
            bookings_with_guest = bookings_filter.filter(guest__isnull=False)
            bookings_without_guest = bookings_filter.filter(guest__isnull=True)
            
            # Группируем по guest для бронирований с Guest
            guest_stats_with_guest = bookings_with_guest.values('guest').annotate(
                visit_count=Count('id'),
                total_amount=Sum('service_variant__price'),
                total_duration=Sum('service_variant__duration_minutes'),
                first_visit=Min('start_time'),
                last_visit=Max('start_time'),
                room_number=Max('guest_room_number'),
            ).order_by('-total_amount')
            
            # Группируем по guest_name для бронирований без Guest (старые данные)
            guest_stats_without_guest = bookings_without_guest.values('guest_name').annotate(
                visit_count=Count('id'),
                total_amount=Sum('service_variant__price'),
                total_duration=Sum('service_variant__duration_minutes'),
                first_visit=Min('start_time'),
                last_visit=Max('start_time'),
                room_number=Max('guest_room_number'),
            ).order_by('-total_amount')
            
            # Получаем Guest объекты
            guest_ids = [item['guest'] for item in guest_stats_with_guest]
            guests_dict = {g.id: g for g in Guest.objects.filter(id__in=guest_ids).select_related()}
            
            # Список уникальных услуг по гостям
            services_per_guest = defaultdict(list)
            for booking in bookings_filter.select_related('guest', 'service_variant__service'):
                if booking.guest:
                    guest_key = booking.guest.id
                else:
                    guest_key = f"name_{booking.guest_name}"  # Префикс для различения
                
                service_name = booking.service_variant.service.name if booking.service_variant else None
                if service_name and service_name not in services_per_guest[guest_key]:
                    services_per_guest[guest_key].append(service_name)

            guest_statistics = []
            
            # Обрабатываем гостей с Guest записью
            for item in guest_stats_with_guest:
                guest_id = item['guest']
                guest_obj = guests_dict.get(guest_id)
                if not guest_obj:
                    continue
                
                minutes = item.get('total_duration') or 0
                if minutes >= 60:
                    hours = minutes // 60
                    remaining_minutes = minutes % 60
                    if remaining_minutes:
                        duration_display = f"{hours} ч {remaining_minutes} мин"
                    else:
                        duration_display = f"{hours} ч"
                else:
                    duration_display = f"{minutes} мин"

                total = item.get('total_amount') or Decimal('0')
                count = item.get('visit_count') or 0
                avg_check = (total / count) if count else Decimal('0')

                first = item.get('first_visit')
                last = item.get('last_visit')
                first_local = timezone.localtime(first) if first else None
                last_local = timezone.localtime(last) if last else None

                # Собираем все варианты имен для этого гостя (для индикации объединения)
                name_variants = set(
                    bookings_filter.filter(guest=guest_obj)
                    .values_list('guest_name', flat=True)
                    .distinct()
                )
                name_variants.add(guest_obj.display_name)
                
                guest_statistics.append({
                    'guest_name': guest_obj.display_name,
                    'guest_id': guest_id,
                    'guest_obj': guest_obj,
                    'name_variants': sorted(name_variants) if len(name_variants) > 1 else None,
                    'is_merged': len(name_variants) > 1,
                    'room_number': (item.get('room_number') or '').strip() or None,
                    'visit_count': count,
                    'total_amount': total,
                    'avg_check': avg_check,
                    'total_duration_minutes': minutes,
                    'total_duration_display': duration_display,
                    'first_visit': first_local,
                    'last_visit': last_local,
                    'services': sorted(services_per_guest.get(guest_id, [])),
                })
            
            # Обрабатываем гостей без Guest записи (старые данные)
            for item in guest_stats_without_guest:
                minutes = item.get('total_duration') or 0
                if minutes >= 60:
                    hours = minutes // 60
                    remaining_minutes = minutes % 60
                    if remaining_minutes:
                        duration_display = f"{hours} ч {remaining_minutes} мин"
                    else:
                        duration_display = f"{hours} ч"
                else:
                    duration_display = f"{minutes} мин"

                total = item.get('total_amount') or Decimal('0')
                count = item.get('visit_count') or 0
                avg_check = (total / count) if count else Decimal('0')

                first = item.get('first_visit')
                last = item.get('last_visit')
                first_local = timezone.localtime(first) if first else None
                last_local = timezone.localtime(last) if last else None

                guest_name = item.get('guest_name') or 'Без имени'
                guest_key = f"name_{guest_name}"

                guest_statistics.append({
                    'guest_name': guest_name,
                    'guest_id': None,
                    'guest_obj': None,
                    'name_variants': None,
                    'is_merged': False,
                    'room_number': (item.get('room_number') or '').strip() or None,
                    'visit_count': count,
                    'total_amount': total,
                    'avg_check': avg_check,
                    'total_duration_minutes': minutes,
                    'total_duration_display': duration_display,
                    'first_visit': first_local,
                    'last_visit': last_local,
                    'services': sorted(services_per_guest.get(guest_key, [])),
                })
            
            # Сортируем по total_amount
            guest_statistics.sort(key=lambda x: x['total_amount'], reverse=True)

            # Детали бронирований по каждому гостю (для аккордеона)
            guest_bookings = {}
            guest_bookings_js = {}
            for g in guest_statistics:
                gname = g['guest_name']
                guest_id = g.get('guest_id')
                
                # Фильтруем по guest (если есть) или по guest_name
                if guest_id:
                    bookings_qs = bookings_filter.filter(guest_id=guest_id).select_related(
                        'service_variant', 'service_variant__service',
                        'specialist', 'cabinet', 'guest'
                    ).order_by('start_time')
                else:
                    bookings_qs = bookings_filter.filter(guest_name=gname).select_related(
                        'service_variant', 'service_variant__service',
                        'specialist', 'cabinet'
                    ).order_by('start_time')
                blist = [
                    {
                        'id': b.id,
                        'date': timezone.localtime(b.start_time).date(),
                        'time': timezone.localtime(b.start_time).time(),
                        'service_name': b.service_variant.service.name,
                        'service_variant': str(b.service_variant),
                        'specialist': b.specialist.full_name,
                        'cabinet': b.cabinet.name,
                        'status': b.get_status_display(),
                        'price': b.service_variant.price,
                        'duration_minutes': b.service_variant.duration_minutes,
                        'guest_room_number': (b.guest_room_number or '').strip() or None,
                    }
                    for b in bookings_qs
                ]
                guest_bookings[gname] = blist
                g['bookings'] = blist
                guest_bookings_js[gname] = [
                    {
                        'id': x['id'],
                        'date': x['date'].isoformat(),
                        'time': x['time'].strftime('%H:%M'),
                        'service_name': x['service_name'],
                        'service_variant': x['service_variant'],
                        'specialist': x['specialist'],
                        'cabinet': x['cabinet'],
                        'status': x['status'],
                        'price': str(x['price']),
                        'duration_minutes': x['duration_minutes'],
                        'guest_room_number': x['guest_room_number'],
                    }
                    for x in blist
                ]
        except Exception as e:
            logger.error(f"Ошибка при вычислении статистики по гостям: {e}", exc_info=True)
            guest_statistics = []
            guest_bookings = {}
            guest_bookings_js = {}
            messages.warning(request, 'Не удалось загрузить статистику по гостям. Пожалуйста, попробуйте еще раз.')

    return render(request, 'booking/reports.html', {
        'form': form,
        'service_popularity': service_popularity,
        'specialist_load': specialist_load,
        'guest_statistics': guest_statistics,
        'guest_bookings': guest_bookings if form.is_valid() else {},
        'guest_bookings_js': guest_bookings_js,
        'has_filters': form.is_valid()
    })


@admin_required
def download_report_view(request):
    """
    Скачивание отчета по бронированиям в формате CSV
    """
    form = ReportForm(request.GET or None)
    
    if not form.is_valid():
        messages.error(request, 'Неверные параметры отчета')
        return redirect('reports')
    
    start = form.cleaned_data['start_date']
    end = form.cleaned_data['end_date']
    specialist = form.cleaned_data.get('specialist')
    
    # Получаем бронирования с фильтрацией (показываем все бронирования кроме отмененных)
    # Используем фильтрацию по датам - берем все бронирования в диапазоне дат
    bookings_query = Booking.objects.filter(
        start_time__date__range=[start, end]
    ).exclude(status='canceled').select_related(
        'service_variant', 'service_variant__service',
        'specialist', 'cabinet'
    ).order_by('start_time')
    
    if specialist:
        bookings_query = bookings_query.filter(specialist=specialist)
    
    # Создаем CSV ответ
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    
    # Формируем имя файла
    filename_parts = [f'otchet_{start.strftime("%Y-%m-%d")}_{end.strftime("%Y-%m-%d")}']
    if specialist:
        filename_parts.append(specialist.full_name.replace(' ', '_'))
    filename = '_'.join(filename_parts) + '.csv'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    # Настраиваем CSV writer с поддержкой UTF-8 BOM для Excel
    response.write('\ufeff')  # UTF-8 BOM для корректного отображения в Excel
    writer = csv.writer(response, delimiter=';')
    
    # Заголовки
    headers = [
        'Дата',
        'Время начала',
        'Время окончания',
        'Гость',
        'Номер комнаты',
        'Процедура',
        'Длительность (мин)',
        'Стоимость',
        'Специалист',
        'Кабинет',
        'Статус'
    ]
    writer.writerow(headers)
    
    total_cost = Decimal('0')
    
    # Данные
    for booking in bookings_query:
        local_start = timezone.localtime(booking.start_time)
        local_end = timezone.localtime(booking.end_time)
        
        cost = booking.service_variant.price
        total_cost += cost
        
        row = [
            local_start.strftime('%d.%m.%Y'),
            local_start.strftime('%H:%M'),
            local_end.strftime('%H:%M'),
            booking.guest_name,
            booking.guest_room_number or '',
            str(booking.service_variant),
            booking.service_variant.duration_minutes,
            str(cost).replace('.', ','),  # Замена точки на запятую для Excel
            booking.specialist.full_name,
            booking.cabinet.name,
            booking.get_status_display()
        ]
        writer.writerow(row)
    
    # Итоговая строка
    writer.writerow([])  # Пустая строка
    writer.writerow(['ИТОГО:', '', '', '', '', '', '', str(total_cost).replace('.', ','), '', '', ''])
    
    logger.info(f"Report downloaded: period={start} to {end}, specialist={specialist.full_name if specialist else 'all'}, bookings={bookings_query.count()}")
    
    return response


@admin_required
def download_guest_report_view(request):
    """
    Скачивание отчета по конкретному гостю (или объединённым гостям) в формате CSV
    """
    form = ReportForm(request.GET or None)
    
    if not form.is_valid():
        messages.error(request, 'Неверные параметры отчета')
        return redirect('reports')
    
    start = form.cleaned_data['start_date']
    end = form.cleaned_data['end_date']
    guest_names_param = request.GET.get('guest_names', '')
    
    if not guest_names_param:
        messages.error(request, 'Не указаны имена гостей')
        return redirect('reports')
    
    # Парсим список имён гостей (могут быть объединённые через + или запятую)
    guest_names = [name.strip() for name in guest_names_param.replace('+', ',').split(',') if name.strip()]
    
    if not guest_names:
        messages.error(request, 'Не указаны имена гостей')
        return redirect('reports')
    
    # Получаем бронирования для указанных гостей
    bookings_query = Booking.objects.filter(
        start_time__date__range=[start, end],
        guest_name__in=guest_names
    ).exclude(status='canceled').select_related(
        'service_variant', 'service_variant__service',
        'specialist', 'cabinet'
    ).order_by('start_time')
    
    # Создаем CSV ответ
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    
    # Формируем имя файла
    guest_name_safe = '_'.join([name.replace(' ', '_')[:20] for name in guest_names[:2]])
    if len(guest_names) > 2:
        guest_name_safe += '_и_др'
    filename = f'otchet_gost_{guest_name_safe}_{start.strftime("%Y-%m-%d")}_{end.strftime("%Y-%m-%d")}.csv'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    # Настраиваем CSV writer с поддержкой UTF-8 BOM для Excel
    response.write('\ufeff')  # UTF-8 BOM для корректного отображения в Excel
    writer = csv.writer(response, delimiter=';')
    
    # Заголовки (дата, время, гость, услуга, специалист, стоимость)
    headers = [
        'Дата',
        'Время',
        'Гость',
        'Услуга',
        'Специалист',
        'Стоимость'
    ]
    writer.writerow(headers)
    
    total_cost = Decimal('0')
    
    # Данные
    for booking in bookings_query:
        local_start = timezone.localtime(booking.start_time)
        cost = booking.service_variant.price
        total_cost += cost
        
        row = [
            local_start.strftime('%d.%m.%Y'),
            local_start.strftime('%H:%M'),
            booking.guest_name,  # Имя гостя
            str(booking.service_variant),
            booking.specialist.full_name,
            str(cost).replace('.', ',')  # Замена точки на запятую для Excel
        ]
        writer.writerow(row)
    
    # Итоговая строка
    writer.writerow([])  # Пустая строка
    writer.writerow(['ИТОГО:', '', '', '', '', str(total_cost).replace('.', ',')])
    
    logger.info(f"Guest report downloaded: period={start} to {end}, guests={guest_names}, bookings={bookings_query.count()}")


@admin_required
def merge_guests_in_db_view(request):
    """
    API endpoint для объединения гостей в базе данных из отчетов.
    
    Принимает список имен гостей (guest_name) и объединяет их в одного гостя.
    """
    from .guest_utils import normalize_guest_name, merge_guests
    import json
    
    logger = logging.getLogger(__name__)
    
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Только POST запросы'}, status=405)
    
    try:
        data = json.loads(request.body)
        guest_names = data.get('guest_names', [])
        
        if not guest_names or not isinstance(guest_names, list) or len(guest_names) < 2:
            return JsonResponse({
                'success': False,
                'error': 'Необходимо указать минимум 2 имени гостя для объединения'
            }, status=400)
        
        # Находим Guest записи по именам
        guest_objects = []
        not_found_names = []
        
        for guest_name in guest_names:
            if not guest_name or not isinstance(guest_name, str):
                continue
            
            normalized = normalize_guest_name(guest_name.strip())
            if not normalized:
                continue
            
            try:
                # Ищем по normalized_name
                guest = Guest.objects.get(normalized_name=normalized)
                guest_objects.append(guest)
            except Guest.DoesNotExist:
                # Если не найден, пытаемся найти по display_name
                try:
                    guest = Guest.objects.get(display_name=guest_name.strip())
                    guest_objects.append(guest)
                except Guest.DoesNotExist:
                    not_found_names.append(guest_name)
        
        if len(guest_objects) < 2:
            return JsonResponse({
                'success': False,
                'error': f'Не найдено достаточно гостей для объединения. Найдено: {len(guest_objects)}, не найдено: {len(not_found_names)}',
                'not_found': not_found_names
            }, status=400)
        
        # Определяем основного гостя (с наибольшим количеством бронирований)
        guest_with_counts = []
        for guest in guest_objects:
            booking_count = Booking.objects.filter(guest=guest).count()
            guest_with_counts.append((guest, booking_count))
        
        # Сортируем по количеству бронирований (убывание)
        guest_with_counts.sort(key=lambda x: x[1], reverse=True)
        primary_guest = guest_with_counts[0][0]
        duplicate_guests = [g for g, _ in guest_with_counts[1:]]
        
        # Получаем выбранное имя (если указано)
        primary_display_name = data.get('primary_display_name')
        if not primary_display_name or not primary_display_name.strip():
            # Если не указано, используем имя основного гостя
            primary_display_name = primary_guest.display_name
        
        # Выполняем объединение
        try:
            with transaction.atomic():
                bookings_updated = merge_guests(primary_guest, duplicate_guests, primary_display_name)
                
                # Логируем действие
                logger.info(
                    f"User {request.user.username} merged {len(duplicate_guests)} guests into {primary_guest.display_name}. "
                    f"Bookings updated: {bookings_updated}"
                )
                
                return JsonResponse({
                    'success': True,
                    'message': f'Успешно объединено {len(duplicate_guests)} гостей с "{primary_guest.display_name}". Перенесено {bookings_updated} бронирований.',
                    'primary_guest': {
                        'id': primary_guest.id,
                        'display_name': primary_guest.display_name,
                    },
                    'merged_count': len(duplicate_guests),
                    'bookings_updated': bookings_updated,
                    'not_found': not_found_names if not_found_names else None
                })
        except Exception as e:
            logger.error(f"Error merging guests: {e}", exc_info=True)
            return JsonResponse({
                'success': False,
                'error': f'Ошибка при объединении гостей: {str(e)}'
            }, status=500)
            
    except json.JSONDecodeError:
        return JsonResponse({
            'success': False,
            'error': 'Неверный формат JSON'
        }, status=400)
    except Exception as e:
        logger.error(f"Unexpected error in merge_guests_in_db_view: {e}", exc_info=True)
        return JsonResponse({
            'success': False,
            'error': f'Неожиданная ошибка: {str(e)}'
        }, status=500)
    
    return response


def specialist_register_view(request):
    """Регистрация нового специалиста"""
    if request.user.is_authenticated:
        messages.info(request, 'Вы уже авторизованы. Для регистрации нового специалиста выйдите из системы.')
        return redirect('index')
    
    if request.method == 'POST':
        form = SpecialistRegistrationForm(request.POST)
        if form.is_valid():
            # Пользователь, группа и профиль создаются вместе: либо всё, либо ничего.
            with transaction.atomic():
                user = User.objects.create_user(
                    username=form.cleaned_data['username'],
                    email=form.cleaned_data['email'] or '',
                    password=form.cleaned_data['password1']
                )
                specialist_group, _ = Group.objects.get_or_create(name='Specialist')
                user.groups.add(specialist_group)
                SpecialistProfile.objects.create(
                    user=user,
                    full_name=form.cleaned_data['full_name']
                )
            
            messages.success(request, 'Регистрация успешна! Теперь вы можете войти в систему.')
            return redirect('login')
    else:
        form = SpecialistRegistrationForm()
    
    return render(request, 'registration/specialist_register.html', {
        'form': form
    })


def build_service_variant_groups(service_variants, cabinets):
    """Группирует варианты услуг по типам кабинетов с указанием доступных кабинетов."""
    cabinets_by_type = defaultdict(list)
    for cabinet in cabinets:
        cabinets_by_type[cabinet.cabinet_type_id].append(cabinet.name)
    for names in cabinets_by_type.values():
        names.sort(key=str.lower)

    groups = {}

    for variant in service_variants:
        cabinet_types = list(variant.service.required_cabinet_types.all())
        if cabinet_types:
            for cabinet_type in cabinet_types:
                key = ('type', cabinet_type.id)
                entry = groups.setdefault(key, {
                    'label': '',
                    'variants': []
                })
                if not entry['label']:
                    names = cabinets_by_type.get(cabinet_type.id, [])
                    entry['label'] = f"{cabinet_type.name} ({', '.join(names)})" if names else cabinet_type.name
                entry['variants'].append(variant)
        else:
            entry = groups.setdefault(('unassigned', None), {
                'label': 'Без привязки к кабинету',
                'variants': []
            })
            entry['variants'].append(variant)

    # Удаляем дубликаты, сохраняя порядок
    for entry in groups.values():
        seen = set()
        unique_variants = []
        for variant in entry['variants']:
            if variant.id not in seen:
                unique_variants.append(variant)
                seen.add(variant.id)
        entry['variants'] = unique_variants

    sorted_entries = sorted(
        groups.items(),
        key=lambda item: (item[0][0] == 'unassigned', item[1]['label'].lower())
    )

    return [entry for _, entry in sorted_entries]


# Deleted bookings views
def format_iso_datetime_str(iso_str):
    """Вспомогательная функция для форматирования ISO datetime строки"""
    if not iso_str:
        return "—"
    try:
        from datetime import datetime
        if isinstance(iso_str, str) and 'T' in iso_str:
            dt = datetime.fromisoformat(iso_str.replace('Z', '+00:00'))
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt)
            local_dt = timezone.localtime(dt)
            return local_dt.strftime('%d.%m.%Y %H:%M')
        return str(iso_str)
    except (ValueError, AttributeError, TypeError):
        return str(iso_str)


@admin_required
def deleted_bookings_view(request):
    """
    Список удаленных бронирований.
    """
    deleted_bookings = DeletedBooking.objects.all().select_related('deleted_by', 'restored_by')
    
    # Фильтры
    restored_filter = request.GET.get('restored', '')
    if restored_filter == 'yes':
        deleted_bookings = deleted_bookings.filter(restored=True)
    elif restored_filter == 'no':
        deleted_bookings = deleted_bookings.filter(restored=False)
    
    scope_filter = request.GET.get('scope', '')
    if scope_filter in ['single', 'series']:
        deleted_bookings = deleted_bookings.filter(deletion_scope=scope_filter)
    
    # Поиск
    search_query = request.GET.get('search', '')
    if search_query:
        deleted_bookings = deleted_bookings.filter(
            models.Q(booking_data__guest_name__icontains=search_query) |
            models.Q(booking_data__specialist_name__icontains=search_query) |
            models.Q(booking_data__cabinet_name__icontains=search_query)
        )
    
    # Пагинация
    from django.core.paginator import Paginator
    paginator = Paginator(deleted_bookings, 50)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    # Форматируем даты для каждого бронирования на текущей странице
    for deleted in page_obj:
        if deleted.booking_data and deleted.booking_data.get('start_time'):
            deleted.booking_data['start_time_formatted'] = format_iso_datetime_str(
                deleted.booking_data['start_time']
            )
    
    return render(request, 'booking/deleted_bookings_list.html', {
        'page_obj': page_obj,
        'restored_filter': restored_filter,
        'scope_filter': scope_filter,
        'search_query': search_query,
    })


@admin_required
def deleted_booking_detail_view(request, pk):
    """
    Детали удаленного бронирования.
    """
    deleted_booking = get_object_or_404(DeletedBooking, pk=pk)
    
    # Форматируем даты
    if deleted_booking.booking_data:
        if deleted_booking.booking_data.get('start_time'):
            deleted_booking.booking_data['start_time_formatted'] = format_iso_datetime_str(
                deleted_booking.booking_data['start_time']
            )
        if deleted_booking.booking_data.get('end_time'):
            from datetime import datetime
            end_time_str = deleted_booking.booking_data['end_time']
            try:
                if isinstance(end_time_str, str) and 'T' in end_time_str:
                    dt = datetime.fromisoformat(end_time_str.replace('Z', '+00:00'))
                    if timezone.is_naive(dt):
                        dt = timezone.make_aware(dt)
                    local_dt = timezone.localtime(dt)
                    deleted_booking.booking_data['end_time_formatted'] = local_dt.strftime('%H:%M')
                else:
                    deleted_booking.booking_data['end_time_formatted'] = str(end_time_str)
            except (ValueError, AttributeError, TypeError):
                deleted_booking.booking_data['end_time_formatted'] = str(end_time_str)
    
    # Проверяем конфликты для восстановления
    conflicts = None
    if not deleted_booking.restored:
        conflicts = check_restore_conflicts(
            deleted_booking.booking_data,
            deleted_booking.series_data
        )
    
    return render(request, 'booking/deleted_booking_detail.html', {
        'deleted_booking': deleted_booking,
        'conflicts': conflicts,
    })


@admin_required
@require_POST
def restore_booking_view(request, pk):
    """
    Восстановление удаленного бронирования.
    """
    deleted_booking = get_object_or_404(DeletedBooking, pk=pk)
    
    if deleted_booking.restored:
        messages.error(request, 'Бронирование уже было восстановлено ранее')
        return redirect('deleted_bookings')
    
    scope = request.POST.get('scope', 'single')
    
    force = request.POST.get('force') == '1'
    if scope == 'series' and deleted_booking.series_id:
        success, bookings, message = restore_series(deleted_booking.id, request.user, force=force)
    else:
        success, booking, message = restore_booking(deleted_booking.id, request.user, force=force)
        bookings = [booking] if booking else []
    
    if success:
        count = len(bookings)
        messages.success(request, f'{message}. Восстановлено бронирований: {count}')
        return redirect('calendar')
    else:
        messages.error(request, f'Не удалось восстановить: {message}')
        return redirect('deleted_booking_detail', pk=pk)


@admin_required
@require_POST
def permanently_delete_view(request, pk):
    """
    Окончательное удаление из архива.
    """
    deleted_booking = get_object_or_404(DeletedBooking, pk=pk)
    
    if deleted_booking.restored:
        messages.error(request, 'Нельзя удалить восстановленное бронирование')
        return redirect('deleted_booking_detail', pk=pk)
    
    booking_data = deleted_booking.booking_data or {}
    guest_name = booking_data.get('guest_name', 'Неизвестно')
    
    deleted_booking.delete()
    messages.success(request, f'Бронирование "{guest_name}" окончательно удалено из архива')
    
    return redirect('deleted_bookings')
