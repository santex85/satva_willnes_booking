"""Страница «Моё рабочее время» (специалист) и график специалиста (администратор)."""
import datetime as dt

import pytest
from django.utils import timezone

from booking.models import ScheduleChangeLog, SpecialistSchedule, SpecialistScheduleException as Exc
from booking.tests import factories as f

pytestmark = pytest.mark.django_db

URL = '/my-schedule/hours/'


def weekly_post(days=None):
    days = days or {}
    """days: {0: ('10:00', '18:00', '13:00', '14:00') | None}; незаданные дни — 09:00–20:00."""
    data = {'action': 'weekly'}
    for day in range(7):
        value = days.get(day, ('09:00', '20:00', '', ''))
        if value is None:
            continue
        start, end, break_start, break_end = value
        data.update({f'd{day}_works': 'on', f'd{day}_start': start, f'd{day}_end': end,
                     f'd{day}_break_start': break_start, f'd{day}_break_end': break_end})
    return data


def exception_post(kind, start_date, end_date='', start_time='', end_time='', comment=''):
    return {'action': 'add_exception', 'exception_type': kind, 'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat() if end_date else '', 'start_time': start_time,
            'end_time': end_time, 'comment': comment}


class TestAccess:
    def test_specialist_opens_own_page(self, specialist_client):
        response = specialist_client.get(URL)
        assert response.status_code == 200
        assert 'Моё рабочее время' in response.content.decode()

    def test_admin_opens_specialist_page(self, admin_client_, specialist):
        assert admin_client_.get(f'/specialists/{specialist.pk}/hours/').status_code == 200

    def test_specialist_cannot_open_other(self, specialist_client, other_specialist):
        assert specialist_client.get(f'/specialists/{other_specialist.pk}/hours/').status_code == 403

    def test_user_without_profile_gets_403(self, admin_client_):
        assert admin_client_.get(URL).status_code == 403

    def test_anonymous_redirected_to_login(self, client):
        assert client.get(URL).status_code == 302

    def test_specialist_cannot_delete_others_exception(self, specialist_client, other_specialist):
        exc = Exc.objects.create(specialist=other_specialist, kind='off',
                                 start_date=timezone.localdate(), end_date=timezone.localdate())
        assert specialist_client.post(f'/schedule-exceptions/{exc.pk}/delete/').status_code == 403
        assert Exc.objects.filter(pk=exc.pk).exists()


class TestWeekly:
    def test_save_weekly_with_break_and_day_off(self, specialist_client, specialist):
        response = specialist_client.post(URL, weekly_post({0: None, 1: ('10:00', '18:00', '13:00', '14:00')}))
        assert response.status_code == 302
        assert not SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=0).exists()
        tuesday = SpecialistSchedule.objects.get(specialist=specialist, day_of_week=1)
        assert (tuesday.start_time, tuesday.end_time, tuesday.break_start, tuesday.break_end) == (
            dt.time(10), dt.time(18), dt.time(13), dt.time(14))
        log = ScheduleChangeLog.objects.get(specialist=specialist)
        assert log.user == specialist.user
        assert 'Пн: 09:00–20:00 → выходной' in log.message

    def test_no_changes_no_log(self, specialist_client, specialist):
        specialist_client.post(URL, weekly_post())
        assert not ScheduleChangeLog.objects.exists()

    @pytest.mark.parametrize('row, error', [
        (('18:00', '09:00', '', ''), 'позже начала'),
        (('09:00', '18:00', '19:00', '20:00'), 'внутри рабочего времени'),
        (('09:00', '18:00', '13:00', ''), 'и начало, и конец перерыва'),
    ])
    def test_validation(self, specialist_client, specialist, row, error):
        response = specialist_client.post(URL, weekly_post({2: row}))
        assert response.status_code == 200
        assert error in response.content.decode()
        assert SpecialistSchedule.objects.get(specialist=specialist, day_of_week=2).start_time == dt.time(9)

    def test_cannot_remove_day_with_bookings(self, specialist_client, booking, specialist):
        weekday = timezone.localtime(booking.start_time).weekday()
        response = specialist_client.post(URL, weekly_post({weekday: None}))
        assert response.status_code == 409
        page = response.content.decode()
        assert 'Изменение не сохранено' in page and booking.guest_name in page
        assert SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=weekday).exists()
        assert not ScheduleChangeLog.objects.exists()

    def test_legacy_out_of_schedule_booking_does_not_block_other_changes(self, specialist_client, booking,
                                                                        specialist):
        weekday = timezone.localtime(booking.start_time).weekday()
        SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=weekday).delete()  # «старая» бронь вне графика
        other_day = (weekday + 3) % 7
        response = specialist_client.post(URL, weekly_post({weekday: None, other_day: ('10:00', '19:00', '', '')}))
        assert response.status_code == 302


