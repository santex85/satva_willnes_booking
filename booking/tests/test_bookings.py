"""Характеризационные тесты логики бронирований и известные ошибки аудита."""
from datetime import timedelta

import pytest
from django.utils import timezone

from booking.models import Booking, BookingLog, BookingSeries, DeletedBooking
from booking.tests import factories as f
from booking.tests.utils import known_bug
from booking.utils import check_booking_conflicts, find_available_slots


def quick_create(client, variant, specialist, start, cabinet=None, guest='Новый Гость'):
    data = {
        'service_variant': variant.pk,
        'specialist': specialist.pk,
        'guest_name': guest,
        'start_datetime': timezone.localtime(start).strftime('%Y-%m-%d %H:%M'),
    }
    if cabinet:
        data['cabinet'] = cabinet.pk
    return client.post('/booking/quick-create/', data)


class TestEndTime:
    def test_end_time_includes_duration_and_buffer(self, booking, system_settings):
        expected = booking.start_time + timedelta(
            minutes=booking.service_variant.duration_minutes + system_settings.buffer_time_minutes
        )
        assert booking.end_time == expected

    @known_bug('DATA-6', 'save() пересчитывает end_time по ТЕКУЩЕМУ буферу: смена настройки сдвигает историю')
    def test_changing_buffer_does_not_shift_existing_booking(self, booking, system_settings):
        original_end = booking.end_time
        system_settings.buffer_time_minutes += 30
        system_settings.save()
        booking.comment = 'правка комментария'
        booking.save()
        booking.refresh_from_db()
        assert booking.end_time == original_end


class TestQuickCreate:
    def test_admin_creates_booking_and_log(self, admin_client_, variant, specialist, cabinet):
        start = f.tomorrow_at(11)
        response = quick_create(admin_client_, variant, specialist, start, cabinet)
        assert response.status_code == 200, response.content
        booking = Booking.objects.get(pk=response.json()['booking_id'])
        assert booking.specialist == specialist
        assert booking.cabinet == cabinet
        assert BookingLog.objects.filter(booking=booking, action='created').exists()

    @known_bug('UI-2/LIVE-3', 'быстрое создание не проверяет занятость специалиста: двойная запись молча')
    def test_conflict_for_busy_specialist_is_reported(self, admin_client_, booking, variant, cabinet):
        other_cabinet = f.CabinetFactory(cabinet_type=cabinet.cabinet_type)
        response = quick_create(admin_client_, variant, booking.specialist, booking.start_time, other_cabinet)
        assert response.status_code == 409 or 'warning' in response.json()

    @known_bug('STAFF-14', 'быстрое создание не проверяет, что специалист выполняет услугу')
    def test_specialist_without_service_is_rejected(self, admin_client_, variant, cabinet):
        unqualified = f.SpecialistFactory()  # без услуг
        response = quick_create(admin_client_, variant, unqualified, f.tomorrow_at(11), cabinet)
        assert response.status_code in (400, 409) or 'warning' in response.json()

    @known_bug('LIVE-4', 'автовыбор кабинета берёт первый подходящий, даже если он занят')
    def test_auto_cabinet_skips_busy_cabinet(self, admin_client_, booking, variant, cabinet, other_specialist):
        free_cabinet = f.CabinetFactory(cabinet_type=cabinet.cabinet_type)
        response = quick_create(admin_client_, variant, other_specialist, booking.start_time)
        assert Booking.objects.get(pk=response.json()['booking_id']).cabinet == free_cabinet


class TestConflicts:
    def test_confirmed_booking_blocks_specialist(self, booking, variant, cabinet):
        conflicts = check_booking_conflicts(booking.start_time, variant, booking.specialist, cabinet)
        assert conflicts

    @known_bug('BKG-2', 'занятость считается только по status=confirmed; «Оплачено» не блокирует слот')
    def test_paid_booking_blocks_specialist(self, booking, variant, cabinet):
        Booking.objects.filter(pk=booking.pk).update(status='paid')
        conflicts = check_booking_conflicts(booking.start_time, variant, booking.specialist, cabinet)
        assert conflicts

    def test_canceled_booking_does_not_block(self, booking, variant, cabinet):
        Booking.objects.filter(pk=booking.pk).update(status='canceled')
        assert not check_booking_conflicts(booking.start_time, variant, booking.specialist, cabinet)


class TestAvailableSlots:
    def test_busy_slot_is_not_offered_to_same_specialist(self, booking, variant):
        slots = find_available_slots(timezone.localtime(booking.start_time).date(), variant)
        taken = [s for s in slots if s['specialist'] == booking.specialist and s['start_time'] == booking.start_time]
        assert taken == []

    def test_free_specialist_is_offered(self, variant, specialist, cabinet):
        day = timezone.localdate() + timedelta(days=1)
        slots = find_available_slots(day, variant)
        assert any(s['specialist'] == specialist for s in slots)

    @known_bug('BKG-2', 'слот с бронью «Оплачено» предлагается как свободный')
    def test_paid_slot_is_not_offered(self, booking, variant):
        Booking.objects.filter(pk=booking.pk).update(status='paid')
        slots = find_available_slots(timezone.localtime(booking.start_time).date(), variant)
        taken = [s for s in slots if s['specialist'] == booking.specialist and s['start_time'] == booking.start_time]
        assert taken == []


