"""
Операции с сотрудниками для раздела «Сотрудники» и Staff API.

Роли (две):
- Администратор — группа Admin (или SuperAdmin, или суперпользователь);
- Специалист — активный SpecialistProfile.
Пользователь может быть и тем и другим.

Каждая операция выполняется в одной транзакции и записывается в журнал Django-админки
(история объекта «Пользователь»). Сотрудники и профили никогда не удаляются, если у них есть
брони: вместо удаления — отключение (вход запрещён, из записи скрыт, история и брони сохраняются).

Статус профиля: pending — заявка; active — специалист; inactive — роль «Специалист» снята.
Отключение сотрудника (вход запрещён) — это user.is_active=False, статус профиля при этом
не меняется, поэтому «Включить» возвращает ровно то, что было.
"""
import logging
import secrets
from dataclasses import dataclass, field

from django.contrib.admin.models import CHANGE, DELETION, LogEntry
from django.contrib.auth.models import Group, User
from django.db import transaction
from django.utils import timezone

from .models import Booking, ScheduleChangeLog, Service, SpecialistProfile, UserApiKey
from .permissions import is_admin_user

logger = logging.getLogger(__name__)

ROLE_SPECIALIST = 'specialist'
ROLE_ADMIN = 'admin'
ROLE_BOTH = 'admin_specialist'
ROLE_CHOICES = [
    (ROLE_SPECIALIST, 'Специалист'),
    (ROLE_ADMIN, 'Администратор'),
    (ROLE_BOTH, 'Администратор и специалист'),
]
ADMIN_GROUPS = ('Admin', 'SuperAdmin')


class StaffError(Exception):
    """Операция невозможна; сообщение показывается пользователю."""


class StaffConflictError(StaffError):
    """Операция затронула бы будущие брони (они перечислены в bookings)."""

    def __init__(self, message, bookings):
        super().__init__(message)
        self.bookings = bookings


@dataclass
class CreatedStaff:
    user: User
    profile: SpecialistProfile | None
    # repr=False: пароль не попадёт в логи и отчёты об ошибках с локальными переменными.
    generated_password: str | None = field(default=None, repr=False)


def role_includes_specialist(role):
    return role in (ROLE_SPECIALIST, ROLE_BOTH)


def role_includes_admin(role):
    return role in (ROLE_ADMIN, ROLE_BOTH)


def get_profile(user):
    return SpecialistProfile.objects.filter(user=user).first()


def role_from_flags(is_admin, is_specialist):
    if is_admin and is_specialist:
        return ROLE_BOTH
    if is_admin:
        return ROLE_ADMIN
    if is_specialist:
        return ROLE_SPECIALIST
    return ''


def current_role(user):
    """Роль пользователя: '' если роли нет. Заявка (pending) — ещё не специалист."""
    profile = get_profile(user)
    specialist = profile is not None and profile.status == SpecialistProfile.STATUS_ACTIVE
    return role_from_flags(is_admin_user(user), specialist)


def staff_users():
    """Все, кто относится к персоналу: администраторы, специалисты (любой статус), члены группы Specialist."""
    return (User.objects
            .filter(is_superuser=True)
            .union(User.objects.filter(groups__name__in=ADMIN_GROUPS + ('Specialist',)))
            .union(User.objects.filter(specialistprofile__isnull=False)))


def future_bookings(profile):
    """Будущие (ещё не закончившиеся) неотменённые брони специалиста."""
    if profile is None:
        return Booking.objects.none()
    return (Booking.objects
            .filter(specialist=profile, end_time__gt=timezone.now())
            .exclude(status__in=Booking.NON_BLOCKING_STATUSES)
            .select_related('service_variant__service', 'cabinet')
            .order_by('start_time'))


def _log(actor, user, message, flag=CHANGE):
    """Запись в историю пользователя в Django-админке и в лог приложения."""
    logger.info('staff: %s -> %s: %s', getattr(actor, 'username', None), user.username, message)
    if actor is None or not getattr(actor, 'pk', None):
        return
    LogEntry.objects.log_actions(
        user_id=actor.pk,
        queryset=User.objects.filter(pk=user.pk),
        action_flag=flag,
        change_message=message,
        single_object=True,
    )


