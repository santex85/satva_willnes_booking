"""
Жёсткий запрет записи в нерабочее время специалиста во всех путях:
быстрое создание, мастер слотов, перенос, копирование, правка, серии, API, восстановление, Django-админка.
"""
import datetime as dt

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from booking.models import Booking, DeletedBooking, SpecialistScheduleException as Exc
from booking.restore_utils import restore_booking
from booking.tests import factories as f
from booking.utils import find_available_slots

pytestmark = pytest.mark.django_db


def local(date, hour, minute=0):
    return timezone.make_aware(dt.datetime.combine(date, dt.time(hour, minute)))


@pytest.fixture
def day_off(specialist):
    """У specialist (график 09–20 ежедневно) послезавтра выходной."""
    date = timezone.localdate() + dt.timedelta(days=2)
    Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date, comment='отпуск')
    return date


def quick(client, variant, specialist, start, cabinet, **extra):
    return client.post('/booking/quick-create/', {
        'service_variant': variant.pk, 'specialist': specialist.pk, 'cabinet': cabinet.pk,
        'guest_name': 'Гость', 'start_datetime': timezone.localtime(start).strftime('%Y-%m-%d %H:%M'), **extra,
    })


def test_quick_create_on_day_off_is_blocked(admin_client_, variant, specialist, cabinet, day_off):
    response = quick(admin_client_, variant, specialist, local(day_off, 11), cabinet)
    assert response.status_code == 400
    data = response.json()
    assert data['code'] == 'specialist_unavailable'
    assert 'отпуск' in data['error']
    assert not Booking.objects.exists()


def test_superuser_is_blocked_too(superuser_client, variant, specialist, cabinet, day_off):
    assert quick(superuser_client, variant, specialist, local(day_off, 11), cabinet).status_code == 400


def test_quick_create_outside_hours_is_blocked(admin_client_, variant, specialist, cabinet):
    response = quick(admin_client_, variant, specialist, f.tomorrow_at(7), cabinet)
    assert response.status_code == 400 and response.json()['code'] == 'specialist_unavailable'


def test_quick_create_series_touching_day_off_is_blocked_entirely(admin_client_, variant, specialist, cabinet,
                                                                  day_off):
    start = local(day_off - dt.timedelta(days=1), 11)
    response = quick(admin_client_, variant, specialist, start, cabinet,
                     recurrence_enabled='on', recurrence_frequency='daily', recurrence_interval='1',
                     recurrence_end_type='count', recurrence_occurrences='3')
    assert response.status_code == 400, response.content
    assert day_off.strftime('%d.%m.%Y') in response.json()['error']
    assert not Booking.objects.exists()


def test_slot_search_does_not_offer_day_off_or_break(variant, specialist, cabinet, day_off):
    assert all(s['specialist'] != specialist for s in find_available_slots(day_off, variant))
    tomorrow = timezone.localdate() + dt.timedelta(days=1)
    row = specialist.schedules.get(day_of_week=tomorrow.weekday())
    row.break_start, row.break_end = dt.time(13), dt.time(15)
    row.save()
    starts = {timezone.localtime(s['start_time']).time() for s in find_available_slots(tomorrow, variant)
              if s['specialist'] == specialist}
    assert dt.time(12, 0) in starts and dt.time(15, 0) in starts
    assert not starts & {dt.time(12, 15), dt.time(13, 0), dt.time(14, 0)}


def test_drag_to_day_off_is_blocked_and_booking_unchanged(admin_client_, booking, day_off):
    original = booking.start_time
    response = admin_client_.post('/booking/update-time/', {
        'booking_id': booking.pk, 'start_datetime': local(day_off, 10).strftime('%Y-%m-%dT%H:%M'),
    })
    assert response.status_code == 400 and response.json()['code'] == 'specialist_unavailable'
    booking.refresh_from_db()
    assert booking.start_time == original


def test_duplicate_to_day_off_is_blocked(admin_client_, booking, day_off):
    response = admin_client_.post('/booking/duplicate/', {
        'booking_id': booking.pk, 'start_datetime': local(day_off, 10).strftime('%Y-%m-%dT%H:%M'),
    })
    assert response.status_code == 400
    assert Booking.objects.count() == 1


def test_status_change_of_existing_booking_is_not_blocked(booking, specialist):
    """Бронь стала «вне графика» после смены графика — её статус всё равно можно менять."""
    date = timezone.localtime(booking.start_time).date()
    Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date)
    booking.status = 'paid'
    booking.save()  # не должно бросить исключение
    booking.refresh_from_db()
    assert booking.status == 'paid'


