"""Пакет 4: отчёты, гости, корзина."""
import datetime as dt
import json

import pytest
from django.utils import timezone

from booking.guest_utils import calculate_similarity, merge_guests
from booking.models import Booking, BookingLog, DeletedBooking, Guest
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


def period():
    today = timezone.localdate()
    return {'start_date': today.isoformat(), 'end_date': (today + dt.timedelta(days=5)).isoformat()}


def legacy_booking(variant, specialist, cabinet, name, start):
    """Старая бронь без карточки гостя (как в данных до привязки)."""
    return Booking.objects.bulk_create([Booking(
        guest=None, guest_name=name, service_variant=variant, specialist=specialist, cabinet=cabinet,
        start_time=start, end_time=start + dt.timedelta(minutes=75), status='confirmed')])[0]


class TestCsv:
    def test_guest_report_downloads_with_utf8_filename(self, admin_client_, booking):
        response = admin_client_.get('/reports/download-guest/', {**period(), 'guest_name': booking.guest_name})
        assert response.status_code == 200
        assert "filename*=utf-8''" in response['Content-Disposition'].lower()
        assert booking.guest_name in response.content.decode('utf-8-sig')

    def test_names_with_comma_and_plus(self, admin_client_, variant, specialist, cabinet):
        b = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                             start_time=f.tomorrow_at(12), guest__display_name='Иванов, Пётр + жена')
        response = admin_client_.get('/reports/download-guest/', {**period(), 'guest_name': b.guest_name})
        assert 'Иванов, Пётр + жена' in response.content.decode('utf-8-sig')

    def test_formulas_are_neutralised(self, admin_client_, variant, specialist, cabinet):
        f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                         start_time=f.tomorrow_at(12), guest__display_name='=HYPERLINK("http://evil")')
        content = admin_client_.get('/reports/download/', period()).content.decode('utf-8-sig')
        assert '\'=HYPERLINK' in content


class TestReportsPage:
    def test_period_validation_message(self, admin_client_):
        response = admin_client_.get('/reports/', {'start_date': '2027-02-01', 'end_date': '2027-01-01'})
        assert 'Конечная дата раньше начальной' in response.content.decode()

    def test_unlinked_same_name_counted_once(self, admin_client_, booking, variant, specialist, cabinet):
        legacy_booking(variant, specialist, cabinet, booking.guest_name.lower(), f.tomorrow_at(16))
        response = admin_client_.get('/reports/', period())
        rows = [g for g in response.context['guest_statistics']]
        assert len(rows) == 1 and rows[0]['visit_count'] == 2

    def test_query_count_is_bounded(self, admin_client_, django_assert_max_num_queries, variant, specialist, cabinet):
        for i in range(25):
            f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                             start_time=f.tomorrow_at(9) + dt.timedelta(days=i % 5, minutes=0),
                             guest__display_name=f'Гость {i}')
        with django_assert_max_num_queries(40):
            admin_client_.get('/reports/', period())


class TestMerge:
    def post(self, client, names, display=None):
        return client.post('/reports/merge-guests-db/', json.dumps({'guest_names': names, 'primary_display_name': display}),
                           content_type='application/json')

    def test_same_person_different_case_is_not_500(self, admin_client_, booking, variant, specialist, cabinet):
        legacy_booking(variant, specialist, cabinet, 'иванов пётр', f.tomorrow_at(16))
        response = self.post(admin_client_, ['Иванов Пётр', 'иванов пётр'])
        assert response.status_code == 200, response.content
        assert set(Booking.objects.values_list('guest_name', flat=True)) == {'Иванов Пётр'}

    def test_merge_renames_everything_and_logs(self, admin_client_, admin_user, variant, specialist, cabinet):
        a = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                             start_time=f.tomorrow_at(10), guest__display_name='Anna Muller')
        b = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                             start_time=f.tomorrow_at(12), guest__display_name='Ana Muler')
        response = self.post(admin_client_, ['Anna Muller', 'Ana Muler'], display='Анна Мюллер')
        assert response.status_code == 200
        guest = Guest.objects.get()
        assert (guest.display_name, guest.normalized_name) == ('Анна Мюллер', 'Анна Мюллер')
        assert set(Booking.objects.values_list('guest_name', flat=True)) == {'Анна Мюллер'}
        assert BookingLog.objects.filter(message__contains='Гость объединён', user=admin_user).count() == 2
        assert {a.pk, b.pk} == set(Booking.objects.filter(guest=guest).values_list('pk', flat=True))

    def test_merge_into_name_of_other_guest_is_refused(self, admin_client_, variant, specialist, cabinet):
        for name, hour in (('Anna', 10), ('Ana', 12), ('Maria', 14)):
            f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                             start_time=f.tomorrow_at(hour), guest__display_name=name)
        response = self.post(admin_client_, ['Anna', 'Ana'], display='Maria')
        assert response.status_code == 400 and 'уже у другого гостя' in response.json()['error']
        assert Guest.objects.count() == 3

    def test_merge_with_itself_keeps_guest(self, booking):
        assert merge_guests(booking.guest, [booking.guest]) == 0
        assert Guest.objects.filter(pk=booking.guest_id).exists()

    def test_api_merge_and_duplicates(self, api_admin, booking, variant, specialist, cabinet):
        other = f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                                 start_time=f.tomorrow_at(14), guest__display_name='Иванов Петр')
        dups = api_admin.get('/api/v1/guests/duplicates/')
        assert dups.status_code == 200
        response = api_admin.post('/api/v1/guests/merge/', {
            'primary_guest_id': booking.guest_id, 'duplicate_guest_ids': [booking.guest_id]}, format='json')
        assert response.status_code == 400  # «сам с собой»
        response = api_admin.post('/api/v1/guests/merge/', {
            'primary_guest_id': booking.guest_id, 'duplicate_guest_ids': [other.guest_id]}, format='json')
        assert response.status_code == 200 and Guest.objects.count() == 1

    def test_api_delete_guest_with_bookings_409(self, api_admin, booking):
        assert api_admin.delete(f'/api/v1/guests/{booking.guest_id}/').status_code == 409

    def test_api_rename_guest_updates_bookings(self, api_admin, booking):
        response = api_admin.patch(f'/api/v1/guests/{booking.guest_id}/', {'display_name': 'новое  имя'}, format='json')
        assert response.status_code == 200
        guest = Guest.objects.get(pk=booking.guest_id)
        assert guest.normalized_name == 'Новое Имя'
        booking.refresh_from_db()
        assert booking.guest_name == 'новое имя'


def test_similarity_distinguishes_people():
    assert calculate_similarity('Daniel Smith', 'Daniela Smith') < 1.0
    assert calculate_similarity('Иван Иванов', 'Иванов Иван') == 0.95
    assert calculate_similarity('Виктория Лоскутова', 'виктория  лоскутова') == 1.0
    assert calculate_similarity('Anna Muller', 'Ivan Petrov') < 0.5


def test_api_summary_revenue_excludes_canceled(api_admin, booking):
    Booking.objects.filter(pk=booking.pk).update(status='canceled')
    data = api_admin.get('/api/v1/reports/summary/', period()).json()
    assert data['by_service'] == []
    assert data['by_status'][0]['status'] == 'canceled'


def test_trash_card_shows_human_status(admin_client_, booking):
    admin_client_.post(f'/booking/{booking.pk}/delete/', {'scope': 'single'})
    archived = DeletedBooking.objects.get()
    html = admin_client_.get(f'/deleted-bookings/{archived.pk}/').content.decode()
    assert 'Подтверждено' in html
