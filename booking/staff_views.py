"""Раздел «Сотрудники»: список, заявки, создание одним экраном, карточка, матрица услуг."""
import json

from django.contrib import messages
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.db.models import Count, Prefetch
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from . import staff_service as svc
from .decorators import admin_required
from .models import Service, SpecialistProfile
from .staff_forms import (
    StaffCreateForm,
    StaffPasswordForm,
    StaffProfileForm,
    StaffRoleForm,
    StaffServicesForm,
)

STATUS_FILTERS = [
    ('', 'Все'),
    ('pending', 'Заявки'),
    ('active', 'Работают'),
    ('inactive', 'Отключены'),
]


def _row(user, profile):
    """Строка списка: статус и готовность к записи (группы берутся из prefetch, без запросов на строку)."""
    is_admin = user.is_superuser or any(g.name in svc.ADMIN_GROUPS for g in user.groups.all())
    is_specialist = profile is not None and profile.status == SpecialistProfile.STATUS_ACTIVE
    in_specialist_group = any(g.name == 'Specialist' for g in user.groups.all())
    if not user.is_active:
        status = 'inactive'
    elif profile is not None and profile.status == SpecialistProfile.STATUS_PENDING:
        status = 'pending'
    elif not is_admin and not is_specialist and not (in_specialist_group and profile is None):
        status = 'inactive'  # роль снята: доступа к данным нет
    else:
        status = 'active'
    problems = []
    if status == 'active':
        if is_specialist:
            if not profile.services_count:
                problems.append('нет услуг')
            if not profile.schedule_days:
                problems.append('нет графика')
        elif in_specialist_group and profile is None:
            problems.append('в группе «Специалист», но без профиля')
        if not user.email:
            problems.append('нет email')
    return {
        'user': user,
        'profile': profile,
        'name': (profile.full_name if profile else '') or user.get_full_name() or user.username,
        'status': status,
        'is_admin': is_admin,
        'is_owner': user.is_superuser,
        'is_specialist': is_specialist,
        'role': svc.role_from_flags(is_admin, is_specialist),
        'problems': problems,
    }


def _load_rows():
    profiles = {
        p.user_id: p for p in SpecialistProfile.objects.prefetch_related('services_can_perform').annotate(
            services_count=Count('services_can_perform', distinct=True),
            schedule_days=Count('schedules', distinct=True),
        )
    }
    staff_ids = list(svc.staff_users().values_list('pk', flat=True))
    users = (User.objects.filter(pk__in=staff_ids)
             .prefetch_related(Prefetch('groups'))
             .order_by('username'))
    rows = [_row(u, profiles.get(u.pk)) for u in users]
    order = {'pending': 0, 'active': 1, 'inactive': 2}
    rows.sort(key=lambda r: (order[r['status']], r['name'].lower()))
    return rows


@admin_required
def staff_list_view(request):
    rows = _load_rows()
    status = request.GET.get('status', '')
    query = (request.GET.get('q') or '').strip().lower()
    counts = {key: sum(1 for r in rows if r['status'] == key) for key, _ in STATUS_FILTERS if key}
    counts[''] = len(rows)
    if status in counts and status:
        rows = [r for r in rows if r['status'] == status]
    if query:
        rows = [r for r in rows if query in r['name'].lower() or query in r['user'].username.lower()
                or query in (r['user'].email or '').lower()]
    filters = [(key, label, counts.get(key, 0)) for key, label in STATUS_FILTERS]
    return render(request, 'booking/staff/list.html', {
        'rows': rows, 'status': status, 'query': request.GET.get('q', ''), 'filters': filters,
    })


@sensitive_post_parameters('password1', 'password2')
@admin_required
def staff_create_view(request):
    form = StaffCreateForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        try:
            created = svc.create_staff(
                actor=request.user, username=data['username'], full_name=data['full_name'],
                email=data['email'], role=data['role'], services=data['services'],
                template=data['template'], password=data['password1'] or None,
            )
        except IntegrityError:
            form.add_error('username', 'Пользователь с таким логином уже существует.')
        except svc.StaffError as error:
            form.add_error(None, str(error))
        else:
            # Не редирект: временный пароль показываем один раз и не кладём в сообщения/cookie.
            response = render(request, 'booking/staff/created.html', {
                'created': created, 'login_url': request.build_absolute_uri(reverse('login')),
            })
            response['Cache-Control'] = 'no-store'
            return response
    return render(request, 'booking/staff/create.html', {'form': form})


def _detail_context(user, **extra):
    profile = svc.get_profile(user)
    row = _row(user, SpecialistProfile.objects.prefetch_related('services_can_perform').annotate(
        services_count=Count('services_can_perform', distinct=True),
        schedule_days=Count('schedules', distinct=True),
    ).filter(pk=profile.pk).first() if profile else None)
    context = {
        'staff': user,
        'row': row,
        'profile': profile,
        'role': svc.current_role(user),
        'profile_form': StaffProfileForm(initial={'full_name': row['name'], 'email': user.email}),
        'role_form': StaffRoleForm(initial={'role': svc.current_role(user) or svc.ROLE_SPECIALIST}),
        'services_form': StaffServicesForm(initial={
            'services': list(profile.services_can_perform.values_list('pk', flat=True)) if profile else []}),
        'password_form': StaffPasswordForm(user=user),
        'future_count': svc.future_bookings(profile).count() if profile else 0,
        'conflict_bookings': None,
        'tab': 'profile',
    }
    context.update(extra)
    return context


