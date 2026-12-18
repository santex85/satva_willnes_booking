"""Подсказки о рабочем времени: «Мои записи», «Как видит ресепшн», мастер записи."""
import datetime
from datetime import time

import pytest
from django.utils import timezone

from booking.availability import get_day_availability
from booking.models import SpecialistSchedule, SpecialistScheduleException
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


def next_weekday(weekday):
    today = timezone.localdate()
    return today + datetime.timedelta(days=(weekday - today.weekday()) % 7 or 7)


def day_off(specialist, date, comment='к врачу'):
    return SpecialistScheduleException.objects.create(
        specialist=specialist, kind='off', start_date=date, end_date=date, comment=comment)


class TestSummary:
    def test_working_day(self, specialist):
        assert get_day_availability(specialist, next_weekday(0)).summary() == '09:00–20:00'

    def test_day_off_with_reason(self, specialist):
        date = next_weekday(1)
        day_off(specialist, date)
        assert get_day_availability(specialist, date).summary() == 'выходной · к врачу'

    def test_weekly_day_off_has_no_noise(self, service):
        spec = f.SpecialistFactory(services=[service], schedule=False)
        SpecialistSchedule.objects.create(specialist=spec, day_of_week=0, start_time=time(9), end_time=time(18))
        assert get_day_availability(spec, next_weekday(2)).summary() == 'выходной'

    def test_partial_off_and_special_hours(self, specialist):
        date = next_weekday(3)
        SpecialistScheduleException.objects.create(specialist=specialist, kind='off', start_date=date,
                                                   end_date=date, start_time=time(15), end_time=time(16),
                                                   comment='врач')
        assert get_day_availability(specialist, date).summary() == '09:00–15:00, 16:00–20:00 · 15:00–16:00, врач'
        other = next_weekday(4)
        SpecialistScheduleException.objects.create(specialist=specialist, kind='hours', start_date=other,
                                                   end_date=other, start_time=time(10), end_time=time(14),
                                                   comment='обучение')
        assert get_day_availability(specialist, other).summary() == '10:00–14:00 · особые часы, обучение'


def test_my_bookings_show_hours_and_day_off(specialist, specialist_client):
    date = next_weekday(1)
    day_off(specialist, date)
    week = (date - timezone.localdate()).days // 7
    page = specialist_client.get(f'/my-schedule/?week={week}').content.decode()
    assert 'Выходной · к врачу' in page
    assert '09:00–20:00' in page
    assert 'Не работаю' in page


def test_my_bookings_show_days_even_without_bookings(specialist_client):
    page = specialist_client.get('/my-schedule/?week=5').content.decode()
    assert 'На эту неделю нет запланированных бронирований' not in page
    assert '09:00–20:00' in page


def test_reception_preview_shows_reason(specialist, specialist_client):
    date = timezone.localdate() + datetime.timedelta(days=3)
    day_off(specialist, date, comment='отпуск')
    page = specialist_client.get('/my-schedule/hours/').content.decode()
    assert 'отпуск' in page
    assert 'Взять выходной или отпуск' in page


def test_wizard_explains_missing_specialist(admin_client_, specialist, other_specialist, variant):
    date = next_weekday(1)
    day_off(specialist, date)
    page = admin_client_.get(f'/select-slot/?service_variant={variant.pk}&date={date:%Y-%m-%d}').content.decode()
    assert 'Не принимают' in page
    assert f'{specialist.full_name}</span> — выходной · к врачу' in page
    assert other_specialist.full_name in page


def test_wizard_explains_fully_booked(admin_client_, specialist, variant, cabinet, service):
    spec = f.SpecialistFactory(user__username='short', full_name='Короткий День', services=[service], schedule=False)
    date = next_weekday(2)
    SpecialistSchedule.objects.create(specialist=spec, day_of_week=date.weekday(), start_time=time(10),
                                      end_time=time(11))
    f.BookingFactory(service_variant=variant, specialist=spec, cabinet=cabinet,
                     start_time=timezone.make_aware(datetime.datetime.combine(date, time(10))))
    page = admin_client_.get(f'/select-slot/?service_variant={variant.pk}&date={date:%Y-%m-%d}').content.decode()
    assert 'Короткий День</span> — работает 10:00–11:00, свободного времени нет' in page
