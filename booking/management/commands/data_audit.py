"""
Read-only аудит целостности данных. Безопасно запускать на проде.

    docker compose exec web python manage.py data_audit
    docker compose exec web python manage.py data_audit --json > audit.json
    python manage.py data_audit --examples 20

Команда ничего не изменяет: все запросы выполняются в транзакции
`SET TRANSACTION READ ONLY` (Postgres отклонит любую запись), а пароли
проверяются функцией hashers.check_password без пересохранения хеша.

Нужна перед изменениями, которые ужесточают правила (CHECK-ограничения,
единая проверка конфликтов, статусы сотрудников): она показывает, какие
существующие записи этим правилам уже не соответствуют.
"""
import json
from collections import OrderedDict

from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from booking.guest_utils import normalize_guest_name
from booking.models import (
    Booking,
    ScheduleTemplateDay,
    ServiceVariant,
    SpecialistProfile,
    SpecialistSchedule,
)

# Пароли, которые использовались в демо/инициализирующих скриптах репозитория.
KNOWN_DEFAULT_PASSWORDS = ['specialist123', 'admin123', 'admin', 'password', '12345678']

ACTIVE_BOOKING_SQL = "b.status <> 'canceled'"


class Command(BaseCommand):
    help = 'Read-only проверка целостности данных (безопасно для прода)'

    def add_arguments(self, parser):
        parser.add_argument('--examples', type=int, default=5, help='Сколько примеров показывать на проверку')
        parser.add_argument('--json', action='store_true', help='Вывести результат в JSON')
        parser.add_argument('--skip-passwords', action='store_true',
                            help='Не проверять учётки на известные дефолтные пароли')

    def handle(self, *args, **options):
        self.limit = options['examples']
        results = OrderedDict()
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION READ ONLY')
            results['summary'] = self._summary()
            results['migrations'] = self._migrations()
            results['overlapping_bookings_specialist'] = self._overlaps('specialist_id')
            results['overlapping_bookings_cabinet'] = self._overlaps('cabinet_id')
            results['bookings_end_not_after_start'] = self._qs_check(
                Booking.objects.extra(where=['end_time <= start_time']),
                lambda b: f'#{b.pk} {timezone.localtime(b.start_time):%Y-%m-%d %H:%M} → {timezone.localtime(b.end_time):%H:%M}',
            )
            results['bookings_in_cabinet_closures'] = self._bookings_in_closures()
            results['future_bookings_outside_schedule'] = self._outside_schedule()
            results['schedules_end_not_after_start'] = self._qs_check(
                SpecialistSchedule.objects.extra(where=['end_time <= start_time']).select_related('specialist'),
                lambda s: f'{s.specialist.full_name}: день {s.day_of_week} {s.start_time}–{s.end_time}',
            )
            results['template_days_end_not_after_start'] = self._qs_check(
                ScheduleTemplateDay.objects.extra(where=['end_time <= start_time']).select_related('template'),
                lambda d: f'{d.template.name}: день {d.day_of_week} {d.start_time}–{d.end_time}',
            )
            results['service_variants_invalid'] = self._qs_check(
                ServiceVariant.objects.extra(where=['price < 0 OR duration_minutes = 0']).select_related('service'),
                lambda v: f'#{v.pk} {v}: {v.duration_minutes} мин, {v.price}',
            )
            results['specialist_group_without_profile'] = self._qs_check(
                User.objects.filter(groups__name='Specialist', specialistprofile__isnull=True).distinct(),
                lambda u: f'{u.username} (id={u.pk}, active={u.is_active})',
            )
            results['profile_without_specialist_group'] = self._qs_check(
                SpecialistProfile.objects.exclude(user__groups__name='Specialist').select_related('user'),
                lambda p: f'{p.full_name} ({p.user.username})',
            )
            results['profile_of_inactive_user'] = self._qs_check(
                SpecialistProfile.objects.filter(user__is_active=False).select_related('user'),
                lambda p: f'{p.full_name} ({p.user.username})',
            )
            results['profile_without_services'] = self._qs_check(
                SpecialistProfile.objects.filter(services_can_perform__isnull=True).select_related('user'),
                lambda p: f'{p.full_name} ({p.user.username})',
            )
            results['profile_without_schedule'] = self._qs_check(
                SpecialistProfile.objects.filter(schedules__isnull=True).select_related('user'),
                lambda p: f'{p.full_name} ({p.user.username})',
            )
            results['admin_group_without_is_staff'] = self._qs_check(
                User.objects.filter(groups__name__in=['Admin', 'SuperAdmin'], is_staff=False,
                                    is_superuser=False).distinct(),
                lambda u: u.username,
                severity='info',
            )
            results['users_without_email'] = self._qs_check(
                User.objects.filter(is_active=True, email=''),
                lambda u: u.username,
                severity='info',
            )
            results['bookings_without_guest'] = self._qs_check(
                Booking.objects.filter(guest__isnull=True),
                lambda b: f'#{b.pk} {b.guest_name!r}',
                severity='info',
            )
            results['bookings_guest_name_mismatch'] = self._guest_mismatch()
            if not options['skip_passwords']:
                results['users_with_default_password'] = self._default_passwords()

        if options['json']:
            self.stdout.write(json.dumps(results, ensure_ascii=False, indent=2, default=str))
        else:
            self._print(results)

    # ------------------------------------------------------------------ checks

    def _check(self, count, examples, severity='warning'):
        return {'count': count, 'severity': severity if count else 'ok', 'examples': examples[: self.limit]}

    def _qs_check(self, queryset, fmt, severity='warning'):
        count = queryset.count()
        examples = [fmt(obj) for obj in queryset[: self.limit]] if count else []
        return self._check(count, examples, severity)

    def _summary(self):
        from django.apps import apps
        counts = OrderedDict()
        for model in apps.get_app_config('booking').get_models():
            counts[model.__name__] = model.objects.count()
        counts['User'] = User.objects.count()
        counts['now'] = timezone.localtime().isoformat()
        return counts

    def _migrations(self):
        executor = MigrationExecutor(connection)
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        applied = sorted(k for k in executor.loader.applied_migrations if k[0] == 'booking')
        return {
            'booking_last_applied': applied[-1][1] if applied else None,
            'unapplied': [f'{m.app_label}.{m.name}' for m, _ in plan],
        }

    def _overlaps(self, column):
        sql = f"""
            SELECT a.id, b.id, a.start_time, a.{column}
            FROM booking_booking a
            JOIN booking_booking b
              ON a.{column} = b.{column}
             AND a.id < b.id
             AND a.start_time < b.end_time
             AND b.start_time < a.end_time
            WHERE a.status <> 'canceled' AND {ACTIVE_BOOKING_SQL}
            ORDER BY a.start_time DESC
        """
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM ({sql}) t')
            count = cursor.fetchone()[0]
            cursor.execute(sql + ' LIMIT %s', [self.limit])
            rows = cursor.fetchall()
        examples = [f'#{a} и #{b} ({timezone.localtime(start):%Y-%m-%d %H:%M}, {column}={key})'
                    for a, b, start, key in rows]
        return self._check(count, examples)

    def _bookings_in_closures(self):
        sql = f"""
            SELECT b.id, c.id, b.start_time
            FROM booking_booking b
            JOIN booking_cabinetclosure c
              ON c.cabinet_id = b.cabinet_id
             AND b.start_time < c.end_time
             AND c.start_time < b.end_time
            WHERE {ACTIVE_BOOKING_SQL}
            ORDER BY b.start_time DESC
        """
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) FROM ({sql}) t')
            count = cursor.fetchone()[0]
            cursor.execute(sql + ' LIMIT %s', [self.limit])
            rows = cursor.fetchall()
        return self._check(count, [f'бронь #{b} в закрытии #{c} ({timezone.localtime(s):%Y-%m-%d %H:%M})'
                                   for b, c, s in rows])

    def _outside_schedule(self):
        """Будущие активные брони, не попадающие в график специалиста (по локальному времени)."""
        now = timezone.now()
        schedules = {}
        for s in SpecialistSchedule.objects.all():
            schedules[(s.specialist_id, s.day_of_week)] = (s.start_time, s.end_time)
        bad = []
        qs = (Booking.objects.filter(start_time__gte=now).exclude(status='canceled')
              .select_related('specialist').order_by('start_time'))
        for b in qs.iterator():
            start = timezone.localtime(b.start_time)
            window = schedules.get((b.specialist_id, start.weekday()))
            if window is None or not (window[0] <= start.time() < window[1]):
                bad.append(f'#{b.pk} {b.specialist.full_name} {start:%Y-%m-%d %H:%M}')
        return self._check(len(bad), bad, severity='info')

    def _guest_mismatch(self):
        bad = []
        qs = Booking.objects.filter(guest__isnull=False).select_related('guest').only(
            'id', 'guest_name', 'guest__normalized_name')
        for b in qs.iterator():
            if normalize_guest_name(b.guest_name) != b.guest.normalized_name:
                bad.append(f'#{b.pk} guest_name={b.guest_name!r} guest={b.guest.normalized_name!r}')
        return self._check(len(bad), bad)

    def _default_passwords(self):
        bad = []
        for user in User.objects.filter(is_active=True).only('id', 'username', 'password'):
            for candidate in KNOWN_DEFAULT_PASSWORDS:
                # hashers.check_password без setter — хеш не пересохраняется.
                if check_password(candidate, user.password):
                    bad.append(user.username)
                    break
        return self._check(len(bad), bad, severity='critical' if bad else 'ok')

    # ------------------------------------------------------------------ output

    def _print(self, results):
        w = self.stdout.write
        w(self.style.MIGRATE_HEADING('Сводка'))
        for key, value in results['summary'].items():
            w(f'  {key}: {value}')
        mig = results['migrations']
        w(self.style.MIGRATE_HEADING('Миграции'))
        w(f"  booking: последняя применённая {mig['booking_last_applied']}")
        w(f"  не применены: {', '.join(mig['unapplied']) or 'нет'}")
        w(self.style.MIGRATE_HEADING('Проверки'))
        problems = 0
        for key, value in results.items():
            if key in ('summary', 'migrations'):
                continue
            severity = value['severity']
            style = {
                'ok': self.style.SUCCESS,
                'info': self.style.NOTICE,
                'warning': self.style.WARNING,
                'critical': self.style.ERROR,
            }.get(severity, str)
            w(style(f'  [{severity}] {key}: {value["count"]}'))
            for example in value['examples']:
                w(f'      - {example}')
            if severity in ('warning', 'critical'):
                problems += 1
        w('')
        w(f'Проверок с замечаниями: {problems}. Данные не изменялись (READ ONLY).')