@sensitive_post_parameters('password1', 'password2')
@admin_required
def staff_detail_view(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    if request.method != 'POST':
        return render(request, 'booking/staff/detail.html',
                      _detail_context(user, tab=request.GET.get('tab', 'profile')))

    action = request.POST.get('action', '')
    profile = svc.get_profile(user)
    url = reverse('staff_detail', args=[user.pk])
    try:
        if action == 'profile':
            form = StaffProfileForm(request.POST)
            if not form.is_valid():
                return render(request, 'booking/staff/detail.html',
                              _detail_context(user, profile_form=form, tab='profile'))
            svc.update_profile(user, request.user, **form.cleaned_data)
            messages.success(request, 'Данные сохранены.')
            return redirect(url + '?tab=profile')
        if action == 'role':
            form = StaffRoleForm(request.POST)
            if not form.is_valid():
                return render(request, 'booking/staff/detail.html',
                              _detail_context(user, role_form=form, tab='access'))
            svc.set_role(user, form.cleaned_data['role'], request.user)
            messages.success(request, 'Роль изменена.')
            return redirect(url + '?tab=access')
        if action == 'services':
            if profile is None:
                messages.error(request, 'Сначала назначьте роль «Специалист».')
                return redirect(url + '?tab=access')
            form = StaffServicesForm(request.POST)
            if not form.is_valid():
                return render(request, 'booking/staff/detail.html',
                              _detail_context(user, services_form=form, tab='services'))
            affected = svc.set_services(profile, form.cleaned_data['services'], request.user)
            messages.success(request, 'Услуги сохранены.')
            if affected:
                messages.warning(request, f'Будущих записей на снятые услуги: {len(affected)}. '
                                          'Они остаются в календаре — проверьте их.')
            return redirect(url + '?tab=services')
        if action == 'password':
            form = StaffPasswordForm(request.POST, user=user)
            if not form.is_valid():
                return render(request, 'booking/staff/detail.html',
                              _detail_context(user, password_form=form, tab='access'))
            svc.set_password(user, form.cleaned_data['password1'], request.user)
            messages.success(request, 'Пароль изменён. Сообщите его сотруднику лично.')
            return redirect(url + '?tab=access')
        if action == 'deactivate':
            svc.deactivate(user, request.user)
            messages.success(request, 'Сотрудник отключён: вход закрыт, история и записи сохранены.')
            return redirect(url + '?tab=access')
        if action == 'activate':
            svc.activate(user, request.user)
            messages.success(request, 'Сотрудник снова может входить в систему.')
            return redirect(url + '?tab=access')
        if action == 'approve' and profile is not None:
            svc.approve(profile, request.user)
            messages.success(request, f'Заявка {profile.full_name} одобрена. Назначьте услуги и график.')
            return redirect(url + '?tab=services')
        if action == 'reject' and profile is not None:
            deleted = svc.reject(profile, request.user)
            messages.success(request, 'Заявка отклонена и удалена.' if deleted
                             else 'Заявка отклонена (у пользователя уже есть данные, поэтому он не удалён).')
            return redirect('staff_list')
    except svc.StaffConflictError as error:
        messages.error(request, str(error))
        return render(request, 'booking/staff/detail.html',
                      _detail_context(user, conflict_bookings=error.bookings, tab='access'))
    except svc.StaffError as error:
        messages.error(request, str(error))
        return redirect(url + '?tab=access')
    messages.error(request, 'Неизвестное действие.')
    return redirect(url)


@admin_required
def staff_services_matrix_view(request):
    profiles = list(
        SpecialistProfile.objects.active().select_related('user')
        .prefetch_related('services_can_perform').order_by('full_name')
    )
    services = list(Service.objects.order_by('name'))
    matrix = []
    for profile in profiles:
        own = {s.pk for s in profile.services_can_perform.all()}
        matrix.append({'profile': profile, 'cells': [(s, s.pk in own) for s in services]})
    totals = {s.pk: sum(1 for row in matrix for svc_, on in row['cells'] if on and svc_.pk == s.pk)
              for s in services}
    return render(request, 'booking/staff/matrix.html', {
        'services': services, 'matrix': matrix, 'totals': totals,
    })


@admin_required
@require_POST
def staff_service_toggle_view(request):
    try:
        payload = json.loads(request.body or b'{}')
        profile_id = int(payload['profile_id'])
        service_id = int(payload['service_id'])
        enabled = bool(payload['enabled'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Некорректный запрос'}, status=400)
    profile = get_object_or_404(SpecialistProfile, pk=profile_id)
    service = get_object_or_404(Service, pk=service_id)
    affected = svc.toggle_service(profile, service, enabled, request.user)
    result = {'ok': True, 'enabled': enabled}
    if affected:
        result['warning'] = (f'У {profile.full_name} будущих записей на «{service.name}»: {len(affected)}. '
                             'Они остаются в календаре. Чтобы вернуть услугу, снова отметьте её.')
    return JsonResponse(result)
