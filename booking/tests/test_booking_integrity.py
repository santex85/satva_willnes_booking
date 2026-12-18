"""Пакет 2: логика записи, серии, корзина, конфликты, гости, уведомления."""
import datetime as dt

import pytest
from django.core import mail
from django.utils import timezone

from booking.models import (
    Booking, BookingLog, BookingSeries, CabinetClosure, DeletedBooking, Guest, SystemSettings,
)
from booking.restore_utils import restore_booking, restore_series
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


def at(days, hour, minute=0):
    day = timezone.localdate() + dt.timedelta(days=days)
    return timezone.make_aware(dt.datetime.combine(day, dt.time(hour, minute)))


def make_series(variant, specialist, cabinet, *, count=4, start=None, status='confirmed'):
    start = start or at(2, 10)
    series = BookingSeries.objects.create(start_time=start, frequency='daily', occurrence_count=count)
    bookings = []
    for i, when in enumerate(series.generate_datetimes(), start=1):
        bookings.append(Booking.objects.create(
            guest_name='Серийный Гость', service_variant=variant, specialist=specialist, cabinet=cabinet,
            start_time=when, status=status, series=series, sequence=i))
    return series, bookings


def edit_payload(booking, **overrides):
    data = {
        'guest_name': booking.guest_name, 'guest_room_number': booking.guest_room_number or '',
        'comment': booking.comment or '', 'status': booking.status,
        'service_variant': booking.service_variant_id, 'specialist': booking.specialist_id,
        'cabinet': booking.cabinet_id,
        'start_datetime': timezone.localtime(booking.start_time).strftime('%Y-%m-%dT%H:%M'),
        'apply_scope': 'single',
    }
    data.update(overrides)
    return data


