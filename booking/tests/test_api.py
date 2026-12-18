"""REST API v1: видимость данных по ролям и аутентификация."""
import pytest
from rest_framework.test import APIClient

from booking.models import UserApiKey
from booking.tests.utils import known_bug

FEED = '/api/v1/calendar-feed/?start=2026-01-01T00:00:00Z&end=2030-01-01T00:00:00Z'


def _ids(response):
    data = response.json()
    rows = data['results'] if isinstance(data, dict) and 'results' in data else data
    return {row['id'] for row in rows}


def test_specialist_sees_only_own_bookings(api_specialist, booking, other_booking):
    response = api_specialist.get('/api/v1/bookings/')
    assert response.status_code == 200
    assert _ids(response) == {booking.pk}


def test_admin_sees_all_bookings(api_admin, booking, other_booking):
    assert _ids(api_admin.get('/api/v1/bookings/')) == {booking.pk, other_booking.pk}


@known_bug('SEC-3/API-2', 'calendar-feed отдаёт специалисту брони всех мастеров с именами гостей')
def test_calendar_feed_for_specialist_contains_only_own(api_specialist, booking, other_booking):
    response = api_specialist.get(FEED)
    assert response.status_code == 200
    assert 'Чужой Гость' not in response.content.decode()


def test_specialist_cannot_change_booking(api_specialist, booking):
    response = api_specialist.patch(f'/api/v1/bookings/{booking.pk}/', {'comment': 'x'}, format='json')
    assert response.status_code == 403


class TestApiKeys:
    @pytest.fixture
    def raw_key(self, specialist):
        return UserApiKey.create_for_user(specialist.user, 'test')._plain_key

    def test_x_api_key_header(self, raw_key, booking):
        response = APIClient().get('/api/v1/bookings/', HTTP_X_API_KEY=raw_key)
        assert response.status_code == 200

    @known_bug('API-13/LIVE-8', 'заголовок «Authorization: Api-Key …» не работает (bytes сравниваются со str)')
    def test_authorization_api_key_header(self, raw_key, booking):
        response = APIClient().get('/api/v1/bookings/', HTTP_AUTHORIZATION=f'Api-Key {raw_key}')
        assert response.status_code == 200

    @known_bug('API-13/LIVE-8', '«Bearer satva_…» перехватывает JWT-аутентификация')
    def test_bearer_api_key_header(self, raw_key, booking):
        response = APIClient().get('/api/v1/bookings/', HTTP_AUTHORIZATION=f'Bearer {raw_key}')
        assert response.status_code == 200

    def test_revoked_key_is_rejected(self, raw_key, specialist):
        UserApiKey.objects.filter(user=specialist.user).update(is_active=False)
        response = APIClient().get('/api/v1/bookings/', HTTP_X_API_KEY=raw_key)
        assert response.status_code in (401, 403)

    def test_unknown_key_is_rejected(self, db):
        response = APIClient().get('/api/v1/bookings/', HTTP_X_API_KEY='satva_unknown')
        assert response.status_code in (401, 403)


class TestJwt:
    def test_obtain_token_and_use_it(self, specialist):
        client = APIClient()
        tokens = client.post('/api/v1/auth/token/', {'username': 'spec', 'password': 'pass-12345'},
                             format='json').json()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {tokens["access"]}')
        assert client.get('/api/v1/bookings/').status_code == 200

    @known_bug('SEC-6', 'ротация refresh-токена без token_blacklist: старый refresh работает снова')
    def test_rotated_refresh_token_cannot_be_reused(self, specialist):
        client = APIClient()
        tokens = client.post('/api/v1/auth/token/', {'username': 'spec', 'password': 'pass-12345'},
                             format='json').json()
        first = client.post('/api/v1/auth/token/refresh/', {'refresh': tokens['refresh']}, format='json')
        assert first.status_code == 200
        again = client.post('/api/v1/auth/token/refresh/', {'refresh': tokens['refresh']}, format='json')
        assert again.status_code == 401


@known_bug('STAFF-18/API-5', 'POST /api/v1/specialists/ падает с 500 (IntegrityError user_id)')
def test_admin_can_create_specialist_via_api(api_admin, service):
    response = api_admin.post('/api/v1/specialists/', {'full_name': 'Новый Мастер'}, format='json')
    assert response.status_code in (201, 400)