def _check_actor_may_manage(actor, user):
    """
    Владельца (суперпользователя) и учётки с доступом к Django-админке (is_staff или личные права)
    меняет только суперпользователь: иначе через такую учётку можно было бы получить права владельца.
    """
    if actor is None or actor.is_superuser:
        return
    if user.is_superuser:
        raise StaffError('Учётную запись владельца может изменить только он сам.')
    if user.is_staff or user.user_permissions.exists():
        raise StaffError('У этой учётной записи есть доступ к Django-админке — изменить её может только владелец.')


def _lock_profile(profile):
    """Профиль блокируется, и брони к специалисту создаются только после завершения операции."""
    if profile is None:
        return None
    from .booking_service import lock_slot
    lock_slot(specialist_id=profile.pk)
    return SpecialistProfile.objects.select_for_update().get(pk=profile.pk)


def _set_groups(user, role):
    admin_group, _ = Group.objects.get_or_create(name='Admin')
    specialist_group, _ = Group.objects.get_or_create(name='Specialist')
    if role_includes_admin(role):
        user.groups.add(admin_group)
    else:
        user.groups.remove(*Group.objects.filter(name__in=ADMIN_GROUPS))
        if not user.is_superuser and (user.is_staff or user.user_permissions.exists()):
            # Без роли администратора не остаётся и доступа к Django-админке.
            user.is_staff = False
            user.save(update_fields=['is_staff'])
            user.user_permissions.clear()
    if role_includes_specialist(role):
        user.groups.add(specialist_group)
    else:
        user.groups.remove(specialist_group)


def generate_password():
    # 12 символов без похожих (0/O, 1/l): удобно продиктовать сотруднику.
    alphabet = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(12))


@transaction.atomic
def create_staff(*, actor, username, full_name, email='', role=ROLE_SPECIALIST, services=(), template=None,
                 password=None):
    """
    Создать сотрудника одним действием: пользователь, роль, профиль, услуги и график по шаблону.
    Если пароль не задан — генерируется временный и возвращается (показать один раз).
    """
    generated = None
    if not password:
        password = generated = generate_password()
    if role_includes_admin(role) and actor is not None and not is_admin_user(actor):
        raise StaffError('Назначать администраторов может только администратор.')
    user = User.objects.create_user(username=username, email=email or '', password=password,
                                    first_name=(full_name or '')[:150])
    _set_groups(user, role)
    profile = None
    if role_includes_specialist(role):
        profile = SpecialistProfile.objects.create(user=user, full_name=full_name,
                                                   status=SpecialistProfile.STATUS_ACTIVE)
        profile.services_can_perform.set(services)
        if template is not None:
            from .schedule_service import apply_template
            apply_template(profile, template, actor)
    _log(actor, user, f'Создан сотрудник «{full_name}», роль: {dict(ROLE_CHOICES)[role]}')
    return CreatedStaff(user=user, profile=profile, generated_password=generated)


@transaction.atomic
def approve(profile, actor):
    profile = SpecialistProfile.objects.select_for_update().get(pk=profile.pk)
    if profile.status != SpecialistProfile.STATUS_PENDING:
        raise StaffError('Заявка уже рассмотрена.')
    profile.status = SpecialistProfile.STATUS_ACTIVE
    profile.save(update_fields=['status'])
    user = profile.user
    user.groups.add(Group.objects.get_or_create(name='Specialist')[0])
    _log(actor, user, 'Заявка одобрена')
    return profile


