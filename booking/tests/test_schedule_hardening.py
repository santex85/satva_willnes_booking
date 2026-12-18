"""Исправления по итогам ручного тестирования (QA 18.12.2026) для графика специалиста."""
import datetime as dt

import pytest
from django.utils import timezone

from booking.models import (
    Booking, ScheduleChangeLog, ScheduleTemplate, ScheduleTemplateDay, SpecialistSchedule,
    SpecialistScheduleException as Exc,
)
from booking.tests import factories as f

pytestmark = pytest.mark.django_db

HOURS = '/my-schedule/hours/'


def local(date, hour, minute=0):
    return timezone.make_aware(dt.datetime.combine(date, dt.time(hour, minute)))


def quick(client, variant, specialist, start, cabinet):
    return client.post('/booking/quick-create/', {
        'service_variant': variant.pk, 'specialist': specialist.pk, 'cabinet': cabinet.pk,
        'guest_name': 'Гость', 'start_datetime': timezone.localtime(start).strftime('%Y-%m-%d %H:%M'),
    })


class TestNoScheduleMeansNoBooking:
    """QA-STAFF-1/2, QA-SPEC-1, QA-WIZ-9, QA-API-9."""

    def test_all_days_switched_off_blocks_booking(self, specialist_client, admin_client_, specialist, variant, cabinet):
        specialist_client.post(HOURS, {'action': 'weekly'})  # ни один день не отмечен
        assert not specialist.schedules.exists()
        response = quick(admin_client_, variant, specialist, local(timezone.localdate() + dt.timedelta(days=3), 3),
                         cabinet)
        assert response.status_code == 400
        assert 'не задан график' in response.json()['error']

    def test_new_specialist_without_schedule_blocked_everywhere(self, admin_client_, api_admin, variant, cabinet, service):
        newbie = f.SpecialistFactory(services=[service], schedule=False)
        start = local(timezone.localdate() + dt.timedelta(days=2), 12)
        assert quick(admin_client_, variant, newbie, start, cabinet).status_code == 400
        api = api_admin.post('/api/v1/bookings/', {
            'guest_name': 'API', 'service_variant': variant.pk, 'specialist': newbie.pk, 'cabinet': cabinet.pk,
            'start_time': start.isoformat()}, format='json')
        assert api.status_code == 400 and api.json()['code'] == 'specialist_unavailable'
        check = api_admin.post('/api/v1/bookings/check-conflicts/', {
            'start_time': start.isoformat(), 'service_variant': variant.pk, 'specialist': newbie.pk,
            'cabinet': cabinet.pk}, format='json').json()
        assert check['blocked'] is True

    def test_overview_marks_specialist_without_schedule(self, admin_client_, service):
        f.SpecialistFactory(services=[service], schedule=False, full_name='Без Графика')
        assert 'Нет графика — запись невозможна' in admin_client_.get('/calendar/specialists/').content.decode()


