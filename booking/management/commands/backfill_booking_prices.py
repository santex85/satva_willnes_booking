"""
Бэкфилл «цены на момент записи» (Booking.price_at_booking) для старых броней.

Старые брони созданы до появления снимка цены: в отчётах для них берётся ТЕКУЩАЯ цена варианта
услуги. Команда фиксирует её, чтобы последующие изменения прайса не меняли историю.

По умолчанию — DRY-RUN (ничего не пишет, только показывает количество по вариантам).

    python manage.py backfill_booking_prices            # предпросмотр
    python manage.py backfill_booking_prices --apply    # записать (пачками, идемпотентно)

Пишет только через queryset.update() — save() не вызывается, end_time/статус/гость не затрагиваются.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, OuterRef, Subquery

from booking.models import Booking, ServiceVariant


class Command(BaseCommand):
    help = 'Заполняет price_at_booking текущей ценой варианта для броней, где оно пусто (по умолчанию dry-run)'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Реально записать изменения (без флага — dry-run)')
        parser.add_argument('--batch-size', type=int, default=500, help='Размер пачки (по умолчанию 500)')

    def handle(self, *args, **options):
        apply = options['apply']
        batch_size = max(1, options['batch_size'])
        pending = Booking.objects.filter(price_at_booking__isnull=True)

        rows = (pending.values('service_variant_id', 'service_variant__service__name',
                               'service_variant__name_suffix', 'service_variant__price')
                .annotate(n=Count('id')).order_by('service_variant__service__name', 'service_variant__name_suffix'))
        total = 0
        self.stdout.write(self.style.SUCCESS('Бэкфилл цены на момент записи'))
        if not apply:
            self.stdout.write(self.style.WARNING('РЕЖИМ DRY-RUN: ничего не записывается. Для записи добавьте --apply.'))
        for row in rows:
            total += row['n']
            self.stdout.write(f"  #{row['service_variant_id']} {row['service_variant__service__name']} — "
                              f"{row['service_variant__name_suffix']}: {row['n']} броней × {row['service_variant__price']}")
        self.stdout.write(f'Всего броней без зафиксированной цены: {total}')

        if total == 0:
            self.stdout.write(self.style.SUCCESS('Нечего заполнять.'))
            return
        if not apply:
            return

        price = Subquery(ServiceVariant.objects.filter(pk=OuterRef('service_variant_id')).values('price')[:1])
        filled = 0
        while True:
            ids = list(pending.order_by('pk').values_list('pk', flat=True)[:batch_size])
            if not ids:
                break
            with transaction.atomic():
                filled += Booking.objects.filter(pk__in=ids, price_at_booking__isnull=True).update(
                    price_at_booking=price)
            self.stdout.write(f'  записано: {filled}/{total}')
        self.stdout.write(self.style.SUCCESS(f'Готово. Заполнено броней: {filled}'))
