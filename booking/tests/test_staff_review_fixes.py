"""Регрессии по итогам ревью раздела «Сотрудники»."""
from datetime import timedelta

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth.models import Permission, User
from django.test import Client
from django.utils import timezone

from booking import staff_service as svc
from booking.availability import ensure_specialist_available, unavailability_reason
from booking.models import Booking, DeletedBooking, SpecialistProfile, SpecialistScheduleException, UserApiKey
from booking.tests import factories as f
from booking.tests.test_staff import register

pytestmark = pytest.mark.django_db


def past_booking(specialist, variant, cabinet, days=3):
    start = (timezone.localtime() - timedelta(days=days)).replace(hour=11, minute=0, second=0, microsecond=0)
    return f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet, start_time=start,
                            status='paid')


class TestHistoryOfDeactivatedSpecialist:
    def test_past_slots_allowed_future_refused(self, specialist):
        svc.deactivate(specialist.user, None)
        specialist.refresh_from_db()
        past = timezone.localtime() - timedelta(days=2)
        past = past.replace(hour=11, minute=0, second=0, microsecond=0)
        assert unavailability_reason(specialist, past, 60) is None
        assert 'отключён' in unavailability_reason(specialist, f.tomorrow_at(11), 60)

    def test_restore_past_booking_from_trash(self, specialist, variant, cabinet, admin_user):
        from booking.booking_service import delete_booking
        from booking.restore_utils import restore_booking

        booking = past_booking(specialist, variant, cabinet)
        delete_booking(booking, user=admin_user, reason='ошибка')
        svc.deactivate(specialist.user, None)
        deleted = DeletedBooking.objects.latest('id')
        ok, restored, message = restore_booking(deleted.pk, admin_user)
        assert ok, message
        assert Booking.objects.filter(pk=restored.pk, status='paid').exists()

    def test_edit_past_booking_comment(self, admin_client_, specialist, variant, cabinet):
        booking = past_booking(specialist, variant, cabinet)
        svc.deactivate(specialist.user, None)
        booking.comment = 'исправлено'
        booking.save()
        booking.refresh_from_db()
        assert booking.comment == 'исправлено'
        # Форма редактирования показывает текущего специалиста брони.
        page = admin_client_.get(f'/booking/{booking.pk}/').content.decode()
        assert specialist.full_name in page

    def test_stale_profile_refused_on_save(self, specialist, variant, cabinet):
        """Сотрудника отключили после загрузки формы — сохранение всё равно проверяет свежий статус."""
        stale = SpecialistProfile.objects.get(pk=specialist.pk)
        svc.deactivate(specialist.user, None)
        with pytest.raises(Exception, match='отключён'):
            ensure_specialist_available(stale, f.tomorrow_at(11), 60)


class TestDeactivateActivateRoundTrip:
    def test_legacy_profile_without_group_keeps_role(self, service):
        profile = f.SpecialistFactory(user__username='legacy', user__groups=[], services=[service])
        assert not profile.user.groups.filter(name='Specialist').exists()
        svc.deactivate(profile.user, None)
        svc.activate(profile.user, None)
        profile.refresh_from_db()
        assert profile.status == SpecialistProfile.STATUS_ACTIVE
        assert profile in SpecialistProfile.objects.active()

    def test_pending_stays_pending(self, client):
        register(client)
        user = User.objects.get(username='newbie')
        svc.deactivate(user, None)
        svc.activate(user, None)
        assert user.specialistprofile.__class__.objects.get(user=user).status == SpecialistProfile.STATUS_PENDING

    def test_rejected_with_data_cannot_be_revived_as_specialist(self, client):
        register(client)
        user = User.objects.get(username='newbie')
        SpecialistScheduleException.objects.create(
            specialist=user.specialistprofile, kind='off', start_date=timezone.localdate(),
            end_date=timezone.localdate())
        assert svc.reject(user.specialistprofile, None) is False
        user.refresh_from_db()
        assert not user.is_active
        assert not user.groups.filter(name='Specialist').exists()
        svc.activate(user, None)
        assert SpecialistProfile.objects.get(user=user).status == SpecialistProfile.STATUS_INACTIVE
        assert svc.current_role(user) == ''

    def test_role_change_does_not_bypass_approval(self, client):
        register(client)
        user = User.objects.get(username='newbie')
        assert svc.current_role(user) == ''
        with pytest.raises(svc.StaffError, match='заявка'):
            svc.set_role(user, svc.ROLE_SPECIALIST, None)


