"""Генерация дат повторяющихся броней (BookingSeries.generate_datetimes)."""
from datetime import datetime, time

import pytest
from django.utils import timezone

from booking.models import BookingSeries


def aware(year, month, day, hour=10):
    return timezone.make_aware(datetime.combine(datetime(year, month, day).date(), time(hour)))


def dates(series):
    return [timezone.localtime(dt).date().isoformat() for dt in series.generate_datetimes()]


pytestmark = pytest.mark.django_db


def test_daily_series():
    series = BookingSeries(start_time=aware(2027, 3, 1), frequency='daily', occurrence_count=3)
    assert dates(series) == ['2027-03-01', '2027-03-02', '2027-03-03']


def test_excluded_dates_are_skipped_and_do_not_consume_count():
    series = BookingSeries(start_time=aware(2027, 3, 1), frequency='daily', occurrence_count=3,
                           excluded_dates=['2027-03-02'])
    assert dates(series) == ['2027-03-01', '2027-03-03', '2027-03-04']


def test_weekly_series_by_end_date():
    series = BookingSeries(start_time=aware(2027, 3, 1), frequency='weekly',
                           end_date=datetime(2027, 3, 22).date())
    assert dates(series) == ['2027-03-01', '2027-03-08', '2027-03-15', '2027-03-22']


def test_weekly_multiple_days_after_start():
    # Старт в понедельник 2027-03-01, дни Пн и Ср.
    series = BookingSeries(start_time=aware(2027, 3, 1), frequency='weekly', weekdays=[0, 2], occurrence_count=4)
    assert dates(series) == ['2027-03-01', '2027-03-03', '2027-03-08', '2027-03-10']


def test_weekly_days_before_start_weekday_are_included():
    # Старт в среду 2027-03-03, дни Пн и Ср: понедельники со следующей недели должны быть.
    series = BookingSeries(start_time=aware(2027, 3, 3), frequency='weekly', weekdays=[0, 2], occurrence_count=4)
    assert dates(series) == ['2027-03-03', '2027-03-08', '2027-03-10', '2027-03-15']


def test_weekly_single_selected_day_is_respected():
    # Старт в среду, выбрана только пятница.
    series = BookingSeries(start_time=aware(2027, 3, 3), frequency='weekly', weekdays=[4], occurrence_count=2)
    assert dates(series) == ['2027-03-05', '2027-03-12']


def test_monthly_series_keeps_day_of_month():
    series = BookingSeries(start_time=aware(2027, 1, 31), frequency='monthly', occurrence_count=3)
    assert dates(series) == ['2027-01-31', '2027-02-28', '2027-03-31']


def test_yearly_series_from_feb_29_returns_to_29_in_leap_years():
    series = BookingSeries(start_time=aware(2028, 2, 29), frequency='yearly', occurrence_count=5)
    assert dates(series) == ['2028-02-29', '2029-02-28', '2030-02-28', '2031-02-28', '2032-02-29']


def test_biweekly_series_with_days():
    series = BookingSeries(start_time=aware(2027, 3, 3), frequency='weekly', interval=2, weekdays=[0, 2],
                           occurrence_count=4)
    assert dates(series) == ['2027-03-03', '2027-03-15', '2027-03-17', '2027-03-29']


def test_series_is_capped():
    series = BookingSeries(start_time=aware(2027, 3, 1), frequency='daily', end_date=datetime(2040, 1, 1).date())
    result = dates(series)
    assert len(result) == BookingSeries.MAX_OCCURRENCES


def test_monthly_series_respects_end_date():
    series = BookingSeries(start_time=aware(2027, 1, 31), frequency='monthly', end_date=datetime(2027, 4, 30).date())
    assert dates(series) == ['2027-01-31', '2027-02-28', '2027-03-31', '2027-04-30']