@transaction.atomic
def reject(profile, actor):
    """
    Отклонить заявку. Пользователь без каких-либо данных удаляется (логин освобождается);
    если с ним уже что-то связано — профиль закрывается, а вход отключается (кроме администраторов).
    Возвращает True, если пользователь удалён.
    """
    profile = SpecialistProfile.objects.select_for_update().get(pk=profile.pk)
    if profile.status != SpecialistProfile.STATUS_PENDING:
        raise StaffError('Заявка уже рассмотрена.')
    user = profile.user
    _check_actor_may_manage(actor, user)
    is_admin = user.is_superuser or is_admin_user(user)
    has_data = (Booking.objects.filter(specialist=profile).exists()
                or profile.schedules.exists()
                or profile.schedule_exceptions.exists()
                or ScheduleChangeLog.objects.filter(specialist=profile).exists()
                or is_admin or user.is_staff)
    if has_data:
        profile.status = SpecialistProfile.STATUS_INACTIVE
        profile.save(update_fields=['status'])
        user.groups.remove(*Group.objects.filter(name='Specialist'))
        if not is_admin:
            user.is_active = False
            user.save(update_fields=['is_active'])
        _log(actor, user, 'Заявка отклонена' + ('' if is_admin else ', вход отключён'))
        return False
    # Запись в журнал до удаления: в истории останется, кто и какую заявку удалил.
    _log(actor, user, f'Заявка «{profile.full_name}» отклонена, пользователь удалён', flag=DELETION)
    user.delete()  # профиль удаляется каскадом; броней, графика и журнала у такой заявки нет
    return True


@transaction.atomic
def set_role(user, role, actor):
    """Сменить роль. Снятие роли специалиста не удаляет профиль, а закрывает его (брони остаются)."""
    _check_actor_may_manage(actor, user)
    if actor is not None and actor.pk == user.pk and not role_includes_admin(role):
        raise StaffError('Нельзя снять с себя роль администратора: попросите другого администратора.')
    if user.is_superuser and not role_includes_admin(role):
        raise StaffError('Владелец (суперпользователь) всегда администратор — эту роль снять нельзя.')
    profile = _lock_profile(get_profile(user))
    if role_includes_specialist(role):
        if profile is None:
            profile = SpecialistProfile.objects.create(
                user=user, full_name=user.get_full_name() or user.username,
                status=SpecialistProfile.STATUS_ACTIVE)
        elif profile.status == SpecialistProfile.STATUS_PENDING:
            raise StaffError('Это заявка на регистрацию — сначала одобрите или отклоните её.')
        elif profile.status != SpecialistProfile.STATUS_ACTIVE:
            profile.status = SpecialistProfile.STATUS_ACTIVE
            profile.save(update_fields=['status'])
    elif profile is not None and profile.status == SpecialistProfile.STATUS_ACTIVE:
        bookings = list(future_bookings(profile)[:50])
        if bookings:
            raise StaffConflictError(
                'У специалиста есть будущие записи. Перенесите их на других специалистов или отмените, '
                'затем снимите роль.', bookings)
        profile.status = SpecialistProfile.STATUS_INACTIVE
        profile.save(update_fields=['status'])
    _set_groups(user, role)
    _log(actor, user, f'Роль: {dict(ROLE_CHOICES)[role]}')
    return profile


@transaction.atomic
def update_profile(user, actor, *, full_name, email):
    _check_actor_may_manage(actor, user)
    changes = []
    if (user.email or '') != (email or ''):
        user.email = email or ''
        changes.append('email')
    if full_name:
        # Полное имя хранится целиком в first_name (last_name очищается, иначе фамилия удваивалась бы).
        user.first_name = full_name[:150]
        user.last_name = ''
    user.save(update_fields=['email', 'first_name', 'last_name'])
    profile = get_profile(user)
    if profile is not None and full_name and profile.full_name != full_name:
        profile.full_name = full_name
        profile.save(update_fields=['full_name'])
        changes.append('имя')
    if changes:
        _log(actor, user, 'Изменено: ' + ', '.join(changes))


def _services_changed(profile, actor, added, removed):
    if not (added or removed):
        return []
    names = dict(Service.objects.filter(pk__in=set(added) | set(removed)).values_list('pk', 'name'))
    parts = []
    if added:
        parts.append('добавлены: ' + ', '.join(sorted(names[i] for i in added)))
    if removed:
        parts.append('сняты: ' + ', '.join(sorted(names[i] for i in removed)))
    _log(actor, profile.user, 'Услуги — ' + '; '.join(parts))
    if not removed:
        return []
    return list(future_bookings(profile).filter(service_variant__service_id__in=removed)[:50])


