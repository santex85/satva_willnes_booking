"""
Страница «Мой график работы»: специалист сам задаёт недельные часы, перерывы,
выходные/отпуска и особые часы. Администратор открывает ту же страницу для любого специалиста.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import ScheduleExceptionForm, WeeklyScheduleForm
from .models import ScheduleChangeLog, SpecialistProfile, SpecialistScheduleException
from .permissions import is_admin_user
from .models import ScheduleTemplate
from .schedule_service import (
    ScheduleConflictError,
    add_exception,
    apply_template,
    copy_weekly_schedule,
    delete_exception,
    save_weekly_schedule,
    upcoming_days,
)


def _resolve_specialist(request, specialist_id):
    """Свой график — специалисту; чужой — только администратору."""
    if specialist_id is None:
        profile = SpecialistProfile.objects.filter(
            user=request.user, status=SpecialistProfile.STATUS_ACTIVE).first()
        if profile is None:
            raise PermissionDenied('Страница доступна специалистам')
        return profile, False
    if not is_admin_user(request.user):
        own = SpecialistProfile.objects.filter(
            user=request.user, pk=specialist_id, status=SpecialistProfile.STATUS_ACTIVE).exists()
        if not own:
            raise PermissionDenied
        return get_object_or_404(SpecialistProfile, pk=specialist_id), False
    return get_object_or_404(SpecialistProfile, pk=specialist_id), True


def _page_url(specialist, managed_by_admin):
    if managed_by_admin:
        return reverse('specialist_working_hours', args=[specialist.pk])
    return reverse('my_working_hours')


def _conflict_context(error):
    rows = []
    for booking, _reason in error.bookings[:20]:
        start = timezone.localtime(booking.start_time)
        rows.append({
            'when': f'{start:%d.%m.%Y %H:%M}',
            'service': str(booking.service_variant),
            'guest': booking.guest_name,
        })
    return {'rows': rows, 'more': max(0, len(error.bookings) - 20), 'total': len(error.bookings)}


@login_required
def working_hours_view(request, specialist_id=None):
    specialist, managed_by_admin = _resolve_specialist(request, specialist_id)
    weekly_form = WeeklyScheduleForm(specialist=specialist)
    exception_form = ScheduleExceptionForm()
    conflict = None

    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            if action == 'weekly':
                weekly_form = WeeklyScheduleForm(request.POST, specialist=specialist)
                if weekly_form.is_valid():
                    changed = save_weekly_schedule(specialist, weekly_form.cleaned_data['days'], request.user)
                    messages.success(request, 'График сохранён.' if changed else 'Изменений нет.')
                    return redirect(_page_url(specialist, managed_by_admin))
            elif action == 'apply_template' and managed_by_admin:
                template = get_object_or_404(ScheduleTemplate, pk=request.POST.get('template_id') or 0)
                apply_template(specialist, template, request.user)
                messages.success(request, f'Шаблон «{template.name}» применён.')
                return redirect(_page_url(specialist, managed_by_admin))
            elif action == 'copy_from' and managed_by_admin:
                source = get_object_or_404(SpecialistProfile, pk=request.POST.get('source_id') or 0)
                if source.pk == specialist.pk:
                    messages.error(request, 'Нельзя скопировать график у самого себя.')
                else:
                    changed = copy_weekly_schedule(source, specialist, request.user)
                    messages.success(request, f'График скопирован у {source.full_name}.' if changed
                                     else 'График уже совпадает.')
                return redirect(_page_url(specialist, managed_by_admin))
            elif action == 'add_exception':
                exception_form = ScheduleExceptionForm(request.POST)
                if exception_form.is_valid():
                    fields = exception_form.model_fields()
                    duplicate = specialist.schedule_exceptions.filter(**{
                        k: v for k, v in fields.items() if k != 'comment'
                    }).exists()
                    if duplicate:
                        exception_form.add_error(None, 'Такое исключение уже добавлено.')
                    else:
                        add_exception(specialist, request.user, **fields)
                        if fields['kind'] == SpecialistScheduleException.KIND_HOURS:
                            messages.success(request, 'Особые часы сохранены: в эти даты запись возможна '
                                                      'только в указанное время.')
                        else:
                            messages.success(request, 'Сохранено. Ресепшн не сможет записать гостей на это время.')
                        return redirect(_page_url(specialist, managed_by_admin))
        except ScheduleConflictError as error:
            conflict = _conflict_context(error)

    today = timezone.localdate()
    context = {
        'specialist': specialist,
        'managed_by_admin': managed_by_admin,
        'weekly_form': weekly_form,
        'exception_form': exception_form,
        'conflict': conflict,
        'exceptions': specialist.schedule_exceptions.filter(end_date__gte=today).order_by('start_date', 'start_time'),
        'upcoming': upcoming_days(specialist, days=14),
        'logs': ScheduleChangeLog.objects.filter(specialist=specialist).select_related('user')[:20],
        'weekly_missing': not specialist.schedules.exists(),
        'schedule_templates': ScheduleTemplate.objects.order_by('name') if managed_by_admin else [],
        'copy_sources': (SpecialistProfile.objects.exclude(pk=specialist.pk).filter(schedules__isnull=False)
                         .distinct().order_by('full_name') if managed_by_admin else []),
    }
    return render(request, 'booking/working_hours.html', context, status=409 if conflict else 200)


@login_required
@require_POST
def delete_schedule_exception_view(request, pk):
    exc = get_object_or_404(SpecialistScheduleException.objects.select_related('specialist'), pk=pk)
    specialist, managed_by_admin = _resolve_specialist(
        request, exc.specialist_id if is_admin_user(request.user) else None
    )
    if specialist.pk != exc.specialist_id:
        raise PermissionDenied
    try:
        delete_exception(exc, request.user)
        messages.success(request, 'Исключение удалено.')
    except ScheduleConflictError as error:
        examples = ', '.join(
            f'{timezone.localtime(b.start_time):%d.%m %H:%M} ({b.guest_name})' for b, _ in error.bookings[:3]
        )
        who = 'перенесите' if managed_by_admin else 'попросите администратора перенести'
        messages.error(
            request,
            f'Нельзя удалить: без этого исключения {len(error.bookings)} записей окажутся в нерабочем времени '
            f'({examples}). Сначала {who} эти записи.',
        )
    return redirect(_page_url(specialist, managed_by_admin))
