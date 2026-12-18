"""Management-команды seed_demo и data_audit."""
import json
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from booking.models import Booking, SpecialistProfile
from booking.tests import factories as f


@pytest.mark.django_db
def test_seed_demo_is_idempotent(tmp_path):
    creds = tmp_path / 'creds.txt'
    call_command('seed_demo', '--days-back', '2', '--days-forward', '2', '--credentials-file', str(creds),
                 stdout=StringIO())
    bookings, profiles = Booking.objects.count(), SpecialistProfile.objects.count()
    assert profiles == 5 and bookings > 0
    assert 'demo_admin' in creds.read_text()

    call_command('seed_demo', '--credentials-file', str(creds), stdout=StringIO())
    assert (Booking.objects.count(), SpecialistProfile.objects.count()) == (bookings, profiles)


@pytest.mark.django_db
def test_seed_demo_refuses_on_prod(settings, tmp_path):
    settings.ENVIRONMENT = 'prod'
    with pytest.raises(CommandError):
        call_command('seed_demo', '--credentials-file', str(tmp_path / 'c.txt'), stdout=StringIO())
    assert not SpecialistProfile.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_data_audit_finds_problems_and_changes_nothing(variant, cabinet, specialist):
    # Две пересекающиеся брони одного мастера и учётка с дефолтным паролем.
    f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=cabinet, start_time=f.tomorrow_at(10))
    f.BookingFactory(service_variant=variant, specialist=specialist, cabinet=f.CabinetFactory(
        cabinet_type=cabinet.cabinet_type), start_time=f.tomorrow_at(10, 30))
    weak = f.UserFactory(username='old_spec', password='specialist123')  # factory.django.Password хеширует
    password_hash = weak.password

    out = StringIO()
    call_command('data_audit', '--json', stdout=out)
    report = json.loads(out.getvalue())

    assert report['overlapping_bookings_specialist']['count'] == 1
    assert report['users_with_default_password']['examples'] == ['old_spec']
    assert report['migrations']['unapplied'] == []
    weak.refresh_from_db()
    assert weak.password == password_hash  # хеш не пересохранён


@pytest.mark.django_db(transaction=True)
def test_data_audit_runs_in_read_only_transaction(monkeypatch):
    """Любая запись внутри аудита отклоняется самим Postgres."""
    from booking.management.commands import data_audit

    def sneaky_write(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE booking_systemsettings SET buffer_time_minutes = 99")
        return {}

    monkeypatch.setattr(data_audit.Command, '_summary', sneaky_write)
    with pytest.raises(Exception, match='read-only'):
        call_command('data_audit', stdout=StringIO())