class TestPrivilegeEscalation:
    @pytest.fixture
    def django_admin_user(self):
        user = f.UserFactory(username='mgr', is_staff=True, groups=['Admin'])
        user.user_permissions.add(Permission.objects.get(codename='change_user'))
        return user

    @pytest.mark.parametrize('action', ['password', 'deactivate', 'role'])
    def test_admin_cannot_manage_django_admin_accounts(self, admin_client_, django_admin_user, action):
        data = {'action': action, 'password1': 'Hijack-Pass-2026', 'password2': 'Hijack-Pass-2026',
                'role': 'specialist'}
        admin_client_.post(f'/staff/{django_admin_user.pk}/', data)
        django_admin_user.refresh_from_db()
        assert not django_admin_user.check_password('Hijack-Pass-2026')
        assert django_admin_user.is_active and django_admin_user.groups.filter(name='Admin').exists()

    def test_owner_demotion_clears_django_admin_access(self, superuser, django_admin_user):
        svc.set_role(django_admin_user, svc.ROLE_SPECIALIST, superuser)
        django_admin_user.refresh_from_db()
        assert not django_admin_user.is_staff
        assert not django_admin_user.user_permissions.exists()

    def test_owner_cannot_lose_admin_role(self, superuser):
        other_owner = f.UserFactory(username='owner2', is_superuser=True, is_staff=True)
        with pytest.raises(svc.StaffError, match='Владелец'):
            svc.set_role(other_owner, svc.ROLE_SPECIALIST, superuser)

    def test_password_reset_revokes_api_keys(self, admin_user, specialist):
        key = UserApiKey.create_for_user(specialist.user, 'stolen')
        svc.set_password(specialist.user, 'New-Strong-Pass-2026', admin_user)
        key.refresh_from_db()
        assert not key.is_active

    def test_generated_password_not_in_repr(self, admin_user):
        created = svc.create_staff(actor=admin_user, username='x.y', full_name='X Y')
        assert created.generated_password not in repr(created)


class TestDataQuality:
    def test_full_name_not_duplicated(self, admin_client_):
        user = f.UserFactory(username='withlast', first_name='Анна', last_name='Иванова', groups=['Admin'])
        page = admin_client_.get(f'/staff/{user.pk}/').content.decode()
        assert 'Анна Иванова' in page
        admin_client_.post(f'/staff/{user.pk}/', {'action': 'profile', 'full_name': 'Анна Иванова',
                                                  'email': user.email})
        user.refresh_from_db()
        assert user.get_full_name() == 'Анна Иванова'

    def test_toggle_does_not_overwrite_other_services(self, specialist, service, admin_user):
        a = f.ServiceFactory(name='A')
        b = f.ServiceFactory(name='B')
        stale = SpecialistProfile.objects.get(pk=specialist.pk)
        svc.toggle_service(specialist, a, True, admin_user)
        svc.toggle_service(stale, b, True, admin_user)  # второй клик со «старым» объектом
        assert set(specialist.services_can_perform.values_list('name', flat=True)) == {service.name, 'A', 'B'}

    def test_reject_logs_deletion(self, client, admin_user):
        register(client)
        user = User.objects.get(username='newbie')
        user_pk = user.pk
        svc.reject(user.specialistprofile, admin_user)
        assert LogEntry.objects.filter(object_id=str(user_pk), action_flag=DELETION).exists()

    def test_patch_is_atomic(self, api_admin, booking):
        user = booking.specialist.user
        response = api_admin.patch(f'/api/v1/staff/{user.pk}/', {'email': 'changed@example.test', 'role': 'admin'},
                                   format='json')
        assert response.status_code == 409  # будущие записи мешают снять роль специалиста
        user.refresh_from_db()
        assert user.email != 'changed@example.test'

    def test_reject_api_reports_kept_user(self, client, api_admin):
        register(client)
        user = User.objects.get(username='newbie')
        f.SpecialistSchedule.objects.create(specialist=user.specialistprofile, day_of_week=0,
                                            start_time='09:00', end_time='18:00')
        response = api_admin.post(f'/api/v1/staff/{user.pk}/reject/')
        assert response.status_code == 200 and response.json()['status'] == 'inactive'

    def test_list_queries_do_not_grow_per_row(self, admin_client_, service, django_assert_max_num_queries):
        for i in range(15):
            f.SpecialistFactory(user__username=f'm{i}', services=[service])
        with django_assert_max_num_queries(20):
            assert admin_client_.get('/staff/').status_code == 200
        from rest_framework.test import APIClient
        api = APIClient()
        api.force_authenticate(User.objects.get(username='salon_admin'))
        with django_assert_max_num_queries(20):
            assert api.get('/api/v1/staff/').status_code == 200

    def test_admin_status_is_read_only(self, superuser, specialist):
        c = Client()
        c.force_login(superuser)
        page = c.get(f'/admin/booking/specialistprofile/{specialist.pk}/change/').content.decode()
        assert 'name="status"' not in page
