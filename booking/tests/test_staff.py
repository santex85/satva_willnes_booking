"""Сотрудники: самостоятельная регистрация и роли (текущее поведение + целевое)."""
import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from booking.models import SpecialistProfile
from booking.tests.utils import known_bug


def register(client, username='newbie', password='Very-Strong-Pass-2026'):
    return client.post('/register/specialist/', {
        'username': username,
        'email': f'{username}@example.test',
        'full_name': 'Новый Сотрудник',
        'password1': password,
        'password2': password,
        'cf-turnstile-response': 'test-token',
    })


@pytest.mark.django_db
def test_registration_creates_user_profile_and_group(client):
    response = register(client)
    assert response.status_code == 302
    user = User.objects.get(username='newbie')
    assert SpecialistProfile.objects.filter(user=user, full_name='Новый Сотрудник').exists()
    assert user.groups.filter(name='Specialist').exists()


@pytest.mark.django_db
@known_bug('STAFF-1/SEC-2', 'регистрация сразу открывает доступ к данным салона через API (нет одобрения)')
def test_registered_user_cannot_read_salon_data_before_approval(client, booking):
    register(client)
    api = APIClient()
    api.force_authenticate(User.objects.get(username='newbie'))
    assert api.get('/api/v1/guests/').status_code == 403


@pytest.mark.django_db
@known_bug('SEC-8/STAFF-11', 'регистрация не применяет AUTH_PASSWORD_VALIDATORS')
def test_registration_rejects_weak_password(client):
    register(client, password='12345678')
    assert not User.objects.filter(username='newbie').exists()


@pytest.mark.django_db
def test_registered_specialist_sees_own_schedule(client, booking):
    register(client)
    client.force_login(User.objects.get(username='newbie'))
    assert client.get('/my-schedule/').status_code == 200


@pytest.mark.django_db
@known_bug('UI-12/LIVE-11', 'Админ без is_staff не может создавать закрытия кабинетов (роль Админ должна мочь всё)')
def test_admin_role_can_create_cabinet_closure(admin_client_, cabinet):
    from booking.tests.factories import tomorrow_at

    response = admin_client_.post('/calendar/closures/create/', {
        'cabinet': cabinet.pk,
        'start_time': tomorrow_at(8).strftime('%Y-%m-%dT%H:%M'),
        'end_time': tomorrow_at(9).strftime('%Y-%m-%dT%H:%M'),
        'reason': 'Уборка',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert response.status_code == 200
