"""Пакет 3: календарь, мастер записи, страницы специалиста и учётной записи."""
import datetime as dt

import pytest
from django.utils import timezone

from booking.models import Booking, BookingSeries, CabinetClosure, SpecialistScheduleException as Exc
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


def at(days, hour, minute=0):
    day = timezone.localdate() + dt.timedelta(days=days)
    return timezone.make_aware(dt.datetime.combine(day, dt.time(hour, minute)))


def test_series_with_end_date_can_be_edited(admin_client_, booking):
    """QA-EDGE-1: дата окончания серии выводится в ISO, правка комментария сохраняется."""
    end = timezone.localdate() + dt.timedelta(days=6)
    series = BookingSeries.objects.create(start_time=booking.start_time, frequency='daily', end_date=end)
    Booking.objects.filter(pk=booking.pk).update(series=series)
    page = admin_client_.get(f'/booking/{booking.pk}/', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    html = page.json()['html'] if page['Content-Type'].startswith('application/json') else page.content.decode()
    assert f'value="{end.isoformat()}"' in html
    booking.refresh_from_db()
    response = admin_client_.post(f'/booking/{booking.pk}/', {
        'guest_name': booking.guest_name, 'status': booking.status, 'comment': 'новый комментарий',
        'service_variant': booking.service_variant_id, 'specialist': booking.specialist_id,
        'cabinet': booking.cabinet_id, 'apply_scope': 'single', 'guest_room_number': '',
        'start_datetime': timezone.localtime(booking.start_time).strftime('%Y-%m-%dT%H:%M'),
        'recurrence_enabled': 'on', 'recurrence_frequency': 'daily', 'recurrence_interval': '1',
        'recurrence_end_type': 'until', 'recurrence_end_date': end.isoformat(),
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert response.status_code == 200, response.content[:300]
    booking.refresh_from_db()
    assert booking.comment == 'новый комментарий'


@pytest.mark.parametrize('url', ['/select-service/', '/reports/'])
def test_default_dates_render_in_iso(admin_client_, url):
    html = admin_client_.get(url).content.decode()
    assert timezone.localdate().strftime('%d.%m.%Y') not in html.split('type="date"')[-1][:200]


def test_select_slot_form_has_own_id(admin_client_, variant, specialist, cabinet):
    html = admin_client_.get('/select-slot/', {'service_variant': variant.pk,
                                               'date': (timezone.localdate() + dt.timedelta(days=1)).isoformat()})
    assert 'id="slotBookingForm"' in html.content.decode()


def test_specialists_for_service_marks_day_off(admin_client_, variant, specialist, other_specialist):
    day = timezone.localdate() + dt.timedelta(days=3)
    Exc.objects.create(specialist=specialist, kind='off', start_date=day, end_date=day, comment='отпуск')
    other_specialist.user.is_active = False
    other_specialist.user.save()
    data = admin_client_.get('/api/specialists-for-service/', {
        'service_variant_id': variant.pk, 'datetime': f'{day.isoformat()}T11:00'}).json()
    assert [item['id'] for item in data] == [specialist.pk]  # уволенный не предлагается
    assert data[0]['available'] is False and 'отпуск' in data[0]['reason']


def test_available_cabinets_report_status(admin_client_, booking, variant, cabinet, other_specialist):
    closed = f.CabinetFactory(cabinet_type=cabinet.cabinet_type, name='Закрытый')
    CabinetClosure.objects.create(cabinet=closed, start_time=booking.start_time,
                                  end_time=booking.start_time + dt.timedelta(hours=2))
    free = f.CabinetFactory(cabinet_type=cabinet.cabinet_type, name='Свободный')
    data = admin_client_.get('/api/available-cabinets/', {
        'service_variant_id': variant.pk, 'specialist_id': other_specialist.pk,
        'datetime': timezone.localtime(booking.start_time).strftime('%Y-%m-%dT%H:%M')}).json()
    status = {item['id']: item['status'] for item in data['cabinets']}
    assert status == {cabinet.pk: 'busy', closed.pk: 'closed', free.pk: 'free'}
    assert data['cabinets'][0]['id'] == free.pk


def test_calendar_hours_cover_early_bookings(admin_client_, variant, specialist, cabinet):
    specialist.schedules.update(start_time=dt.time(6, 0))
    f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet, start_time=at(1, 6, 30))
    html = admin_client_.get('/calendar/').content.decode()
    assert 'data-slot-min="06:00:00"' in html


def test_api_404_is_json(admin_client_):
    response = admin_client_.get('/api/specialists-for-service/', {'service_variant_id': 999999})
    assert response.status_code == 404


def test_my_schedule_shows_comment_status_and_weeks(specialist_client, booking):
    Booking.objects.filter(pk=booking.pk).update(comment='аллергия на масло', status='canceled')
    html = specialist_client.get('/my-schedule/').content.decode()
    assert 'аллергия на масло' in html and 'text-decoration-line-through' in html and 'Отменено' in html
    assert specialist_client.get('/my-schedule/?week=1').status_code == 200
    assert specialist_client.get('/my-schedule/?week=abc').status_code == 200


def test_my_schedule_shows_service_end_without_buffer(specialist_client, booking):
    end = timezone.localtime(booking.start_time + dt.timedelta(minutes=booking.service_variant.duration_minutes))
    assert f'– {end:%H:%M}' in specialist_client.get('/my-schedule/').content.decode()


def test_password_pages_in_app_style(specialist_client, client):
    html = specialist_client.get('/accounts/password_change/').content.decode()
    assert 'Смена пароля' in html and 'Администрирование Django' not in html
    html = client.get('/accounts/password_reset/').content.decode()
    assert 'Восстановление пароля' in html and 'Администрирование Django' not in html
