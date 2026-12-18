"""
Тесты миграций (django-test-migrations): данные переживают миграцию и откат.

Шаблон для будущих data-миграций: создать данные в состоянии «до» через
apps.get_model, применить миграцию, проверить состояние «после», откатить.
"""
import pytest

pytestmark = pytest.mark.django_db(transaction=True)


def _base_objects(apps):
    User = apps.get_model('auth', 'User')
    CabinetType = apps.get_model('booking', 'CabinetType')
    Cabinet = apps.get_model('booking', 'Cabinet')
    Service = apps.get_model('booking', 'Service')
    ServiceVariant = apps.get_model('booking', 'ServiceVariant')
    SpecialistProfile = apps.get_model('booking', 'SpecialistProfile')

    user = User.objects.create(username='mig_user')
    ctype = Cabinet_type = CabinetType.objects.create(name='Массажный')
    cabinet = Cabinet.objects.create(name='К1', cabinet_type=Cabinet_type)
    service = Service.objects.create(name='Массаж')
    variant = ServiceVariant.objects.create(service=service, name_suffix='60', duration_minutes=60, price=100)
    specialist = SpecialistProfile.objects.create(user=user, full_name='М')
    return ctype, cabinet, variant, specialist


def test_0011_creates_guests_from_guest_names(migrator):
    from django.utils import timezone

    old_state = migrator.apply_initial_migration(('booking', '0010_bookinglog'))
    Booking = old_state.apps.get_model('booking', 'Booking')
    _, cabinet, variant, specialist = _base_objects(old_state.apps)
    for name in ['  иванов   пётр ', 'Иванов Пётр', 'John Smith']:
        Booking.objects.create(guest_name=name, service_variant=variant, specialist=specialist,
                               cabinet=cabinet, start_time=timezone.now(), end_time=timezone.now())

    new_state = migrator.apply_tested_migration(('booking', '0011_add_guest_model'))
    Guest = new_state.apps.get_model('booking', 'Guest')
    Booking = new_state.apps.get_model('booking', 'Booking')
    assert set(Guest.objects.values_list('normalized_name', flat=True)) == {'Иванов Пётр', 'John Smith'}
    assert not Booking.objects.filter(guest__isnull=True).exists()
    assert Booking.objects.count() == 3  # ни одна бронь не потеряна


def test_latest_migration_is_reversible(migrator):
    migrator.apply_initial_migration(('booking', '0014_user_api_key'))
    state = migrator.apply_tested_migration(('booking', '0013_add_booking_comment'))
    assert 'userapikey' not in {m._meta.model_name for m in state.apps.get_app_config('booking').get_models()}


def test_0015_keeps_existing_schedules_and_is_reversible(migrator):
    import datetime as dt

    old_state = migrator.apply_initial_migration(('booking', '0014_user_api_key'))
    Schedule = old_state.apps.get_model('booking', 'SpecialistSchedule')
    _, _, _, specialist = _base_objects(old_state.apps)
    Schedule.objects.create(specialist=specialist, day_of_week=0, start_time=dt.time(9), end_time=dt.time(18))

    new_state = migrator.apply_tested_migration(('booking', '0015_specialist_schedule_exceptions'))
    Schedule = new_state.apps.get_model('booking', 'SpecialistSchedule')
    row = Schedule.objects.get()
    assert (row.start_time, row.end_time, row.break_start, row.break_end) == (dt.time(9), dt.time(18), None, None)
    assert new_state.apps.get_model('booking', 'SpecialistScheduleException').objects.count() == 0

    reverted = migrator.apply_tested_migration(('booking', '0014_user_api_key'))
    assert reverted.apps.get_model('booking', 'SpecialistSchedule').objects.count() == 1


def test_0016_keeps_history_and_fills_booking_ref(migrator):
    from django.utils import timezone

    old_state = migrator.apply_initial_migration(('booking', '0015_specialist_schedule_exceptions'))
    Booking = old_state.apps.get_model('booking', 'Booking')
    BookingLog = old_state.apps.get_model('booking', 'BookingLog')
    _, cabinet, variant, specialist = _base_objects(old_state.apps)
    booking = Booking.objects.create(guest_name='Гость', service_variant=variant, specialist=specialist,
                                     cabinet=cabinet, start_time=timezone.now(), end_time=timezone.now())
    for action in ('created', 'updated'):
        BookingLog.objects.create(booking=booking, action=action, message=action)

    new_state = migrator.apply_tested_migration(('booking', '0016_bookinglog_keep_history'))
    BookingLog = new_state.apps.get_model('booking', 'BookingLog')
    Booking = new_state.apps.get_model('booking', 'Booking')
    assert BookingLog.objects.count() == 2
    assert set(BookingLog.objects.values_list('booking_ref_id', flat=True)) == {booking.pk}
    # после миграции удаление брони больше не стирает историю
    Booking.objects.filter(pk=booking.pk).delete()
    assert BookingLog.objects.filter(booking__isnull=True, booking_ref_id=booking.pk).count() == 2