@transaction.atomic
def set_services(profile, services, actor):
    """Назначить услуги. Возвращает будущие брони на услуги, которые сняты (для предупреждения)."""
    profile = SpecialistProfile.objects.select_for_update().get(pk=profile.pk)
    new_ids = {s.pk if isinstance(s, Service) else int(s) for s in services}
    old_ids = set(profile.services_can_perform.values_list('pk', flat=True))
    profile.services_can_perform.set(new_ids)
    return _services_changed(profile, actor, new_ids - old_ids, old_ids - new_ids)


@transaction.atomic
def toggle_service(profile, service, enabled, actor):
    """Одна отметка матрицы: add/remove без перезаписи остальных (параллельные клики не мешают друг другу)."""
    profile = SpecialistProfile.objects.select_for_update().get(pk=profile.pk)
    has = profile.services_can_perform.filter(pk=service.pk).exists()
    if enabled and not has:
        profile.services_can_perform.add(service)
        return _services_changed(profile, actor, {service.pk}, set())
    if not enabled and has:
        profile.services_can_perform.remove(service)
        return _services_changed(profile, actor, set(), {service.pk})
    return []


@transaction.atomic
def deactivate(user, actor):
    """
    Отключить сотрудника: вход, API-ключи и токены перестают работать, из записи скрыт,
    история и брони сохраняются. Нельзя, если у специалиста есть будущие записи.
    """
    if actor is not None and actor.pk == user.pk:
        raise StaffError('Нельзя отключить самого себя.')
    _check_actor_may_manage(actor, user)
    profile = _lock_profile(get_profile(user))
    bookings = list(future_bookings(profile)[:50])
    if bookings:
        raise StaffConflictError(
            'У сотрудника есть будущие записи. Перенесите их на других специалистов или отмените, '
            'затем отключите сотрудника.', bookings)
    user.is_active = False
    user.save(update_fields=['is_active'])
    revoked = _revoke_credentials(user)
    _log(actor, user, 'Сотрудник отключён' + (f', отозвано API-ключей: {revoked}' if revoked else ''))


@transaction.atomic
def activate(user, actor):
    """Вернуть вход. Роль и статус профиля не меняются (заявка остаётся заявкой)."""
    _check_actor_may_manage(actor, user)
    user.is_active = True
    user.save(update_fields=['is_active'])
    _log(actor, user, 'Сотрудник снова активен')


@transaction.atomic
def set_password(user, password, actor):
    _check_actor_may_manage(actor, user)
    user.set_password(password)
    user.save(update_fields=['password'])
    revoked = _revoke_credentials(user)
    _log(actor, user, 'Пароль изменён администратором'
         + (f', отозвано API-ключей: {revoked}' if revoked else ''))


def _revoke_credentials(user):
    """Отозвать API-ключи и refresh-токены пользователя. Возвращает число отозванных ключей."""
    revoked = UserApiKey.objects.filter(user=user, is_active=True).update(is_active=False)
    _blacklist_tokens(user)
    return revoked


def _blacklist_tokens(user):
    """Отозвать выданные JWT refresh-токены (access-токен живёт до конца своего короткого срока)."""
    try:
        from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
    except ImportError:  # pragma: no cover
        return
    for token in OutstandingToken.objects.filter(user=user, expires_at__gt=timezone.now()):
        BlacklistedToken.objects.get_or_create(token=token)


def notify_admins_about_registration(profile, link):
    """Письмо администраторам о новой заявке (после коммита, ошибки почты не мешают регистрации)."""
    from django.core.mail import send_mail
    from django.db.models import Q

    from .models import SystemSettings

    try:
        if not SystemSettings.get_solo().send_email_notifications:
            return
    except Exception:  # noqa: BLE001
        return
    recipients = sorted(set(
        User.objects.filter(Q(is_superuser=True) | Q(groups__name__in=ADMIN_GROUPS), is_active=True)
        .exclude(email='').values_list('email', flat=True)
    ))
    if not recipients:
        return

    def send():
        try:
            send_mail(
                'Новая заявка сотрудника',
                f'{profile.full_name} ({profile.user.username}) зарегистрировался и ждёт подтверждения.\n'
                f'Раздел «Сотрудники»: {link}',
                None, recipients, fail_silently=False,
            )
        except Exception:  # noqa: BLE001
            logger.exception('Не удалось отправить письмо о заявке %s', profile.user.username)

    transaction.on_commit(send)