class TestDelete:
    def test_web_delete_series_archives_all_with_author(self, admin_client_, admin_user, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        admin_client_.post(f'/booking/{bookings[1].pk}/delete/', {'scope': 'series', 'deletion_reason': 'гость уехал'})
        assert not Booking.objects.exists() and not BookingSeries.objects.exists()
        archived = DeletedBooking.objects.all()
        assert archived.count() == 4
        assert {a.deleted_by for a in archived} == {admin_user}
        assert {a.deletion_reason for a in archived} == {'гость уехал'}
        assert BookingLog.objects.filter(action='deleted', booking__isnull=True).count() == 4

    def test_single_delete_renumbers_series(self, admin_client_, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        admin_client_.post(f'/booking/{bookings[1].pk}/delete/', {'scope': 'single'})
        assert list(series.bookings.order_by('start_time').values_list('sequence', flat=True)) == [1, 2, 3]

    def test_api_delete_with_reason(self, api_admin, admin_user, booking):
        assert api_admin.delete(f'/api/v1/bookings/{booking.pk}/?reason=дубль').status_code == 204
        archived = DeletedBooking.objects.get(original_id=booking.pk)
        assert archived.deleted_by == admin_user and archived.deletion_reason == 'дубль'

    def test_history_survives_and_keeps_booking_id(self, admin_client_, booking, admin_user):
        BookingLog.objects.create(booking=booking, action='created', user=admin_user, message='создано')
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
        log = BookingLog.objects.get(message='создано')
        assert log.booking_id is None and log.booking_ref_id == booking.pk


class TestRestore:
    def test_restore_keeps_id_comment_guest_and_history(self, admin_client_, admin_user, variant, specialist, cabinet):
        booking = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                                   start_time=at(3, 11), comment='важно', guest__display_name='Анна Ким')
        guest_id, original_id = booking.guest_id, booking.pk
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
        archived = DeletedBooking.objects.get(original_id=original_id)
        ok, restored, message = restore_booking(archived.pk, admin_user)
        assert ok, message
        assert restored.pk == original_id and restored.comment == 'важно' and restored.guest_id == guest_id
        assert BookingLog.objects.filter(booking=restored, action='restored').exists()
        assert BookingLog.objects.filter(booking=restored, action='deleted').exists()  # история снова привязана

    def test_restore_one_booking_does_not_change_series_rule(self, admin_client_, admin_user, variant, specialist,
                                                             cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        rule_start = series.start_time
        admin_client_.post(f'/booking/{bookings[2].pk}/delete/', {'scope': 'single'})
        ok, restored, message = restore_booking(DeletedBooking.objects.get().pk, admin_user)
        assert ok, message
        series.refresh_from_db()
        assert series.start_time == rule_start and restored.series_id == series.pk

    def test_restore_whole_series(self, admin_client_, admin_user, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        admin_client_.post(f'/booking/{bookings[0].pk}/delete/', {'scope': 'series'})
        ok, restored, message = restore_series(DeletedBooking.objects.first().pk, admin_user)
        assert ok, message
        assert Booking.objects.filter(series_id=series.pk).count() == 4

    def test_restore_conflict_requires_force(self, admin_client_, admin_user, booking, variant, cabinet,
                                             other_specialist):
        admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
        f.BookingFactory(service_variant=variant, specialist=other_specialist, cabinet=cabinet,
                         start_time=booking.start_time)  # кабинет занят
        archived = DeletedBooking.objects.get(original_id=booking.pk)
        ok, _, message = restore_booking(archived.pk, admin_user)
        assert not ok and 'кабинет занят' in message
        ok, restored, _ = restore_booking(archived.pk, admin_user, force=True)
        assert ok and restored.pk == booking.pk


class TestSeriesEdit:
    def test_comment_change_keeps_ids_and_paid_status(self, admin_client_, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        Booking.objects.filter(pk=bookings[2].pk).update(status='paid', comment='своё')
        ids = [b.pk for b in bookings]
        response = admin_client_.post(f'/booking/{bookings[0].pk}/', edit_payload(
            bookings[0], comment='для всех', apply_scope='series', recurrence_enabled='on',
            recurrence_frequency='daily', recurrence_interval='1', recurrence_end_type='count',
            recurrence_occurrences='4'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert response.status_code == 200, response.content[:400]
        assert sorted(Booking.objects.values_list('pk', flat=True)) == sorted(ids)
        third = Booking.objects.get(pk=bookings[2].pk)
        assert third.status == 'paid'
        assert third.comment == 'для всех'
        assert not DeletedBooking.objects.exists()

    def test_time_shift_moves_all_future(self, admin_client_, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        new_start = timezone.localtime(bookings[0].start_time).replace(hour=14)
        admin_client_.post(f'/booking/{bookings[0].pk}/', edit_payload(
            bookings[0], start_datetime=new_start.strftime('%Y-%m-%dT%H:%M'), apply_scope='series',
            recurrence_enabled='on', recurrence_frequency='daily', recurrence_interval='1',
            recurrence_end_type='count', recurrence_occurrences='4'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        hours = {timezone.localtime(b.start_time).hour for b in Booking.objects.all()}
        assert hours == {14} and Booking.objects.count() == 4

    def test_shorter_rule_moves_extra_to_trash(self, admin_client_, variant, specialist, cabinet):
        series, bookings = make_series(variant, specialist, cabinet)
        admin_client_.post(f'/booking/{bookings[0].pk}/', edit_payload(
            bookings[0], apply_scope='series', recurrence_enabled='on', recurrence_frequency='daily',
            recurrence_interval='1', recurrence_end_type='count', recurrence_occurrences='2'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert sorted(Booking.objects.values_list('pk', flat=True)) == [bookings[0].pk, bookings[1].pk]
        assert DeletedBooking.objects.filter(deletion_reason__contains='правило серии').count() == 2


class TestConflicts:
    def quick(self, client, variant, specialist, start, cabinet=None, force=False):
        data = {'service_variant': variant.pk, 'specialist': specialist.pk, 'guest_name': 'Гость',
                'start_datetime': timezone.localtime(start).strftime('%Y-%m-%d %H:%M')}
        if cabinet:
            data['cabinet'] = cabinet.pk
        if force:
            data['force'] = '1'
        return client.post('/booking/quick-create/', data)

    def test_quick_create_conflict_then_force(self, admin_client_, booking, variant, cabinet):
        response = self.quick(admin_client_, variant, booking.specialist, booking.start_time, cabinet)
        assert response.status_code == 409 and response.json()['needs_confirmation']
        assert 'уже записан' in response.json()['error']
        assert Booking.objects.count() == 1
        assert self.quick(admin_client_, variant, booking.specialist, booking.start_time, cabinet,
                          force=True).status_code == 200
        assert Booking.objects.count() == 2

    def test_closed_cabinet_is_conflict(self, admin_client_, variant, specialist, cabinet):
        start = at(1, 12)
        CabinetClosure.objects.create(cabinet=cabinet, start_time=start, end_time=start + dt.timedelta(hours=2),
                                      reason='ремонт')
        response = self.quick(admin_client_, variant, specialist, start, cabinet)
        assert response.status_code == 409 and 'закрыт' in response.json()['error']

    def test_auto_cabinet_is_free_one(self, admin_client_, booking, variant, cabinet, other_specialist):
        free = f.CabinetFactory(cabinet_type=cabinet.cabinet_type)
        response = self.quick(admin_client_, variant, other_specialist, booking.start_time)
        assert response.status_code == 200
        assert Booking.objects.get(pk=response.json()['booking_id']).cabinet == free

    def test_drag_conflict_requires_force(self, admin_client_, booking, other_booking):
        payload = {'booking_id': other_booking.pk,
                   'start_datetime': timezone.localtime(booking.start_time).strftime('%Y-%m-%dT%H:%M')}
        assert admin_client_.post('/booking/update-time/', payload).status_code == 409  # кабинет занят
        payload['force'] = '1'
        assert admin_client_.post('/booking/update-time/', payload).status_code == 200

    def test_duplicate_is_confirmed_and_linked(self, admin_client_, booking):
        Booking.objects.filter(pk=booking.pk).update(status='paid')
        response = admin_client_.post('/booking/duplicate/', {
            'booking_id': booking.pk, 'start_datetime': timezone.localtime(at(4, 15)).strftime('%Y-%m-%dT%H:%M')})
        copy = Booking.objects.get(pk=response.json()['booking_id'])
        assert copy.status == 'confirmed' and copy.guest_id == booking.guest_id

    def test_edit_form_requires_confirmation(self, admin_client_, booking, other_booking):
        payload = edit_payload(other_booking, start_datetime=timezone.localtime(booking.start_time).strftime(
            '%Y-%m-%dT%H:%M'))
        response = admin_client_.post(f'/booking/{other_booking.pk}/', payload, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert response.status_code == 400 and 'Сохранить, несмотря на конфликты' in response.json()['html']
        payload['confirm_conflicts'] = 'on'
        assert admin_client_.post(f'/booking/{other_booking.pk}/', payload,
                                  HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code == 200

    def test_api_conflict_and_force(self, api_admin, booking, variant, cabinet):
        payload = {'guest_name': 'API', 'service_variant': variant.pk, 'specialist': booking.specialist_id,
                   'cabinet': cabinet.pk, 'start_time': booking.start_time.isoformat()}
        response = api_admin.post('/api/v1/bookings/', payload, format='json')
        assert response.status_code == 409 and response.json()['code'] == 'booking_conflict'
        payload['force'] = True
        assert api_admin.post('/api/v1/bookings/', payload, format='json').status_code == 201

    def test_paid_and_unconfirmed_block_too(self, admin_client_, booking, variant, cabinet):
        for status in ('paid', 'unconfirmed', 'completed'):
            Booking.objects.filter(pk=booking.pk).update(status=status)
            assert self.quick(admin_client_, variant, booking.specialist, booking.start_time,
                              cabinet).status_code == 409, status
        Booking.objects.filter(pk=booking.pk).update(status='canceled')
        assert self.quick(admin_client_, variant, booking.specialist, booking.start_time,
                          cabinet).status_code == 200


class TestWizard:
    def post(self, client, variant, specialist, cabinet, start, **extra):
        data = {'service_variant': variant.pk, 'guest_name': 'Мастер Гость',
                'selected_slot': f'{timezone.localtime(start).isoformat()}|{specialist.pk}|{cabinet.pk}'}
        data.update(extra)
        return client.post('/create-booking/', data)

    def test_double_submit_creates_one(self, admin_client_, variant, specialist, cabinet):
        start = at(2, 11)
        self.post(admin_client_, variant, specialist, cabinet, start)
        second = self.post(admin_client_, variant, specialist, cabinet, start)
        assert Booking.objects.count() == 1
        assert '/select-slot/' in second['Location']

    def test_validation_keeps_draft(self, admin_client_, variant, specialist, cabinet):
        start = at(2, 11)
        response = self.post(admin_client_, variant, specialist, cabinet, start, guest_room_number='1' * 30,
                             comment='мой комментарий')
        assert response.status_code == 302 and '/select-slot/' in response['Location']
        page = admin_client_.get(response['Location']).content.decode()
        assert 'мой комментарий' in page and 'Мастер Гость' in page
        assert not Booking.objects.exists()

    def test_blank_guest_rejected(self, admin_client_, variant, specialist, cabinet):
        self.post(admin_client_, variant, specialist, cabinet, at(2, 11), guest_name='   ')
        assert not Booking.objects.exists()

    def test_bad_date_no_500(self, admin_client_, variant):
        response = admin_client_.get(f'/select-slot/?service_variant={variant.pk}&date=2027-13-45')
        assert response.status_code == 302


class TestGuestsAndTimes:
    def test_status_change_keeps_merged_guest(self, booking):
        other = Guest.objects.create(normalized_name='Инка', display_name='Инка')
        Booking.objects.filter(pk=booking.pk).update(guest=other)  # ручное слияние
        booking.refresh_from_db()
        booking.status = 'paid'
        booking.save()
        booking.refresh_from_db()
        assert booking.guest_id == other.pk

    def test_name_change_relinks_guest(self, booking):
        booking.guest_name = 'Совсем Другой'
        booking.save()
        assert booking.guest.normalized_name == 'Совсем Другой'

    def test_end_time_stable_on_status_change(self, booking):
        end = booking.end_time
        settings = SystemSettings.get_solo()
        settings.buffer_time_minutes += 30
        settings.save()
        booking.status = 'paid'
        booking.save()
        booking.refresh_from_db()
        assert booking.end_time == end


class TestNotifications:
    def test_email_after_commit_and_reschedule(self, django_capture_on_commit_callbacks, variant, specialist, cabinet):
        with django_capture_on_commit_callbacks(execute=True):
            booking = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                                       start_time=at(2, 10))
        assert mail.outbox[-1].subject.startswith('Новое бронирование')
        with django_capture_on_commit_callbacks(execute=True):
            booking.start_time = at(2, 13)
            booking.save()
        assert mail.outbox[-1].subject.startswith('Запись перенесена')
        with django_capture_on_commit_callbacks(execute=True):
            booking.status = 'canceled'
            booking.save()
        assert mail.outbox[-1].subject.startswith('Запись отменена')

    def test_one_email_per_series(self, django_capture_on_commit_callbacks, variant, specialist, cabinet):
        with django_capture_on_commit_callbacks(execute=True):
            make_series(variant, specialist, cabinet, count=5)
        assert len(mail.outbox) == 1


def test_calendar_feed_shows_booking_overlapping_window(admin_client_, booking):
    window_start = booking.start_time + dt.timedelta(minutes=30)
    response = admin_client_.get('/calendar/feed/', {'start': window_start.isoformat(),
                                                     'end': (window_start + dt.timedelta(hours=3)).isoformat()})
    assert any(str(e.get('id')) == str(booking.pk) for e in response.json())
