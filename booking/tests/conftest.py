"""Общие фикстуры автотестов."""
import pytest
from django.test import Client
from rest_framework.test import APIClient

from booking.models import SystemSettings
from booking.tests import factories as f


@pytest.fixture(autouse=True)
def _no_network_captcha(monkeypatch):
    """Turnstile в тестах не ходит в Cloudflare: валидация капчи всегда успешна."""
    from django_cf_turnstile.fields import TurnstileCaptchaField

    monkeypatch.setattr(TurnstileCaptchaField, 'validate', lambda self, value: None)


@pytest.fixture
def system_settings(db):
    return SystemSettings.get_solo()


@pytest.fixture
def cabinet_type(db):
    return f.CabinetTypeFactory()


@pytest.fixture
def service(cabinet_type):
    return f.ServiceFactory(name='Тайский массаж', cabinet_types=[cabinet_type])


@pytest.fixture
def variant(service):
    return f.ServiceVariantFactory(service=service, duration_minutes=60)


@pytest.fixture
def cabinet(cabinet_type):
    return f.CabinetFactory(name='Кабинет 1', cabinet_type=cabinet_type)


@pytest.fixture
def specialist(service):
    """Специалист с группой Specialist, профилем, услугой и графиком 09–20 ежедневно."""
    return f.SpecialistFactory(user__username='spec', full_name='Мастер Один', services=[service])


@pytest.fixture
def other_specialist(service):
    return f.SpecialistFactory(user__username='spec2', full_name='Мастер Два', services=[service])


@pytest.fixture
def admin_user(db):
    """Администратор салона: группа Admin, БЕЗ is_staff (как создаётся сейчас)."""
    return f.UserFactory(username='salon_admin', groups=['Admin'])


@pytest.fixture
def superuser(db):
    return f.UserFactory(username='owner', is_staff=True, is_superuser=True)


@pytest.fixture
def staff_only_user(db):
    """is_staff без групп."""
    return f.UserFactory(username='staff_only', is_staff=True)


@pytest.fixture
def booking(variant, specialist, cabinet):
    return f.BookingFactory(
        service_variant=variant, specialist=specialist, cabinet=cabinet,
        start_time=f.tomorrow_at(10), guest__display_name='Иванов Пётр',
    )


@pytest.fixture
def other_booking(variant, other_specialist, cabinet):
    return f.BookingFactory(
        service_variant=variant, specialist=other_specialist, cabinet=cabinet,
        start_time=f.tomorrow_at(15), guest__display_name='Чужой Гость',
    )


def _client(user=None):
    client = Client()
    if user is not None:
        client.force_login(user)
    return client


def _api(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user)
    return client


@pytest.fixture
def anon_client():
    return _client()


@pytest.fixture
def specialist_client(specialist):
    return _client(specialist.user)


@pytest.fixture
def admin_client_(admin_user):
    """Клиент администратора салона (имя с _, чтобы не конфликтовать с pytest-django admin_client)."""
    return _client(admin_user)


@pytest.fixture
def superuser_client(superuser):
    return _client(superuser)


@pytest.fixture
def api_anon():
    return _api()


@pytest.fixture
def api_specialist(specialist):
    return _api(specialist.user)


@pytest.fixture
def api_admin(admin_user):
    return _api(admin_user)


@pytest.fixture
def api_superuser(superuser):
    return _api(superuser)
