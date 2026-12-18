"""Раздел «Сотрудники»: заявки, создание одним экраном, роли, отключение, услуги, Staff API."""
from datetime import time

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.core import mail
from django.test import Client

from booking import staff_service as svc
from booking.availability import unavailability_reason
from booking.models import (
    ScheduleTemplate,
    ScheduleTemplateDay,
    SpecialistProfile,
    SystemSettings,
    UserApiKey,
)
from booking.tests import factories as f
from booking.tests.test_staff import register

pytestmark = pytest.mark.django_db


@pytest.fixture
def template():
    tpl = ScheduleTemplate.objects.create(name='Будни 10–19')
    for day in range(5):
        ScheduleTemplateDay.objects.create(template=tpl, day_of_week=day, start_time=time(10), end_time=time(19))
    return tpl


def can_login(username, password):
    from django.contrib.auth import authenticate
    from django.test import RequestFactory
    return authenticate(RequestFactory().post('/accounts/login/'), username=username, password=password) is not None


def pending_user(client):
    register(client)
    return User.objects.get(username='newbie')


# --- Заявки ---------------------------------------------------------------------------------------

class TestRegistrationRequest:
    def test_registration_creates_pending_profile_without_access(self, client, booking):
        user = pending_user(client)
        profile = user.specialistprofile
        assert profile.status == SpecialistProfile.STATUS_PENDING
        c = Client()
        c.force_login(user)
        page = c.get('/', follow=True).content.decode()
        assert 'Заявка ожидает подтверждения' in page
        assert 'Заявка ожидает подтверждения' in c.get('/my-schedule/').content.decode()
        assert c.get('/my-schedule/hours/').status_code == 403
        api = '/api/v1/bookings/'
        from rest_framework.test import APIClient
        a = APIClient()
        a.force_authenticate(user)
        assert a.get(api).status_code == 403
        assert a.get('/api/v1/specialists/').status_code == 403

    def test_admins_get_email_about_request(self, client, admin_user, django_capture_on_commit_callbacks):
        SystemSettings.objects.update_or_create(pk=1, defaults={'send_email_notifications': True})
        with django_capture_on_commit_callbacks(execute=True):
            register(client)
        assert len(mail.outbox) == 1
        assert admin_user.email in mail.outbox[0].to
        assert '/staff/?status=pending' in mail.outbox[0].body

    def test_pending_badge_in_admin_menu(self, client, admin_client_):
        pending_user(client)
        page = admin_client_.get('/staff/').content.decode()
        assert 'title="Заявки на регистрацию">1<' in page

    def test_approve_gives_access(self, client, admin_client_, admin_user):
        user = pending_user(client)
        response = admin_client_.post(f'/staff/{user.pk}/', {'action': 'approve'})
        assert response.status_code == 302
        user.specialistprofile.refresh_from_db()
        assert user.specialistprofile.status == SpecialistProfile.STATUS_ACTIVE
        assert user.groups.filter(name='Specialist').exists()
        c = Client()
        c.force_login(user)
        response = c.get('/my-schedule/')
        assert response.status_code == 200
        assert 'Заявка ожидает' not in response.content.decode()
        assert 'specialist_schedule.html' in [t.name for t in response.templates]
        assert LogEntry.objects.filter(object_id=str(user.pk), change_message='Заявка одобрена').exists()

    def test_reject_deletes_empty_request(self, client, admin_client_):
        user = pending_user(client)
        response = admin_client_.post(f'/staff/{user.pk}/', {'action': 'reject'})
        assert response.status_code == 302
        assert not User.objects.filter(pk=user.pk).exists()

    def test_approve_twice_is_safe(self, client, admin_client_):
        user = pending_user(client)
        admin_client_.post(f'/staff/{user.pk}/', {'action': 'approve'})
        response = admin_client_.post(f'/staff/{user.pk}/', {'action': 'approve'}, follow=True)
        assert 'Заявка уже рассмотрена' in response.content.decode()

    def test_pending_cannot_be_booked(self, client, service):
        user = pending_user(client)
        profile = user.specialistprofile
        profile.services_can_perform.add(service)
        f.SpecialistSchedule.objects.create(specialist=profile, day_of_week=f.tomorrow_at(10).weekday(),
                                            start_time=time(9), end_time=time(20))
        assert 'не одобрена' in unavailability_reason(profile, f.tomorrow_at(10), 60)


# --- Доступ к разделу -----------------------------------------------------------------------------

@pytest.mark.parametrize('url', ['/staff/', '/staff/new/', '/staff/services/'])
def test_staff_section_admin_only(url, anon_client, specialist_client, admin_client_):
    assert anon_client.get(url).status_code == 302
    assert specialist_client.get(url).status_code == 403
    assert admin_client_.get(url).status_code == 200


