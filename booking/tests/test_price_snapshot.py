"""Снимок цены в брони: отчёты не меняются задним числом при смене прайса."""
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.db.models import Sum
from django.urls import reverse

from booking.booking_service import booking_snapshot, delete_booking
from booking.models import Booking, DeletedBooking
from booking.restore_utils import restore_booking
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


def test_new_booking_gets_snapshot(booking, variant):
    assert booking.price_at_booking == variant.price == Decimal('2000.00')
    assert Booking.objects.get(pk=booking.pk).price_at_booking == Decimal('2000.00')


def test_price_change_keeps_old_booking_price(booking, variant):
    variant.price = Decimal('3500.00')
    variant.save()
    booking.refresh_from_db()
    assert booking.price_at_booking == Decimal('2000.00')
    assert booking.effective_price == Decimal('2000.00')


def test_status_comment_and_move_do_not_touch_snapshot(booking, variant):
    variant.price = Decimal('3500.00')
    variant.save()
    booking = Booking.objects.get(pk=booking.pk)
    booking.status = 'paid'
    booking.comment = 'x'
    booking.save()
    booking.start_time = f.tomorrow_at(14)
    booking.save()
    booking.refresh_from_db()
    assert booking.price_at_booking == Decimal('2000.00')


def test_variant_change_updates_snapshot(booking, service):
    other = f.ServiceVariantFactory(service=service, name_suffix='90 мин', duration_minutes=90, price=Decimal('3000'))
    booking = Booking.objects.get(pk=booking.pk)
    booking.service_variant = other
    booking.save()
    assert Booking.objects.get(pk=booking.pk).price_at_booking == Decimal('3000.00')


def test_update_fields_includes_snapshot_when_variant_changed(booking, service):
    other = f.ServiceVariantFactory(service=service, name_suffix='90 мин', duration_minutes=90, price=Decimal('3000'))
    booking = Booking.objects.get(pk=booking.pk)
    booking.service_variant = other
    booking.save(update_fields=['service_variant'])
    assert Booking.objects.get(pk=booking.pk).price_at_booking == Decimal('3000.00')


def test_null_snapshot_not_filled_by_plain_edit_and_falls_back(booking, variant):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    booking = Booking.objects.get(pk=booking.pk)
    booking.status = 'paid'
    booking.save()
    booking.refresh_from_db()
    assert booking.price_at_booking is None
    assert booking.effective_price == variant.price
    variant.price = Decimal('999.00')
    variant.save()
    booking.refresh_from_db()
    # смена цены замораживает старую цену у броней без снимка (см. ServiceVariant.save)
    assert booking.effective_price == Decimal('2000.00')


def test_api_report_equal_for_null_and_snapshot_survives_price_change(api_admin, booking, variant):
    url = '/api/v1/reports/summary/?start_date=2000-01-01&end_date=2999-01-01'

    def revenue():
        return Decimal(str(api_admin.get(url).json()['by_service'][0]['revenue']))

    assert revenue() == Decimal('2000.00')
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    assert revenue() == Decimal('2000.00')  # NULL → текущая цена: числа те же
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=Decimal('2000.00'))
    variant.price = Decimal('5000.00')
    variant.save()
    assert revenue() == Decimal('2000.00')  # снимок защищает историю


def test_expr_matches_effective_price(booking, variant):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    total = Booking.objects.aggregate(t=Sum(Booking.effective_price_expr()))['t']
    assert total == variant.price


def test_csv_uses_snapshot(admin_client_, booking, variant):
    variant.price = Decimal('7777.00')
    variant.save()
    day = booking.start_time.date().isoformat()
    response = admin_client_.get(reverse('download_report'), {'start_date': day, 'end_date': day})
    body = response.content.decode()
    assert response.status_code == 200
    assert '2000,00' in body and '7777' not in body


def test_archive_restore_preserves_price(booking, variant, admin_user):
    variant.price = Decimal('4000.00')
    variant.save()
    booking = Booking.objects.get(pk=booking.pk)
    assert booking_snapshot(booking)['price_at_booking'] == '2000.00'
    delete_booking(booking, user=admin_user)
    archived = DeletedBooking.objects.get()
    ok, restored, message = restore_booking(archived.pk, admin_user, force=True)
    assert ok, message
    assert Booking.objects.get(pk=restored.pk).price_at_booking == Decimal('2000.00')