class TestExceptions:
    def test_add_vacation_range(self, specialist_client, specialist):
        start = timezone.localdate() + dt.timedelta(days=10)
        response = specialist_client.post(URL, exception_post('day_off', start, start + dt.timedelta(days=6),
                                                              comment='отпуск'))
        assert response.status_code == 302
        exc = Exc.objects.get(specialist=specialist)
        assert (exc.kind, exc.start_time, exc.end_date - exc.start_date) == ('off', None, dt.timedelta(days=6))
        assert exc.created_by == specialist.user
        assert 'Добавлено: не работает' in ScheduleChangeLog.objects.get().message

    def test_cannot_add_day_off_over_booking(self, specialist_client, booking, specialist):
        date = timezone.localtime(booking.start_time).date()
        response = specialist_client.post(URL, exception_post('day_off', date))
        assert response.status_code == 409
        assert not Exc.objects.exists()

    def test_hours_off_not_overlapping_booking_is_allowed(self, specialist_client, booking):
        date = timezone.localtime(booking.start_time).date()  # бронь 10:00–11:00
        response = specialist_client.post(URL, exception_post('hours_off', date, start_time='14:00',
                                                              end_time='16:00', comment='врач'))
        assert response.status_code == 302

    def test_special_hours_on_weekend(self, specialist_client, specialist):
        date = timezone.localdate() + dt.timedelta(days=20)
        SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=date.weekday()).delete()
        response = specialist_client.post(URL, exception_post('special_hours', date, start_time='11:00',
                                                              end_time='15:00'))
        assert response.status_code == 302
        assert Exc.objects.get().kind == 'hours'

    def test_past_date_rejected(self, specialist_client):
        response = specialist_client.post(URL, exception_post('day_off', timezone.localdate() - dt.timedelta(days=1)))
        assert response.status_code == 200
        assert 'задним числом' in response.content.decode()
        assert not Exc.objects.exists()

    def test_hours_require_times(self, specialist_client):
        response = specialist_client.post(URL, exception_post('hours_off', timezone.localdate() + dt.timedelta(days=1)))
        assert 'Укажите время' in response.content.decode()
        assert not Exc.objects.exists()

    def test_delete_exception(self, specialist_client, specialist):
        date = timezone.localdate() + dt.timedelta(days=5)
        exc = Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date)
        response = specialist_client.post(f'/schedule-exceptions/{exc.pk}/delete/')
        assert response.status_code == 302
        assert not Exc.objects.exists()
        assert 'Удалено' in ScheduleChangeLog.objects.get().message

    def test_cannot_delete_special_hours_that_cover_a_booking(self, specialist_client, specialist, variant, cabinet):
        date = timezone.localdate() + dt.timedelta(days=6)
        SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=date.weekday()).delete()
        exc = Exc.objects.create(specialist=specialist, kind='hours', start_date=date, end_date=date,
                                 start_time=dt.time(11), end_time=dt.time(15))
        f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet,
                         start_time=timezone.make_aware(dt.datetime.combine(date, dt.time(12))))
        specialist_client.post(f'/schedule-exceptions/{exc.pk}/delete/')
        assert Exc.objects.filter(pk=exc.pk).exists()

    def test_admin_manages_specialist(self, admin_client_, admin_user, specialist):
        date = timezone.localdate() + dt.timedelta(days=3)
        response = admin_client_.post(f'/specialists/{specialist.pk}/hours/', exception_post('day_off', date))
        assert response.status_code == 302
        assert response['Location'] == f'/specialists/{specialist.pk}/hours/'
        assert ScheduleChangeLog.objects.get().user == admin_user


def test_overview_shows_exception_and_edit_link(admin_client_, specialist):
    today = timezone.localdate()
    Exc.objects.create(specialist=specialist, kind='off', start_date=today, end_date=today, comment='отгул')
    page = admin_client_.get('/calendar/specialists/').content.decode()
    assert f'/specialists/{specialist.pk}/hours/' in page
    assert 'изменено' in page and 'отгул' in page


def test_overview_week_navigation(admin_client_, specialist):
    assert admin_client_.get('/calendar/specialists/?week=1').status_code == 200
    assert admin_client_.get('/calendar/specialists/?week=abc').status_code == 200