def test_staff_detail_admin_only(specialist, specialist_client, other_specialist):
    assert specialist_client.get(f'/staff/{other_specialist.user.pk}/').status_code == 403
    assert specialist_client.post(f'/staff/{other_specialist.user.pk}/', {'action': 'deactivate'}).status_code == 403


def test_list_shows_readiness_problems(admin_client_, service):
    f.SpecialistFactory(user__username='noservices', full_name='Без Услуг')
    f.SpecialistFactory(user__username='noschedule', full_name='Без Графика', services=[service], schedule=False)
    page = admin_client_.get('/staff/').content.decode()
    assert 'Без Услуг' in page and 'нет услуг' in page
    assert 'Без Графика' in page and 'нет графика' in page


def test_list_shows_specialist_group_without_profile(admin_client_):
    f.UserFactory(username='orphan', groups=['Specialist'])
    page = admin_client_.get('/staff/').content.decode()
    assert 'orphan' in page and 'без профиля' in page


# --- Создание одним экраном -----------------------------------------------------------------------

class TestCreateStaff:
    def post(self, client, **overrides):
        data = {'full_name': 'Анна  Иванова', 'username': 'anna.ivanova', 'email': 'anna@example.test',
                'role': 'specialist', 'services': [], 'template': '', 'password1': '', 'password2': ''}
        data.update(overrides)
        return client.post('/staff/new/', data)

    def test_specialist_ready_to_book(self, admin_client_, service, variant, template):
        response = self.post(admin_client_, services=[service.pk], template=template.pk)
        assert response.status_code == 200
        user = User.objects.get(username='anna.ivanova')
        profile = user.specialistprofile
        assert profile.full_name == 'Анна Иванова'
        assert profile.status == SpecialistProfile.STATUS_ACTIVE
        assert list(profile.services_can_perform.all()) == [service]
        assert profile.schedules.count() == 5
        assert user.groups.filter(name='Specialist').exists()
        password = response.context['created'].generated_password
        assert password and password in response.content.decode()
        assert can_login('anna.ivanova', password)

    def test_admin_without_profile(self, admin_client_):
        self.post(admin_client_, role='admin', password1='Admin-Pass-2026!', password2='Admin-Pass-2026!')
        user = User.objects.get(username='anna.ivanova')
        assert user.groups.filter(name='Admin').exists()
        assert not SpecialistProfile.objects.filter(user=user).exists()
        assert can_login('anna.ivanova', 'Admin-Pass-2026!')

    def test_admin_and_specialist(self, admin_client_, service):
        self.post(admin_client_, role='admin_specialist', services=[service.pk])
        user = User.objects.get(username='anna.ivanova')
        assert user.groups.filter(name='Admin').exists()
        assert user.specialistprofile.status == SpecialistProfile.STATUS_ACTIVE

    @pytest.mark.parametrize('username', ['anna ivanova', 'Anna!', ''])
    def test_invalid_username(self, admin_client_, username):
        response = self.post(admin_client_, username=username)
        assert response.status_code == 200
        assert 'username' in response.context['form'].errors
        assert User.objects.filter(email='anna@example.test').count() == 0

    def test_duplicate_username_case_insensitive(self, admin_client_):
        f.UserFactory(username='Anna.Ivanova')
        response = self.post(admin_client_)
        assert 'username' in response.context['form'].errors

    def test_password_mismatch_and_weak(self, admin_client_):
        response = self.post(admin_client_, password1='Strong-Pass-2026', password2='other')
        assert 'password2' in response.context['form'].errors
        response = self.post(admin_client_, password1='12345678', password2='12345678')
        assert 'password1' in response.context['form'].errors
        assert not User.objects.filter(username='anna.ivanova').exists()

    def test_creation_is_atomic(self, admin_client_, service, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError('schedule failed')
        monkeypatch.setattr('booking.schedule_service.apply_template', boom)
        tpl = ScheduleTemplate.objects.create(name='x')
        with pytest.raises(RuntimeError):
            self.post(admin_client_, services=[service.pk], template=tpl.pk)
        assert not User.objects.filter(username='anna.ivanova').exists()
        assert not SpecialistProfile.objects.filter(full_name='Анна Иванова').exists()


# --- Роли, отключение, пароль ---------------------------------------------------------------------

class TestAccess:
    def test_deactivate_blocked_by_future_bookings(self, admin_client_, booking):
        user = booking.specialist.user
        response = admin_client_.post(f'/staff/{user.pk}/', {'action': 'deactivate'})
        assert response.status_code == 200
        assert booking in response.context['conflict_bookings']
        user.refresh_from_db()
        assert user.is_active

    def test_deactivate_and_activate(self, admin_client_, specialist):
        user = specialist.user
        key = UserApiKey.create_for_user(user, 'phone')
        response = admin_client_.post(f'/staff/{user.pk}/', {'action': 'deactivate'})
        assert response.status_code == 302
        user.refresh_from_db()
        specialist.refresh_from_db()
        key.refresh_from_db()
        assert not user.is_active
        # Статус профиля не трогается: «Включить» возвращает ровно то, что было.
        assert specialist.status == SpecialistProfile.STATUS_ACTIVE
        assert not key.is_active
        assert not can_login(user.username, 'pass-12345')
        assert 'отключён' in unavailability_reason(specialist, f.tomorrow_at(10), 60)
        # Отключённого нет в списке для записи
        assert specialist not in SpecialistProfile.objects.active()

        admin_client_.post(f'/staff/{user.pk}/', {'action': 'activate'})
        user.refresh_from_db()
        specialist.refresh_from_db()
        assert user.is_active and specialist.status == SpecialistProfile.STATUS_ACTIVE

    def test_cannot_deactivate_self(self, admin_client_, admin_user):
        admin_client_.post(f'/staff/{admin_user.pk}/', {'action': 'deactivate'})
        admin_user.refresh_from_db()
        assert admin_user.is_active

    def test_admin_cannot_touch_owner(self, admin_client_, superuser):
        admin_client_.post(f'/staff/{superuser.pk}/', {'action': 'deactivate'})
        admin_client_.post(f'/staff/{superuser.pk}/', {'action': 'password', 'password1': 'Hacked-Pass-2026',
                                                       'password2': 'Hacked-Pass-2026'})
        superuser.refresh_from_db()
        assert superuser.is_active
        assert not superuser.check_password('Hacked-Pass-2026')

    def test_cannot_remove_own_admin_role(self, admin_client_, admin_user):
        admin_client_.post(f'/staff/{admin_user.pk}/', {'action': 'role', 'role': 'specialist'})
        assert admin_user.groups.filter(name='Admin').exists()

    def test_remove_specialist_role_keeps_history(self, admin_client_, specialist):
        response = admin_client_.post(f'/staff/{specialist.user.pk}/', {'action': 'role', 'role': 'admin'})
        assert response.status_code == 302
        specialist.refresh_from_db()
        assert specialist.status == SpecialistProfile.STATUS_INACTIVE
        assert specialist.user.groups.filter(name='Admin').exists()
        assert not specialist.user.groups.filter(name='Specialist').exists()

    def test_remove_specialist_role_blocked_by_bookings(self, admin_client_, booking):
        response = admin_client_.post(f'/staff/{booking.specialist.user.pk}/', {'action': 'role', 'role': 'admin'})
        assert response.status_code == 200
        booking.specialist.refresh_from_db()
        assert booking.specialist.status == SpecialistProfile.STATUS_ACTIVE

    def test_give_specialist_role_to_admin_creates_profile(self, admin_client_):
        user = f.UserFactory(username='reception', first_name='Мария', groups=['Admin'])
        admin_client_.post(f'/staff/{user.pk}/', {'action': 'role', 'role': 'admin_specialist'})
        assert user.specialistprofile.status == SpecialistProfile.STATUS_ACTIVE
        assert user.specialistprofile.full_name == 'Мария'

    def test_set_password(self, admin_client_, specialist):
        response = admin_client_.post(f'/staff/{specialist.user.pk}/', {
            'action': 'password', 'password1': 'New-Strong-Pass-2026', 'password2': 'New-Strong-Pass-2026'})
        assert response.status_code == 302
        assert can_login(specialist.user.username, 'New-Strong-Pass-2026')

    def test_update_profile(self, admin_client_, specialist):
        admin_client_.post(f'/staff/{specialist.user.pk}/', {
            'action': 'profile', 'full_name': '  Мастер   Новое Имя ', 'email': 'new@example.test'})
        specialist.refresh_from_db()
        specialist.user.refresh_from_db()
        assert specialist.full_name == 'Мастер Новое Имя'
        assert specialist.user.email == 'new@example.test'

    @pytest.mark.parametrize('tab', ['profile', 'services', 'access'])
    def test_detail_tabs_render(self, admin_client_, specialist, tab):
        assert admin_client_.get(f'/staff/{specialist.user.pk}/?tab={tab}').status_code == 200


# --- Услуги ---------------------------------------------------------------------------------------

class TestServices:
    def test_set_services_from_card(self, admin_client_, specialist, service):
        other = f.ServiceFactory(name='Обёртывание')
        admin_client_.post(f'/staff/{specialist.user.pk}/', {'action': 'services', 'services': [other.pk]})
        assert list(specialist.services_can_perform.all()) == [other]

    def test_removing_service_warns_about_future_bookings(self, admin_client_, booking):
        response = admin_client_.post(f'/staff/{booking.specialist.user.pk}/',
                                      {'action': 'services', 'services': []}, follow=True)
        assert 'Будущих записей на снятые услуги: 1' in response.content.decode()

    def test_matrix_toggle(self, admin_client_, specialist, service):
        other = f.ServiceFactory(name='Скраб')
        page = admin_client_.get('/staff/services/').content.decode()
        assert 'Скраб' in page and specialist.full_name in page
        response = admin_client_.post('/staff/services/toggle/', {
            'profile_id': specialist.pk, 'service_id': other.pk, 'enabled': True}, content_type='application/json')
        assert response.status_code == 200 and response.json()['ok']
        assert specialist.services_can_perform.filter(pk=other.pk).exists()
        admin_client_.post('/staff/services/toggle/', {
            'profile_id': specialist.pk, 'service_id': other.pk, 'enabled': False}, content_type='application/json')
        assert not specialist.services_can_perform.filter(pk=other.pk).exists()

    def test_matrix_toggle_bad_payload(self, admin_client_):
        response = admin_client_.post('/staff/services/toggle/', 'nope', content_type='application/json')
        assert response.status_code == 400

    def test_matrix_hides_inactive(self, admin_client_, specialist):
        svc.deactivate(specialist.user, None)
        assert specialist.full_name not in admin_client_.get('/staff/services/').content.decode()


# --- Staff API ------------------------------------------------------------------------------------

class TestStaffApi:
    def test_permissions(self, api_anon, api_specialist):
        assert api_anon.get('/api/v1/staff/').status_code in (401, 403)
        assert api_specialist.get('/api/v1/staff/').status_code == 403

    def test_create_and_list(self, api_admin, service):
        response = api_admin.post('/api/v1/staff/', {
            'full_name': 'Новый Мастер', 'username': 'new.master', 'service_ids': [service.pk]}, format='json')
        assert response.status_code == 201, response.content
        body = response.json()
        assert body['generated_password']
        assert body['role'] == 'specialist' and body['service_ids'] == [service.pk]
        assert 'нет графика' in body['problems']
        ids = [row['id'] for row in api_admin.get('/api/v1/staff/').json()['results']]
        assert body['id'] in ids

    def test_create_validates_username(self, api_admin):
        response = api_admin.post('/api/v1/staff/', {'full_name': 'X', 'username': 'bad name'}, format='json')
        assert response.status_code == 400 and 'username' in response.json()

    def test_specialists_endpoint_no_longer_creates_or_deletes(self, api_admin, specialist):
        assert api_admin.post('/api/v1/specialists/', {'full_name': 'X'}, format='json').status_code == 405
        assert api_admin.delete(f'/api/v1/specialists/{specialist.pk}/').status_code == 405

    def test_approve_and_deactivate_conflict(self, client, api_admin, booking):
        user = pending_user(client)
        assert api_admin.get('/api/v1/staff/?status=pending').json()['results'][0]['id'] == user.pk
        assert api_admin.post(f'/api/v1/staff/{user.pk}/approve/').json()['status'] == 'active'
        response = api_admin.post(f'/api/v1/staff/{booking.specialist.user.pk}/deactivate/')
        assert response.status_code == 409
        assert response.json()['bookings'][0]['id'] == booking.pk

    def test_patch_role_and_services(self, api_admin, specialist, service):
        response = api_admin.patch(f'/api/v1/staff/{specialist.user.pk}/', {'service_ids': []}, format='json')
        assert response.status_code == 200 and response.json()['service_ids'] == []
        response = api_admin.patch(f'/api/v1/staff/{specialist.user.pk}/', {'role': 'admin_specialist'},
                                   format='json')
        assert response.json()['role'] == 'admin_specialist'

    def test_non_staff_user_not_found(self, api_admin):
        stranger = f.UserFactory(username='stranger')
        assert api_admin.get(f'/api/v1/staff/{stranger.pk}/').status_code == 404


# --- Целостность существующих данных ---------------------------------------------------------------

def test_existing_profiles_are_active_by_default(specialist):
    """db_default: профили, созданные до миграции (и старым кодом после отката), — «Работает»."""
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO booking_specialistprofile (user_id, full_name) VALUES (%s, %s) RETURNING status',
            [f.UserFactory(username='legacy').pk, 'Старый профиль'])
        assert cursor.fetchone()[0] == 'active'


def test_role_groups_migration_is_idempotent():
    from importlib import import_module

    from django.apps import apps
    from django.contrib.auth.models import Group

    migration = import_module('booking.migrations.0018_ensure_role_groups')
    migration.ensure_groups(apps, None)
    migration.ensure_groups(apps, None)
    assert Group.objects.filter(name='Admin').count() == 1
    assert Group.objects.filter(name='Specialist').count() == 1
