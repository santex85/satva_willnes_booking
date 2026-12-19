"""
Каталог услуг и кабинетов: бизнес-правила без привязки к request.

Главное: ничего, на что ссылаются записи, не удаляется (Booking.service_variant — PROTECT, а архивные
брони восстанавливаются по id варианта). Изменения пишутся в историю Django (LogEntry).
Менять каталог могут только администраторы — это проверяют представления (@admin_required).
"""
import logging

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone

from .models import Booking, Cabinet, DeletedBooking, Service, SpecialistProfile

logger = logging.getLogger(__name__)

MAX_DURATION_MINUTES = 600

VARIANT_IN_USE_MESSAGE = (
    'На этот вариант есть записи — удалить нельзя. Можно поменять цену: '
    'старые записи сохранят свою цену.'
)


class CatalogError(Exception):
    """Операцию нельзя выполнить; текст показываем пользователю."""


def log_change(actor, obj, message, flag=CHANGE):
    """Запись в историю Django-админки (как staff_service._log). Для удаления вызывать ДО delete()."""
    logger.info('catalog: %s: %s %s', getattr(actor, 'username', None), obj.__class__.__name__, message)
    if actor is None or not getattr(actor, 'pk', None):
        return
    LogEntry.objects.log_actions(
        user_id=actor.pk,
        queryset=obj.__class__.objects.filter(pk=obj.pk),
        action_flag=flag,
        change_message=message,
        single_object=True,
    )


# --- Услуги и варианты ---------------------------------------------------------------------------

def variant_usage(variant):
    """(броней, архивных броней) со ссылкой на вариант."""
    bookings = Booking.objects.filter(service_variant=variant).count()
    archived = DeletedBooking.objects.filter(booking_data__service_variant_id=variant.pk, restored=False).count()
    return bookings, archived


def save_service(form, actor):
    """Создать/изменить услугу из валидной ModelForm."""
    with transaction.atomic():
        creating = form.instance.pk is None
        service = form.save()
        types = ', '.join(sorted(t.name for t in service.required_cabinet_types.all())) or 'не выбраны'
        log_change(actor, service,
                   f'{"Создана" if creating else "Изменена"} услуга «{service.name}»; типы кабинетов: {types}',
                   ADDITION if creating else CHANGE)
    return service


def save_variant(form, actor):
    with transaction.atomic():
        creating = form.instance.pk is None
        variant = form.save()
        log_change(actor, variant,
                   f'{"Добавлен" if creating else "Изменён"} вариант «{variant}»: '
                   f'{variant.duration_minutes} мин, {variant.price}',
                   ADDITION if creating else CHANGE)
    return variant


def delete_variant(variant, actor):
    """Удалить вариант, только если на него нет ни броней, ни архивных броней."""
    with transaction.atomic():
        bookings, archived = variant_usage(variant)
        if bookings or archived:
            raise CatalogError(VARIANT_IN_USE_MESSAGE)
        label = str(variant)
        log_change(actor, variant, f'Удалён вариант «{label}»', DELETION)
        try:
            variant.delete()
        except ProtectedError:  # гонка: бронь появилась между проверкой и удалением
            raise CatalogError(VARIANT_IN_USE_MESSAGE)
    return label


def delete_service(service, actor):
    """Удалить услугу, только если нет вариантов и её не выполняет ни один специалист."""
    with transaction.atomic():
        if service.variants.exists():
            raise CatalogError('У услуги есть варианты — сначала удалите их (или оставьте услугу как есть).')
        performers = SpecialistProfile.objects.filter(services_can_perform=service).count()
        if performers:
            raise CatalogError(f'Услугу выполняют специалисты ({performers}) — снимите её в матрице услуг.')
        name = service.name
        log_change(actor, service, f'Удалена услуга «{name}»', DELETION)
        try:
            service.delete()
        except ProtectedError:
            raise CatalogError('На услугу есть ссылки — удалить нельзя.')
    return name


# --- Кабинеты и типы -----------------------------------------------------------------------------

def future_bookings_in_cabinet(cabinet):
    """Будущие неотменённые брони кабинета."""
    return (Booking.objects.filter(cabinet=cabinet, start_time__gte=timezone.now())
            .exclude(status__in=Booking.NON_BLOCKING_STATUSES))


def save_cabinet(form, actor):
    with transaction.atomic():
        creating = form.instance.pk is None
        cabinet = form.save()
        log_change(actor, cabinet, f'{"Создан" if creating else "Изменён"} кабинет «{cabinet.name}» '
                                   f'({cabinet.cabinet_type.name})', ADDITION if creating else CHANGE)
    return cabinet


def set_cabinet_active(cabinet, active, actor, *, confirmed=False):
    """
    Включить/выключить кабинет. При выключении с будущими бронями нужен confirmed=True; сами брони
    не меняются. Возвращает число будущих броней (для сообщения).
    """
    with transaction.atomic():
        cabinet = Cabinet.objects.select_for_update().get(pk=cabinet.pk)
        future = future_bookings_in_cabinet(cabinet).count() if not active else 0
        if not active and future and not confirmed:
            raise NeedsConfirmation(future)
        if cabinet.is_active != active:
            Cabinet.objects.filter(pk=cabinet.pk).update(is_active=active)
            cabinet.is_active = active
            log_change(actor, cabinet, f'Кабинет «{cabinet.name}» {"включён" if active else "отключён"}'
                                       + (f' (будущих броней: {future})' if future else ''))
    return future


class NeedsConfirmation(CatalogError):
    def __init__(self, count):
        self.count = count
        super().__init__(f'В кабинете будущих записей: {count}.')


def save_cabinet_type(form, actor):
    with transaction.atomic():
        creating = form.instance.pk is None
        cabinet_type = form.save()
        log_change(actor, cabinet_type, f'{"Создан" if creating else "Изменён"} тип кабинета «{cabinet_type.name}»',
                   ADDITION if creating else CHANGE)
    return cabinet_type


def delete_cabinet_type(cabinet_type, actor):
    with transaction.atomic():
        if Cabinet.objects.filter(cabinet_type=cabinet_type).exists():
            raise CatalogError('Есть кабинеты этого типа — удалить нельзя.')
        if Service.objects.filter(required_cabinet_types=cabinet_type).exists():
            raise CatalogError('Есть услуги, которым нужен этот тип кабинета — удалить нельзя.')
        name = cabinet_type.name
        log_change(actor, cabinet_type, f'Удалён тип кабинета «{name}»', DELETION)
        try:
            cabinet_type.delete()
        except ProtectedError:
            raise CatalogError('На тип есть ссылки — удалить нельзя.')
    return name