class TestDelete:
    def _series_with_bookings(self, booking, count=3):
        series = BookingSeries.objects.create(start_time=booking.start_time, frequency='daily', occurrence_count=count)
        Booking.objects.filter(pk=booking.pk).update(series=series)
        for day in range(1, count):
            f.BookingFactory(
                series=series, sequence=day + 1, service_variant=booking.service_variant,
                specialist=booking.specialist, cabinet=booking.cabinet,
                start_time=booking.start_time + timedelta(days=day),
            )
        return series

    def test_single_delete_archives_booking(self, admin_client_, booking):
        response = admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
        assert response.status_code == 302
        assert not Booking.objects.filter(pk=booking.pk).exists()
        assert DeletedBooking.objects.filter(original_id=booking.pk).exists()

    @known_bug('BKG-1', 'BookingDeleteView.delete() не вызывается в Django 5: автор удаления не сохраняется')
    def test_delete_records_author_and_reason(self, admin_client_, admin_user, booking):
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single', 'deletion_reason': 'гость отменил'})
        archived = DeletedBooking.objects.get(original_id=booking.pk)
        assert archived.deleted_by == admin_user
        assert archived.deletion_reason == 'гость отменил'

    @known_bug('BKG-1', '«удалить всю серию» удаляет только одну бронь')
    def test_delete_whole_series(self, admin_client_, booking):
        series = self._series_with_bookings(booking)
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'series'})
        assert not Booking.objects.filter(series_id=series.pk).exists()

    @known_bug('DATA-2', 'BookingLog удаляется каскадом вместе с бронью: история теряется')
    def test_history_survives_deletion(self, admin_client_, booking, admin_user):
        BookingLog.objects.create(booking=booking, action='created', user=admin_user, message='создано')
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
        assert BookingLog.objects.filter(message='создано').exists()


class TestGuestLinking:
    @known_bug('DATA-3', 'ни один путь создания брони не привязывает Guest')
    def test_quick_create_links_guest(self, admin_client_, variant, specialist, cabinet):
        response = quick_create(admin_client_, variant, specialist, f.tomorrow_at(12), cabinet, guest='Петрова Анна')
        booking = Booking.objects.get(pk=response.json()['booking_id'])
        assert booking.guest is not None
        assert booking.guest.display_name == 'Петрова Анна'


class TestReports:
    def test_reports_page_renders(self, admin_client_, booking):
        today = timezone.localdate()
        response = admin_client_.get('/reports/', {'start_date': today, 'end_date': today + timedelta(days=2)})
        assert response.status_code == 200

    def test_report_csv_download(self, admin_client_, booking):
        today = timezone.localdate()
        response = admin_client_.get('/reports/download/', {'start_date': today, 'end_date': today + timedelta(days=2)})
        assert response.status_code == 200
        assert 'text/csv' in response['Content-Type']

    @known_bug('LIVE-2', 'скачивание отчёта по гостю всегда 500: view не возвращает response')
    def test_guest_report_download(self, admin_client_, booking):
        today = timezone.localdate()
        response = admin_client_.get('/reports/download-guest/', {
            'start_date': today, 'end_date': today + timedelta(days=2), 'guest_names': booking.guest_name,
        })
        assert response.status_code == 200

    @known_bug('SEC-14', 'CSV-отчёт уязвим к formula injection')
    def test_csv_escapes_formulas(self, admin_client_, variant, specialist, cabinet):
        f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                         guest__display_name='=HYPERLINK("http://evil")', start_time=f.tomorrow_at(16))
        today = timezone.localdate()
        content = admin_client_.get('/reports/download/', {
            'start_date': today, 'end_date': today + timedelta(days=2),
        }).content.decode('utf-8-sig')
        assert '=HYPERLINK' not in content.replace("'=HYPERLINK", '')


class TestSchedules:
    def test_manage_schedules_post_without_specialist(self, admin_client_):
        # Старая страница больше не редактирует график — перенаправляет на «График специалистов».
        response = admin_client_.post('/manage-schedules/', {
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0',
            'form-0-day_of_week': '0', 'form-0-start_time': '09:00', 'form-0-end_time': '18:00',
        })
        assert response.status_code in (200, 302, 400)


@pytest.mark.parametrize('status', ['unconfirmed', 'confirmed', 'paid', 'completed', 'canceled'])
def test_booking_statuses_render_in_admin_detail(admin_client_, booking, status):
    Booking.objects.filter(pk=booking.pk).update(status=status)
    assert admin_client_.get(f'/booking/{booking.pk}/').status_code == 200