def test_old_archive_without_key_restores(booking, variant, admin_user):
    delete_booking(booking, user=admin_user)
    archived = DeletedBooking.objects.get()
    archived.booking_data.pop('price_at_booking', None)
    archived.booking_data['schema_version'] = 1
    archived.save()
    ok, restored, message = restore_booking(archived.pk, admin_user, force=True)
    assert ok, message
    assert Booking.objects.get(pk=restored.pk).price_at_booking == variant.price


def test_serializer_exposes_read_only(api_admin, booking):
    data = api_admin.get(f'/api/v1/bookings/{booking.pk}/').json()
    assert data['price_at_booking'] == '2000.00'
    api_admin.patch(f'/api/v1/bookings/{booking.pk}/', {'price_at_booking': '1.00', 'comment': 'z'}, format='json')
    assert Booking.objects.get(pk=booking.pk).price_at_booking == Decimal('2000.00')


# --- backfill ----------------------------------------------------------------------------------

def run_backfill(*args):
    out = StringIO()
    call_command('backfill_booking_prices', *args, stdout=out)
    return out.getvalue()


def test_backfill_dry_run_apply_idempotent(booking, other_booking, variant):
    Booking.objects.update(price_at_booking=None)
    before = list(Booking.objects.order_by('pk').values('pk', 'end_time', 'status', 'start_time'))
    out = run_backfill()
    assert 'DRY-RUN' in out and 'Всего броней без зафиксированной цены: 2' in out
    assert Booking.objects.filter(price_at_booking__isnull=True).count() == 2

    run_backfill('--apply', '--batch-size', '1')
    assert set(Booking.objects.values_list('price_at_booking', flat=True)) == {variant.price}
    assert list(Booking.objects.order_by('pk').values('pk', 'end_time', 'status', 'start_time')) == before

    assert 'Нечего заполнять' in run_backfill('--apply')


# --- смена цены до backfill не переписывает историю ------------------------------------------------

def _ui_set_price(client, service, variant, price):
    return client.post(f'/services/{service.pk}/', {
        'action': 'variant_save', 'variant_id': variant.pk, f'v{variant.pk}-name_suffix': variant.name_suffix,
        f'v{variant.pk}-duration_minutes': variant.duration_minutes, f'v{variant.pk}-price': price})


def test_price_change_before_backfill_freezes_null_bookings(admin_client_, service, variant, booking):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    _ui_set_price(admin_client_, service, variant, '9000')
    booking = Booking.objects.get(pk=booking.pk)
    assert booking.price_at_booking == Decimal('2000.00')
    assert booking.effective_price == Decimal('2000.00')


def test_price_change_before_backfill_archived_restores_old_price(admin_client_, admin_user, service, variant, booking):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    booking = Booking.objects.get(pk=booking.pk)
    delete_booking(booking, user=admin_user)
    archived = DeletedBooking.objects.get()
    archived.booking_data['price_at_booking'] = None
    archived.save()
    _ui_set_price(admin_client_, service, variant, '9000')
    archived.refresh_from_db()
    assert archived.booking_data['price_at_booking'] == '2000.00'
    ok, restored, message = restore_booking(archived.pk, admin_user, force=True)
    assert ok, message
    assert Booking.objects.get(pk=restored.pk).price_at_booking == Decimal('2000.00')


def test_unchanged_price_touches_nothing(admin_client_, service, variant, booking):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    _ui_set_price(admin_client_, service, variant, '2000')
    assert Booking.objects.get(pk=booking.pk).price_at_booking is None


def test_price_change_via_model_save_also_freezes(variant, booking):
    Booking.objects.filter(pk=booking.pk).update(price_at_booking=None)
    variant.price = Decimal('1.00')
    variant.save()
    assert Booking.objects.get(pk=booking.pk).price_at_booking == Decimal('2000.00')
