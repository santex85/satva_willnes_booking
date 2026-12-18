"""Пакет 1: безопасность и доступ."""
import pytest
from django.test import RequestFactory
from rest_framework.test import APIClient

from booking.log_utils import get_client_ip
from booking.models import UserApiKey
from booking.tests import factories as f

pytestmark = pytest.mark.django_db

LOGIN = '/accounts/login/'


class TestLogin:
    def test_login_is_case_insensitive(self, client, specialist):
        response = client.post(LOGIN, {'username': 'SPEC', 'password': 'pass-12345'})
        assert response.status_code == 302
        assert client.get('/my-schedule/').status_code == 200

    def test_login_with_spaces_around_username(self, client, specialist):
        assert client.post(LOGIN, {'username': '  spec ', 'password': 'pass-12345'}).status_code == 302

    def test_ambiguous_case_falls_back_to_exact(self, client, db):
        f.UserFactory(username='Anna')
        f.UserFactory(username='anna')
        response = client.post(LOGIN, {'username': 'ANNA', 'password': 'pass-12345'})
        assert response.status_code == 200  # неоднозначно — не входим

    def test_bruteforce_lockout(self, client, specialist):
        for _ in range(10):
            client.post(LOGIN, {'username': 'spec', 'password': 'wrong'})
        response = client.post(LOGIN, {'username': 'spec', 'password': 'pass-12345'})
        assert response.status_code == 429
        assert 'Слишком много неудачных попыток' in response.content.decode()

    def test_login_page_hints(self, client):
        html = client.get(LOGIN).content.decode()
        assert 'autocapitalize="none"' in html
        assert '/accounts/password_reset/' in html


class TestRoles:
    def test_user_without_role_gets_nothing(self, db, booking):
        nobody = f.UserFactory(username='nobody')
        api = APIClient()
        api.force_authenticate(nobody)
        for url in ['/api/v1/bookings/', '/api/v1/cabinets/', '/api/v1/services/', '/api/v1/specialists/',
                    '/api/v1/calendar-feed/?start=2026-01-01T00:00:00Z&end=2030-01-01T00:00:00Z']:
            assert api.get(url).status_code == 403, url

    def test_user_without_role_sees_friendly_page(self, client, db):
        client.force_login(f.UserFactory(username='nobody'))
        response = client.get('/', follow=True)
        assert 'ожидает назначения роли' in response.content.decode()

    def test_specialist_sees_only_himself(self, api_specialist, specialist, other_specialist):
        ids = [row['id'] for row in api_specialist.get('/api/v1/specialists/').json()['results']]
        assert ids == [specialist.pk]
        schedule_owners = {row['specialist'] for row in
                           api_specialist.get('/api/v1/specialist-schedules/').json()['results']}
        assert schedule_owners == {specialist.pk}

    def test_admin_plus_specialist_sees_everything(self, specialist, other_booking, booking):
        from django.contrib.auth.models import Group

        specialist.user.groups.add(Group.objects.get_or_create(name='Admin')[0])
        api = APIClient()
        api.force_authenticate(specialist.user)
        assert {b['id'] for b in api.get('/api/v1/bookings/').json()['results']} == {booking.pk, other_booking.pk}

    def test_specialist_calendar_redirects_to_own_records(self, specialist_client):
        response = specialist_client.get('/calendar/')
        assert response.status_code == 302 and response['Location'] == '/my-schedule/'

    def test_staff_flag_alone_is_not_admin(self, db):
        staff = f.UserFactory(username='staff_only', is_staff=True)
        api = APIClient()
        api.force_authenticate(staff)
        assert api.get('/api/v1/calendar-notes/').status_code == 403

    def test_profile_without_group_opens_own_pages(self, client, service):
        spec = f.SpecialistFactory(services=[service])
        spec.user.groups.clear()
        client.force_login(spec.user)
        assert client.get('/my-schedule/').status_code == 200
        assert client.get('/my-schedule/hours/').status_code == 200


class TestMenu:
    def test_admin_menu(self, admin_client_):
        html = admin_client_.get('/calendar/').content.decode()
        assert '/reports/' in html and '/calendar/specialists/' in html
        assert 'Админ-панель' not in html  # нет is_staff — нет пункта, ведущего в закрытую админку

    def test_specialist_menu(self, specialist_client):
        html = specialist_client.get('/my-schedule/').content.decode()
        assert '/my-schedule/hours/' in html
        assert '/reports/' not in html and 'Админ-панель' not in html


class TestApiKeys:
    def test_key_cannot_manage_keys(self, specialist):
        raw = UserApiKey.create_for_user(specialist.user, 'k')._plain_key
        api = APIClient()
        response = api.post('/api/v1/api-keys/', {'name': 'новый'}, format='json', HTTP_X_API_KEY=raw)
        assert response.status_code == 403
        assert UserApiKey.objects.count() == 1

    def test_expired_key_cannot_be_created(self, api_specialist):
        response = api_specialist.post('/api/v1/api-keys/', {'name': 'старый', 'expires_at': '2020-01-01T00:00:00Z'},
                                       format='json')
        assert response.status_code == 400


def test_jwt_logout_blacklists_refresh(specialist):
    client = APIClient()
    tokens = client.post('/api/v1/auth/token/', {'username': 'spec', 'password': 'pass-12345'},
                         format='json').json()
    assert client.post('/api/v1/auth/logout/', {'refresh': tokens['refresh']}, format='json').status_code == 200
    assert client.post('/api/v1/auth/token/refresh/', {'refresh': tokens['refresh']},
                       format='json').status_code == 401


@pytest.mark.parametrize('meta, expected', [
    ({'HTTP_X_REAL_IP': '203.0.113.5', 'REMOTE_ADDR': '172.18.0.4'}, '203.0.113.5'),
    ({'HTTP_X_FORWARDED_FOR': '1.2.3.4', 'REMOTE_ADDR': '172.18.0.4'}, '172.18.0.4'),
    ({'HTTP_X_REAL_IP': 'garbage', 'REMOTE_ADDR': '172.18.0.4'}, '172.18.0.4'),
])
def test_client_ip(meta, expected):
    request = RequestFactory().get('/', **meta)
    assert get_client_ip(request) == expected
