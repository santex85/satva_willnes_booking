"""Сотрудники: самостоятельная регистрация и роли (текущее поведение + целевое)."""
import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from booking.models import SpecialistProfile


def register(client, username='newbie', password='Very-Strong-Pass-2026'):
    return client.post('/register/specialist/', {
        'username': username,
        'email': 'newbie@example.test',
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
    # Самостоятельная регистрация — заявка: до одобрения администратором доступа к данным нет.
    assert SpecialistProfile.objects.filter(user=user, full_name='Новый Сотрудник',
                                            status=SpecialistProfile.STATUS_PENDING).exists()
    assert user.groups.filter(name='Specialist').exists()


@pytest.mark.django_db
def test_registered_user_cannot_read_salon_data_before_approval(client, booking):
    register(client)
    api = APIClient()
    api.force_authenticate(User.objects.get(username='newbie'))
    assert api.get('/api/v1/guests/').status_code == 403


@pytest.mark.django_db
def test_registration_rejects_weak_password(client):
    response = register(client, password='12345678')
    assert response.status_code == 200
    assert not User.objects.filter(username='newbie').exists()
    assert response.context['form'].errors['password1']


@pytest.mark.django_db
@pytest.mark.parametrize('username', ['anna ivanova', 'Анна Иванова', 'anna\tx', 'anna!', 'anna/x'])
def test_registration_rejects_invalid_username(client, username):
    response = register(client, username=username)
    assert response.status_code == 200
    assert 'username' in response.context['form'].errors
    assert User.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize('username', ['anna.ivanova', 'ТаняР', 'spa_master-1', 'a@b.c+d'])
def test_registration_accepts_valid_username(client, username):
    assert register(client, username=username).status_code == 302
    assert User.objects.filter(username=username).exists()


@pytest.mark.django_db
def test_registration_trims_spaces_around_username(client):
    assert register(client, username='  anna  ').status_code == 302
    assert User.objects.filter(username='anna').exists()


@pytest.mark.django_db
def test_registration_username_is_case_insensitive_unique(client):
    register(client, username='Anna')
    response = register(client, username='anna')
    assert 'username' in response.context['form'].errors
    assert User.objects.filter(username__iexact='anna').count() == 1


@pytest.mark.django_db
def test_registration_normalizes_full_name(client):
    client.post('/register/specialist/', {
        'username': 'olga', 'email': 'o@example.test', 'full_name': '  Ольга   Петрова ',
        'password1': 'Very-Strong-Pass-2026', 'password2': 'Very-Strong-Pass-2026',
        'cf-turnstile-response': 'x',
    })
    assert SpecialistProfile.objects.get(user__username='olga').full_name == 'Ольга Петрова'


@pytest.mark.django_db
def test_registered_specialist_sees_own_schedule_after_approval(client, booking):
    from booking import staff_service

    register(client)
    user = User.objects.get(username='newbie')
    client.force_login(user)
    assert 'Заявка ожидает подтверждения' in client.get('/my-schedule/').content.decode()
    staff_service.approve(user.specialistprofile, None)
    response = client.get('/my-schedule/')
    assert response.status_code == 200
    page = response.content.decode()
    assert 'Заявка ожидает подтверждения' not in page
    assert 'specialist_schedule.html' in [t.name for t in response.templates]


@pytest.mark.django_db
def test_admin_role_can_create_cabinet_closure(admin_client_, cabinet):
    from booking.tests.factories import tomorrow_at

    response = admin_client_.post('/calendar/closures/create/', {
        'cabinet': cabinet.pk,
        'start_time': tomorrow_at(8).strftime('%Y-%m-%dT%H:%M'),
        'end_time': tomorrow_at(9).strftime('%Y-%m-%dT%H:%M'),
        'reason': 'Уборка',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert response.status_code == 200
