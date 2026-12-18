"""Рабочее время специалиста: недельный график, перерыв, выходные, отпуск, особые часы."""
import datetime as dt

import pytest
from django.utils import timezone

from booking.availability import get_day_availability, unavailability_reason
from booking.models import SpecialistSchedule, SpecialistScheduleException as Exc
from booking.tests import factories as f

pytestmark = pytest.mark.django_db

MONDAY = dt.date(2030, 1, 7)  # понедельник в будущем


def at(date, hour, minute=0):
    return timezone.make_aware(dt.datetime.combine(date, dt.time(hour, minute)))


@pytest.fixture
def master(service):
    """Пн–Пт 09:00–18:00, перерыв по понедельникам 13:00–14:00, Сб–Вс выходные."""
    spec = f.SpecialistFactory(services=[service], schedule=False)
    for day in range(5):
        SpecialistSchedule.objects.create(
            specialist=spec, day_of_week=day, start_time=dt.time(9), end_time=dt.time(18),
            break_start=dt.time(13) if day == 0 else None, break_end=dt.time(14) if day == 0 else None,
        )
    return spec


def T(h, m=0):
    return dt.time(h, m)


def test_weekly_hours_with_break(master):
    day = get_day_availability(master, MONDAY)
    assert day.intervals == [(T(9), T(13)), (T(14), T(18))]
    assert get_day_availability(master, MONDAY + dt.timedelta(days=1)).intervals == [(T(9), T(18))]


def test_weekend_is_day_off(master):
    saturday = MONDAY + dt.timedelta(days=5)
    assert get_day_availability(master, saturday).is_day_off
    assert 'не работает' in unavailability_reason(master, at(saturday, 10), 60)


@pytest.mark.parametrize('hour, minute, duration, ok', [
    (9, 0, 60, True),      # начало смены
    (12, 0, 60, True),     # заканчивается ровно к перерыву
    (12, 30, 60, False),   # залезает в перерыв
    (13, 30, 30, False),   # внутри перерыва
    (14, 0, 60, True),     # сразу после перерыва
    (17, 0, 60, True),     # заканчивается ровно в конце смены (буфер не учитывается)
    (17, 30, 60, False),   # выходит за конец смены
    (8, 30, 60, False),    # начинается до смены
])
def test_booking_must_fit_into_work_window(master, hour, minute, duration, ok):
    assert (unavailability_reason(master, at(MONDAY, hour, minute), duration) is None) is ok


def test_vacation_range_blocks_every_day(master):
    Exc.objects.create(specialist=master, kind='off', start_date=MONDAY, end_date=MONDAY + dt.timedelta(days=9),
                       comment='отпуск')
    for offset in range(10):
        assert get_day_availability(master, MONDAY + dt.timedelta(days=offset)).is_day_off
    reason = unavailability_reason(master, at(MONDAY + dt.timedelta(days=1), 10), 60)
    assert 'отпуск' in reason
    assert get_day_availability(master, MONDAY + dt.timedelta(days=14)).intervals == [(T(9), T(13)), (T(14), T(18))]


def test_partial_day_off(master):
    tuesday = MONDAY + dt.timedelta(days=1)
    Exc.objects.create(specialist=master, kind='off', start_date=tuesday, end_date=tuesday,
                       start_time=T(15), end_time=T(16), comment='врач')
    assert get_day_availability(master, tuesday).intervals == [(T(9), T(15)), (T(16), T(18))]
    assert unavailability_reason(master, at(tuesday, 15, 30), 30)
    assert unavailability_reason(master, at(tuesday, 16), 60) is None


def test_special_hours_replace_weekly_and_work_on_weekend(master):
    saturday = MONDAY + dt.timedelta(days=5)
    Exc.objects.create(specialist=master, kind='hours', start_date=saturday, end_date=saturday,
                       start_time=T(10), end_time=T(14))
    day = get_day_availability(master, saturday)
    assert day.intervals == [(T(10), T(14))] and day.special_hours
    assert unavailability_reason(master, at(saturday, 10), 60) is None
    assert unavailability_reason(master, at(saturday, 14), 60)


def test_special_hours_narrow_a_working_day(master):
    Exc.objects.create(specialist=master, kind='hours', start_date=MONDAY, end_date=MONDAY,
                       start_time=T(12), end_time=T(16))
    assert unavailability_reason(master, at(MONDAY, 9), 60)
    assert unavailability_reason(master, at(MONDAY, 12), 60) is None


def test_day_off_wins_over_special_hours(master):
    Exc.objects.create(specialist=master, kind='hours', start_date=MONDAY, end_date=MONDAY,
                       start_time=T(12), end_time=T(16))
    Exc.objects.create(specialist=master, kind='off', start_date=MONDAY, end_date=MONDAY)
    assert get_day_availability(master, MONDAY).is_day_off


def test_specialist_without_weekly_schedule_is_unrestricted(service):
    legacy = f.SpecialistFactory(services=[service], schedule=False)
    assert get_day_availability(legacy, MONDAY).unrestricted
    assert unavailability_reason(legacy, at(MONDAY, 7), 60) is None
    # но выходной всё равно действует
    Exc.objects.create(specialist=legacy, kind='off', start_date=MONDAY, end_date=MONDAY)
    assert unavailability_reason(legacy, at(MONDAY, 12), 60)


def test_booking_across_midnight_is_rejected(service):
    legacy = f.SpecialistFactory(services=[service], schedule=False)
    assert 'полночь' in unavailability_reason(legacy, at(MONDAY, 23, 30), 60)
