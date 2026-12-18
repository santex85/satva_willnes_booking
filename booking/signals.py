"""
Сигналы Django для обработки событий моделей
"""
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone
from django.conf import settings
from django.db import transaction
import logging
import json

from .models import Booking, SystemSettings, DeletedBooking, BookingSeries

logger = logging.getLogger(__name__)


def _notifications_enabled():
    try:
        return SystemSettings.get_solo().send_email_notifications
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error getting system settings: {e}")
        return False


def _booking_context(instance, specialist):
    local_start = timezone.localtime(instance.start_time)
    local_end = timezone.localtime(instance.end_time)
    return {
        'specialist_name': specialist.full_name,
        'guest_name': instance.guest_name,
        'guest_room': instance.guest_room_number or 'Не указан',
        'service_name': instance.service_variant.service.name,
        'service_variant': instance.service_variant.name_suffix,
        'cabinet_name': instance.cabinet.name,
        'start_time': local_start.strftime('%d.%m.%Y в %H:%M'),
        'end_time': local_end.strftime('%H:%M'),
        'date': local_start.strftime('%d.%m.%Y'),
        'time_range': f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
        'status': dict(Booking.STATUS_CHOICES).get(instance.status, instance.status),
    }


def _send(recipient, subject, body, html=None, booking_id=None):
    try:
        send_mail(subject=subject, message=body, from_email=settings.DEFAULT_FROM_EMAIL,
                  recipient_list=[recipient], html_message=html, fail_silently=False)
        logger.info(f"Email notification sent to {recipient} for booking {booking_id}")
    except Exception as e:  # noqa: BLE001 — письмо не должно ломать запись
        logger.error(f"Error sending email notification for booking {booking_id}: {e}", exc_info=True)


@receiver(post_save, sender=Booking)
def send_booking_notification(sender, instance, created, **kwargs):
    """
    Уведомления специалисту (после фиксации транзакции — при откате письмо не уйдёт):
      * новая бронь;
      * перенос времени, назначение другому мастеру (старому — «запись снята», новому — «новая»),
        отмена брони.
    Серия: одно письмо на серию (по первой брони), а не по письму на каждое повторение.
    """
    if getattr(instance, '_silent', False) or not _notifications_enabled():
        return
    if created and instance.series_id and instance.sequence and instance.sequence > 1:
        return

    original = getattr(instance, '_original_slot', None)
    jobs = []
    specialist = instance.specialist
    if created:
        context = _booking_context(instance, specialist)
        subject = f'Новое бронирование на {context["date"]}'
        if instance.series_id:
            subject = f'Новая серия бронирований с {context["date"]}'
        jobs.append((specialist.user.email, subject,
                     render_to_string('booking/emails/new_booking_notification.txt', context),
                     render_to_string('booking/emails/new_booking_notification.html', context)))
    elif original is not None:
        old_start, old_specialist_id, _variant, old_status = original
        context = _booking_context(instance, specialist)
        if old_specialist_id != instance.specialist_id:
            from .models import SpecialistProfile
            old_specialist = SpecialistProfile.objects.filter(pk=old_specialist_id).select_related('user').first()
            if old_specialist and old_specialist.user.email:
                jobs.append((old_specialist.user.email, f'Запись снята с вас: {context["date"]}',
                             f'Здравствуйте, {old_specialist.full_name}!\n\nЗапись гостя {instance.guest_name} '
                             f'на {context["start_time"]} передана другому специалисту.\n', None))
            jobs.append((specialist.user.email, f'Новое бронирование на {context["date"]}',
                         render_to_string('booking/emails/new_booking_notification.txt', context),
                         render_to_string('booking/emails/new_booking_notification.html', context)))
        elif instance.status == 'canceled' and old_status != 'canceled':
            jobs.append((specialist.user.email, f'Запись отменена: {context["date"]}',
                         f'Здравствуйте, {specialist.full_name}!\n\nЗапись гостя {instance.guest_name} '
                         f'на {context["start_time"]} ({context["service_name"]}) отменена.\n', None))
        elif old_start != instance.start_time:
            old_local = timezone.localtime(old_start).strftime('%d.%m.%Y %H:%M')
            jobs.append((specialist.user.email, f'Запись перенесена: {context["date"]}',
                         f'Здравствуйте, {specialist.full_name}!\n\nЗапись гостя {instance.guest_name} '
                         f'перенесена с {old_local} на {context["start_time"]} '
                         f'({context["service_name"]}, кабинет {context["cabinet_name"]}).\n', None))

    booking_id = instance.pk
    for recipient, subject, body, html in jobs:
        if not recipient:
            continue
        transaction.on_commit(
            lambda r=recipient, s=subject, b=body, h=html: _send(r, s, b, h, booking_id=booking_id))


# Thread-local storage для хранения текущего пользователя и причины удаления
import threading
_thread_locals = threading.local()


def set_current_user(user, deletion_reason='', deletion_scope='single'):
    """Устанавливает текущего пользователя для сигналов удаления."""
    _thread_locals.user = user
    _thread_locals.deletion_reason = deletion_reason
    _thread_locals.deletion_scope = deletion_scope


def get_current_user():
    """Получает текущего пользователя из thread-local storage."""
    return getattr(_thread_locals, 'user', None)


def get_deletion_reason():
    """Получает причину удаления из thread-local storage."""
    return getattr(_thread_locals, 'deletion_reason', '')


def get_deletion_scope():
    """Получает область удаления из thread-local storage."""
    return getattr(_thread_locals, 'deletion_scope', 'single')


def clear_thread_locals():
    """Очищает thread-local storage."""
    if hasattr(_thread_locals, 'user'):
        delattr(_thread_locals, 'user')
    if hasattr(_thread_locals, 'deletion_reason'):
        delattr(_thread_locals, 'deletion_reason')
    if hasattr(_thread_locals, 'deletion_scope'):
        delattr(_thread_locals, 'deletion_scope')


@receiver(pre_delete, sender=Booking)
def log_deleted_booking(sender, instance, **kwargs):
    """
    Логирует удаленное бронирование перед его удалением из базы данных.
    """
    if getattr(instance, '_archived', False):
        return  # уже заархивировано сервисом удаления (booking/booking_service.py)
    try:
        from .booking_service import archive_booking

        # Запасной путь (каскадные удаления и т.п.): автор/причина — из thread-local, если заданы.
        archive_booking(instance, user=get_current_user(), reason=get_deletion_reason(),
                        scope=get_deletion_scope())
        logger.info(f"Booking {instance.id} logged to DeletedBooking archive before deletion")

    except Exception as e:
        logger.error(f"Error logging deleted booking {instance.id}: {e}", exc_info=True)
        # Не прерываем удаление, если логирование не удалось