class TestNoBypass:
    """QA-STAFF-3, QA-SPEC-2, QA-API-8: график меняется только через проверку броней и журнал."""

    def test_api_schedule_is_read_only_and_shows_break(self, api_admin, specialist):
        row = specialist.schedules.first()
        row.break_start, row.break_end = dt.time(13), dt.time(14)
        row.save()
        data = api_admin.get(f'/api/v1/specialist-schedules/{row.pk}/').json()
        assert data['break_start'] == '13:00:00'
        assert api_admin.patch(f'/api/v1/specialist-schedules/{row.pk}/', {'end_time': '10:00'},
                               format='json').status_code == 405
        assert api_admin.delete(f'/api/v1/specialist-schedules/{row.pk}/').status_code == 405

    def test_api_exception_respects_bookings_and_logs(self, api_admin, booking, specialist):
        date = timezone.localtime(booking.start_time).date()
        blocked = api_admin.post('/api/v1/specialist-schedule-exceptions/', {
            'specialist': specialist.pk, 'kind': 'off', 'start_date': date.isoformat()}, format='json')
        assert blocked.status_code == 409 and blocked.json()['bookings'] == [booking.pk]
        free_day = date + dt.timedelta(days=5)
        created = api_admin.post('/api/v1/specialist-schedule-exceptions/', {
            'specialist': specialist.pk, 'kind': 'off', 'start_date': free_day.isoformat(), 'comment': 'API'},
            format='json')
        assert created.status_code == 201
        assert ScheduleChangeLog.objects.filter(specialist=specialist, message__contains='API').exists()

    def test_api_specialist_manages_only_own_exceptions(self, api_specialist, other_specialist):
        response = api_specialist.post('/api/v1/specialist-schedule-exceptions/', {
            'specialist': other_specialist.pk, 'kind': 'off',
            'start_date': (timezone.localdate() + dt.timedelta(days=9)).isoformat()}, format='json')
        assert response.status_code == 403

    def test_django_admin_cannot_edit_schedule(self, superuser_client, specialist):
        assert superuser_client.get('/admin/booking/specialistschedule/add/').status_code == 403
        assert superuser_client.get('/admin/booking/specialistscheduleexception/add/').status_code == 403
        page = superuser_client.get(f'/admin/booking/specialistprofile/{specialist.pk}/change/').content.decode()
        assert f'/specialists/{specialist.pk}/hours/' in page

    def test_apply_template_checks_bookings(self, admin_client_, booking, specialist):
        weekday = timezone.localtime(booking.start_time).weekday()
        template = ScheduleTemplate.objects.create(name='Утро')
        ScheduleTemplateDay.objects.create(template=template, day_of_week=weekday,
                                           start_time=dt.time(14), end_time=dt.time(18))
        response = admin_client_.post('/schedules/apply-template/', {'specialist_id': specialist.pk,
                                                                     'template_id': template.pk})
        assert response.status_code == 409 and response.json()['code'] == 'schedule_conflict'
        assert specialist.schedules.get(day_of_week=weekday).start_time == dt.time(9)

    def test_apply_template_logs(self, admin_client_, specialist):
        template = ScheduleTemplate.objects.create(name='Вечер')
        ScheduleTemplateDay.objects.create(template=template, day_of_week=6, start_time=dt.time(12),
                                           end_time=dt.time(20))
        assert admin_client_.post('/schedules/apply-template/', {
            'specialist_id': specialist.pk, 'template_id': template.pk}).status_code == 200
        assert 'Применён шаблон «Вечер»' in ScheduleChangeLog.objects.get(specialist=specialist).message

    def test_copy_schedule_via_page(self, admin_client_, specialist, other_specialist):
        SpecialistSchedule.objects.filter(specialist=other_specialist, day_of_week=0).update(start_time=dt.time(11))
        response = admin_client_.post(f'/specialists/{specialist.pk}/hours/', {'action': 'copy_from',
                                                                             'source_id': other_specialist.pk})
        assert response.status_code == 302
        assert specialist.schedules.get(day_of_week=0).start_time == dt.time(11)

    def test_old_manage_page_redirects(self, admin_client_, specialist):
        response = admin_client_.get(f'/manage-schedules/?specialist={specialist.pk}')
        assert response.status_code == 302 and response['Location'] == f'/specialists/{specialist.pk}/hours/'


