"""
Матрица прав «роль × URL» (GET).

Ожидания — ЦЕЛЕВАЯ политика (решение владельца 2026-12-18):
  * аноним: только вход и регистрация; остальное — редирект на логин (web) или 401 (API);
  * Специалист: только своё (мой график, свои API-ключи, свои брони в API);
  * Админ (группа Admin, без is_staff): всё в рабочем интерфейсе;
  * суперпользователь: всё.
Расхождения с текущим кодом отмечены known_bug.
"""
import pytest

from booking.tests.utils import known_bug

ROLES = ['anon', 'specialist', 'admin', 'superuser']

LOGIN = {302}          # редирект на страницу входа
DENY_WEB = {403}
DENY_API = {401, 403}
OK = {200}

FEED_QS = 'start=2026-12-01T00:00:00%2B07:00&end=2027-01-31T00:00:00%2B07:00'
API_FEED_QS = 'start=2026-12-01T00:00:00Z&end=2027-01-31T00:00:00Z'

# url -> {role: ожидаемые коды | (коды, known_bug-метка)}
WEB_MATRIX = {
    '/': {'anon': LOGIN, 'specialist': {302}, 'admin': {302}, 'superuser': {302}},
    '/calendar/': {
        'anon': LOGIN,
        'specialist': ({302, 403}, known_bug('STAFF-12', '/calendar/ открыт любому вошедшему (@login_required)')),
        'admin': OK, 'superuser': OK,
    },
    '/calendar/specialists/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    f'/calendar/feed/?{FEED_QS}': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    f'/calendar/closures/?{FEED_QS}': {
        'anon': LOGIN, 'specialist': DENY_WEB,
        'admin': (OK, known_bug('UI-12', 'закрытия кабинетов требуют is_staff, а не роль Админ')),
        'superuser': OK,
    },
    '/calendar/resources/specialists/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/calendar/resources/cabinets/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/select-service/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/booking/{booking}/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/booking/{booking}/logs/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/booking/{booking}/delete/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/manage-schedules/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': {302}, 'superuser': {302}},
    '/reports/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/my-schedule/': {
        'anon': LOGIN, 'specialist': OK, 'admin': DENY_WEB,
        'superuser': ({200, 302, 403}, known_bug('UI-20', 'у пользователя без профиля /my-schedule/ отдаёт 404')),
    },
    '/deleted-bookings/': {'anon': LOGIN, 'specialist': DENY_WEB, 'admin': OK, 'superuser': OK},
    '/profile/api-keys/': {'anon': LOGIN, 'specialist': OK, 'admin': OK, 'superuser': OK},
    '/register/specialist/': {'anon': OK, 'specialist': {302}, 'admin': {302}, 'superuser': {302}},
}

API_MATRIX = {
    '/api/v1/auth/me/': {
        'anon': DENY_API,
        'specialist': (OK, known_bug('STAFF-2', 'MeView отдаёт 500 любому пользователю со SpecialistProfile')),
        'admin': OK, 'superuser': OK,
    },
    '/api/v1/guests/': {
        'anon': DENY_API,
        'specialist': (DENY_API, known_bug('SEC-5', 'справочник гостей (ПДн) читает любой вошедший')),
        'admin': OK, 'superuser': OK,
    },
    '/api/v1/guests/autocomplete/?q=Ив': {
        'anon': (DENY_API, known_bug('SEC-4', 'анонимный AllowAny-автокомплит отдаёт имена гостей')),
        'specialist': (DENY_API, known_bug('SEC-5', 'имена гостей доступны специалисту')),
        'admin': OK, 'superuser': OK,
    },
    '/api/v1/specialists/': {'anon': DENY_API, 'specialist': OK, 'admin': OK, 'superuser': OK},
    '/api/v1/specialist-schedules/': {'anon': DENY_API, 'specialist': OK, 'admin': OK, 'superuser': OK},
    '/api/v1/bookings/': {'anon': DENY_API, 'specialist': OK, 'admin': OK, 'superuser': OK},
    f'/api/v1/calendar-feed/?{API_FEED_QS}': {'anon': DENY_API, 'specialist': OK, 'admin': OK, 'superuser': OK},
    '/api/v1/calendar-notes/': {
        'anon': DENY_API,
        'specialist': (DENY_API, known_bug('SEC-5', 'технические заметки читает любой вошедший')),
        'admin': OK, 'superuser': OK,
    },
    '/api/v1/cabinet-closures/': {
        'anon': DENY_API,
        'specialist': (DENY_API, known_bug('SEC-5', 'закрытия кабинетов читает любой вошедший')),
        'admin': OK, 'superuser': OK,
    },
    '/api/v1/deleted-bookings/': {'anon': DENY_API, 'specialist': DENY_API, 'admin': OK, 'superuser': OK},
    '/api/v1/reports/summary/?start_date=2026-12-01&end_date=2027-01-31': {
        'anon': DENY_API, 'specialist': DENY_API, 'admin': OK, 'superuser': OK,
    },
    '/api/v1/my-schedule/': {'anon': DENY_API, 'specialist': OK, 'admin': DENY_API, 'superuser': DENY_API},
    '/api/v1/api-keys/': {'anon': DENY_API, 'specialist': OK, 'admin': OK, 'superuser': OK},
    '/api/v1/system-settings/': {'anon': DENY_API, 'specialist': DENY_API, 'admin': OK, 'superuser': OK},
    '/api/v1/booking-series/': {'anon': DENY_API, 'specialist': DENY_API, 'admin': OK, 'superuser': OK},
    '/api/v1/schedule-templates/': {'anon': DENY_API, 'specialist': DENY_API, 'admin': OK, 'superuser': OK},
    '/api/v1/schema/': {
        'anon': (DENY_API, known_bug('SEC-18', 'OpenAPI-схема доступна анонимно')),
        'specialist': OK, 'admin': OK, 'superuser': OK,
    },
}


def _params(matrix):
    for url, per_role in matrix.items():
        for role in ROLES:
            expected = per_role[role]
            marks = []
            if isinstance(expected, tuple):
                expected, mark = expected
                marks = [mark]
            yield pytest.param(url, role, frozenset(expected), id=f'{role}:{url}', marks=marks)


@pytest.fixture
def users(specialist, admin_user, superuser):
    return {'anon': None, 'specialist': specialist.user, 'admin': admin_user, 'superuser': superuser}


def _get(client, url, booking):
    return client.get(url.format(booking=booking.pk))


@pytest.mark.parametrize('url, role, expected', list(_params(WEB_MATRIX)))
def test_web_access(client, users, booking, url, role, expected):
    if users[role]:
        client.force_login(users[role])
    response = _get(client, url, booking)
    assert response.status_code in expected


@pytest.mark.parametrize('url, role, expected', list(_params(API_MATRIX)))
def test_api_access(users, booking, url, role, expected):
    from rest_framework.test import APIClient

    client = APIClient()
    if users[role]:
        client.force_authenticate(users[role])
    response = _get(client, url, booking)
    assert response.status_code in expected


def test_anonymous_web_redirects_to_login(client, booking):
    response = client.get('/reports/')
    assert response.status_code == 302
    assert response['Location'].startswith('/accounts/login/')