def test_model_guard_blocks_direct_create(variant, specialist, cabinet, day_off):
    from booking.availability import SpecialistUnavailableError

    with pytest.raises(SpecialistUnavailableError):
        Booking.objects.create(guest_name='X', service_variant=variant, specialist=specialist,
                               cabinet=cabinet, start_time=local(day_off, 11))


def test_reactivating_canceled_booking_on_day_off_is_blocked(booking, specialist):
    from booking.availability import SpecialistUnavailableError

    Booking.objects.filter(pk=booking.pk).update(status='canceled')
    date = timezone.localtime(booking.start_time).date()
    Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date)
    booking.refresh_from_db()
    booking.status = 'confirmed'
    with pytest.raises(SpecialistUnavailableError):
        booking.save()


class TestApi:
    def _payload(self, variant, specialist, cabinet, start, **extra):
        return {'guest_name': 'API Гость', 'service_variant': variant.pk, 'specialist': specialist.pk,
                'cabinet': cabinet.pk, 'start_time': start.isoformat(), **extra}

    def test_create_on_day_off(self, api_admin, variant, specialist, cabinet, day_off):
        response = api_admin.post('/api/v1/bookings/', self._payload(variant, specialist, cabinet,
                                                                      local(day_off, 11)), format='json')
        assert response.status_code == 400
        assert response.json()['code'] == 'specialist_unavailable'

    def test_series_touching_day_off_creates_nothing(self, api_admin, variant, specialist, cabinet, day_off):
        payload = self._payload(variant, specialist, cabinet, local(day_off - dt.timedelta(days=1), 11),
                                recurrence={'frequency': 'daily', 'end_type': 'count', 'occurrences': 3})
        response = api_admin.post('/api/v1/bookings/', payload, format='json')
        assert response.status_code == 400
        assert not Booking.objects.exists()

    def test_move_to_day_off(self, api_admin, booking, day_off):
        response = api_admin.patch(f'/api/v1/bookings/{booking.pk}/',
                                   {'start_time': local(day_off, 10).isoformat()}, format='json')
        assert response.status_code == 400

    def test_check_conflicts_reports_block(self, api_admin, variant, specialist, cabinet, day_off):
        response = api_admin.post('/api/v1/bookings/check-conflicts/', {
            'start_time': local(day_off, 11).isoformat(), 'service_variant': variant.pk,
            'specialist': specialist.pk, 'cabinet': cabinet.pk,
        }, format='json')
        assert response.status_code == 200
        assert response.json()['blocked'] is True
        assert 'отпуск' in response.json()['blocked_reason']


def test_restore_into_day_off_is_refused(admin_client_, booking, specialist):
    admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
    archived = DeletedBooking.objects.get(original_id=booking.pk)
    date = timezone.localtime(booking.start_time).date()
    Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date, comment='болеет')
    ok, restored, message = restore_booking(archived.pk)
    assert not ok and restored is None
    assert 'болеет' in message


def test_edit_form_blocks_move_to_day_off(admin_client_, booking, day_off):
    response = admin_client_.post(f'/booking/{booking.pk}/', {
        'guest_name': booking.guest_name, 'service_variant': booking.service_variant_id,
        'specialist': booking.specialist_id, 'cabinet': booking.cabinet_id, 'status': 'confirmed',
        'start_datetime': local(day_off, 10).strftime('%Y-%m-%dT%H:%M'), 'apply_scope': 'single',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert response.status_code == 400
    assert 'отпуск' in response.json()['html']
    booking.refresh_from_db()
    assert timezone.localtime(booking.start_time).date() != day_off


def test_django_admin_form_shows_error(superuser_client, booking, day_off):
    start = local(day_off, 10)
    response = superuser_client.post(f'/admin/booking/booking/{booking.pk}/change/', {
        'guest_name': booking.guest_name, 'guest_room_number': '', 'comment': '',
        'service_variant': booking.service_variant_id, 'specialist': booking.specialist_id,
        'cabinet': booking.cabinet_id, 'start_time_0': start.strftime('%d.%m.%Y'),
        'start_time_1': start.strftime('%H:%M:%S'), 'status': 'confirmed', 'sequence': 1,
    })
    assert response.status_code == 200  # форма с ошибкой, а не 500 и не редирект
    assert 'отпуск' in response.content.decode()


def test_api_client_for_specialist_still_reads_own(api_specialist, booking):
    assert APIClient  # импорт используется в других тестах модуля
    assert api_specialist.get('/api/v1/bookings/').status_code == 200