class TestFormsAndTexts:
    def test_stale_weekly_form_is_rejected(self, specialist_client, specialist):
        page = specialist_client.get(HOURS)
        version = page.context['weekly_form'].fields['version'].initial
        SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=3).update(end_time=dt.time(15))
        data = {'action': 'weekly', 'version': version}
        for day in range(7):
            data.update({f'd{day}_works': 'on', f'd{day}_start': '09:00', f'd{day}_end': '20:00'})
        response = specialist_client.post(HOURS, data)
        assert 'График успел измениться' in response.content.decode()
        assert specialist.schedules.get(day_of_week=3).end_time == dt.time(15)

    def test_duplicate_exception_rejected(self, specialist_client, specialist):
        date = (timezone.localdate() + dt.timedelta(days=12)).isoformat()
        payload = {'action': 'add_exception', 'exception_type': 'day_off', 'start_date': date}
        specialist_client.post(HOURS, payload)
        response = specialist_client.post(HOURS, payload)
        assert 'уже добавлено' in response.content.decode()
        assert Exc.objects.filter(specialist=specialist).count() == 1

    def test_exception_date_not_prefilled(self, specialist_client):
        html = specialist_client.get(HOURS).content.decode()
        assert 'name="start_date" class="form-control" required' in html or 'name="start_date"' in html
        assert timezone.localdate().isoformat() not in html.split('name="start_date"')[1][:120]

    def test_special_hours_success_message(self, specialist_client):
        date = (timezone.localdate() + dt.timedelta(days=15)).isoformat()
        response = specialist_client.post(HOURS, {'action': 'add_exception', 'exception_type': 'special_hours',
                                                  'start_date': date, 'start_time': '10:00', 'end_time': '14:00'},
                                          follow=True)
        assert 'Особые часы сохранены' in response.content.decode()

    def test_admin_sees_admin_wording_and_red_alert(self, admin_client_, booking, specialist):
        date = timezone.localtime(booking.start_time).date()
        exc = Exc.objects.create(specialist=specialist, kind='hours', start_date=date, end_date=date,
                                 start_time=dt.time(9), end_time=dt.time(12))
        SpecialistSchedule.objects.filter(specialist=specialist, day_of_week=date.weekday()).delete()
        response = admin_client_.post(f'/schedule-exceptions/{exc.pk}/delete/', follow=True)
        page = response.content.decode()
        assert 'alert-danger' in page and 'перенесите эти записи' in page
        assert 'попросите администратора' not in page

    def test_edit_validation_blocks_day_off(self, admin_client_, booking, specialist):
        date = timezone.localtime(booking.start_time).date() + dt.timedelta(days=1)
        Exc.objects.create(specialist=specialist, kind='off', start_date=date, end_date=date)
        data = admin_client_.post(f'/booking/{booking.pk}/validate/', {
            'start_datetime': local(date, 10).strftime('%Y-%m-%dT%H:%M'), 'service_variant': booking.service_variant_id,
            'specialist': specialist.pk, 'cabinet': booking.cabinet_id}).json()
        assert data['valid'] is False and data['code'] == 'specialist_unavailable'

    def test_registration_reports_password_and_login_errors_together(self, client):
        response = client.post('/register/specialist/', {
            'username': 'bad login', 'email': 'x@example.test', 'full_name': 'Иван',
            'password1': '12345678', 'password2': '12345678', 'cf-turnstile-response': 'x'})
        errors = response.context['form'].errors
        assert 'username' in errors and 'password1' in errors

    def test_running_session_blocks_day_off(self, specialist_client, specialist, variant, cabinet):
        now = timezone.localtime()
        if now.hour < 9 or now.hour >= 19:
            pytest.skip('тест рассчитан на рабочее время 09–20')
        start = now.replace(minute=0, second=0, microsecond=0)
        f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet, start_time=start)
        specialist_client.post(HOURS, {'action': 'add_exception', 'exception_type': 'day_off',
                                       'start_date': now.date().isoformat()})
        assert not Exc.objects.exists()


def test_api_series_error_lists_all_blocked_dates(api_admin, variant, specialist, cabinet):
    base = timezone.localdate() + dt.timedelta(days=3)
    for offset in (1, 2):
        d = base + dt.timedelta(days=offset)
        Exc.objects.create(specialist=specialist, kind='off', start_date=d, end_date=d)
    response = api_admin.post('/api/v1/bookings/', {
        'guest_name': 'Серия', 'service_variant': variant.pk, 'specialist': specialist.pk, 'cabinet': cabinet.pk,
        'start_time': local(base, 11).isoformat(),
        'recurrence': {'frequency': 'daily', 'end_type': 'count', 'occurrences': 4}}, format='json')
    assert response.status_code == 400
    detail = response.json()['detail']
    for offset in (1, 2):
        assert (base + dt.timedelta(days=offset)).strftime('%d.%m.%Y') in detail
    assert not Booking.objects.exists()
