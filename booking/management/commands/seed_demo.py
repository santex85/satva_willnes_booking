"""
Наполнение ЛОКАЛЬНОЙ/ТЕСТОВОЙ базы демо-данными.

Заменяет init_data.py, generate_test_data.py и create_specialist_schedule.py.

    python manage.py seed_demo                 # справочники + админ + 5 специалистов + брони
    python manage.py seed_demo --no-bookings   # без броней
    python manage.py seed_demo --seed 7        # другой набор случайных броней

Безопасность:
  * на проде (settings.ENVIRONMENT == 'prod') команда отказывается работать;
  * пароли генерируются случайно и пишутся в .dev/demo_credentials.txt (каталог в .gitignore);
  * команда идемпотентна: повторный запуск не плодит дубликаты справочников и пользователей.
"""
import random
import secrets
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from booking.guest_utils import normalize_guest_name
from booking.models import (
    Booking,
    Cabinet,
    CabinetType,
    Guest,
    ScheduleTemplate,
    ScheduleTemplateDay,
    Service,
    ServiceVariant,
    SpecialistProfile,
    SpecialistSchedule,
    SystemSettings,
)

CABINETS = [
    ('Кабинет 1', 'Массажный'),
    ('Кабинет 2', 'Массажный'),
    ('Кабинет 3', 'Массажный'),
    ('Косметологический кабинет 1', 'Косметологический'),
    ('Косметологический кабинет 2', 'Косметологический'),
    ('VIP Комната 1', 'VIP'),
]

# (услуга, описание, тип кабинета, [(суффикс, минуты, цена)])
SERVICES = [
    ('Тайский массаж', 'Классический тайский массаж', 'Массажный',
     [('60 мин', 60, 2000), ('90 мин', 90, 2800), ('120 мин', 120, 3500)]),
    ('Уход за лицом', 'Профессиональный уход за лицом', 'Косметологический',
     [('60 мин', 60, 2500), ('90 мин', 90, 3500)]),
    ('Массаж лица', 'Омолаживающий массаж лица', 'Косметологический',
     [('45 мин', 45, 1800)]),
    ('VIP Комплекс', 'Эксклюзивный VIP комплекс услуг', 'VIP',
     [('120 мин', 120, 5000)]),
]

# (логин, ФИО, услуги, рабочие дни 0=Пн)
SPECIALISTS = [
    ('demo_spec1', 'Иванова Анна', ['Тайский массаж'], [0, 1, 2, 3, 4]),
    ('demo_spec2', 'Петров Сергей', ['Тайский массаж', 'VIP Комплекс'], [0, 1, 2, 3, 4, 5]),
    ('demo_spec3', 'Сидорова Мария', ['Уход за лицом', 'Массаж лица'], [1, 2, 3, 4, 5]),
    ('demo_spec4', 'Ким Ольга', ['Массаж лица', 'Тайский массаж'], [0, 2, 4, 5, 6]),
    ('demo_spec5', 'Смирнов Павел', ['VIP Комплекс'], [3, 4, 5, 6]),
]

GUEST_NAMES = [
    'Новикова Ольга', 'Фролов Владимир', 'John Smith', 'Maria Lopez', 'Иванов Пётр',
    'Anna Müller', 'Ли Мин', 'Козлов Дмитрий', 'Emma Brown', 'Соколова Елена',
    'Wang Wei', 'Орлова Наталья',
]

STATUSES_PAST = ['completed'] * 6 + ['paid'] * 2 + ['canceled']
STATUSES_FUTURE = ['confirmed'] * 6 + ['unconfirmed'] * 2 + ['paid'] + ['canceled']


class Command(BaseCommand):
    help = 'Наполнить локальную/тестовую БД демо-данными (на проде не работает)'

    def add_arguments(self, parser):
        parser.add_argument('--no-bookings', action='store_true', help='Не создавать брони')
        parser.add_argument('--seed', type=int, default=42, help='Seed генератора случайных броней')
        parser.add_argument('--days-back', type=int, default=21)
        parser.add_argument('--days-forward', type=int, default=14)
        parser.add_argument(
            '--credentials-file',
            default=str(Path(settings.BASE_DIR) / '.dev' / 'demo_credentials.txt'),
            help='Куда записать логины и пароли демо-пользователей',
        )

    def handle(self, *args, **options):
        environment = getattr(settings, 'ENVIRONMENT', 'unknown')
        if environment == 'prod':
            raise CommandError('seed_demo запрещено запускать на проде (ENVIRONMENT=prod).')

        rng = random.Random(options['seed'])
        credentials = []

        system_settings = SystemSettings.get_solo()
        notifications_were_on = system_settings.send_email_notifications
        if notifications_were_on:
            # Не рассылаем письма специалистам при генерации броней.
            system_settings.send_email_notifications = False
            system_settings.save(update_fields=['send_email_notifications'])

        try:
            with transaction.atomic():
                groups = {name: Group.objects.get_or_create(name=name)[0]
                          for name in ('SuperAdmin', 'Admin', 'Specialist')}
                services = self._reference_data()
                credentials.append(self._user('demo_admin', 'Демо Администратор', groups['Admin']))
                specialists = []
                for username, full_name, service_names, workdays in SPECIALISTS:
                    credentials.append(self._user(username, full_name, groups['Specialist']))
                    specialists.append(self._specialist(username, full_name, service_names, workdays, services))
                self._schedule_template()

                created = 0
                if options['no_bookings']:
                    pass
                elif Booking.objects.exists():
                    self.stdout.write('Брони уже есть — новые не генерируются (идемпотентность). '
                                      'Для чистого набора: make dev-reset.')
                else:
                    created = self._bookings(rng, specialists, options['days_back'], options['days_forward'])
        finally:
            if notifications_were_on:
                system_settings.send_email_notifications = True
                system_settings.save(update_fields=['send_email_notifications'])

        self._write_credentials(options['credentials_file'], credentials)
        self.stdout.write(self.style.SUCCESS(
            f'Готово: специалистов {SpecialistProfile.objects.count()}, '
            f'услуг {Service.objects.count()}, кабинетов {Cabinet.objects.count()}, '
            f'гостей {Guest.objects.count()}, броней создано {created} '
            f'(всего {Booking.objects.count()}).'
        ))
        new_logins = [c for c in credentials if c[1]]
        if new_logins:
            self.stdout.write(f'Пароли новых пользователей записаны в {options["credentials_file"]}')

    # ------------------------------------------------------------------ helpers

    def _reference_data(self):
        types = {}
        for _, type_name in CABINETS:
            types[type_name] = CabinetType.objects.get_or_create(name=type_name)[0]
        for name, type_name in CABINETS:
            Cabinet.objects.get_or_create(name=name, cabinet_type=types[type_name], defaults={'is_active': True})

        services = {}
        for name, description, type_name, variants in SERVICES:
            service, _ = Service.objects.get_or_create(name=name, defaults={'description': description})
            service.required_cabinet_types.add(types[type_name])
            for suffix, minutes, price in variants:
                ServiceVariant.objects.get_or_create(
                    service=service,
                    name_suffix=suffix,
                    defaults={'duration_minutes': minutes, 'price': Decimal(price)},
                )
            services[name] = service
        return services

    def _user(self, username, full_name, group):
        """Создаёт пользователя, если его нет. Возвращает (логин, новый_пароль|None)."""
        user, created = User.objects.get_or_create(username=username)
        password = None
        if created:
            password = secrets.token_urlsafe(9)
            first, _, last = full_name.partition(' ')
            user.first_name, user.last_name = last or first, first if last else ''
            user.email = f'{username}@example.test'
            user.set_password(password)
            user.save()
        user.groups.add(group)
        return username, password

    def _specialist(self, username, full_name, service_names, workdays, services):
        user = User.objects.get(username=username)
        profile, _ = SpecialistProfile.objects.get_or_create(user=user, defaults={'full_name': full_name})
        profile.services_can_perform.add(*[services[n] for n in service_names])
        for day in workdays:
            SpecialistSchedule.objects.get_or_create(
                specialist=profile,
                day_of_week=day,
                defaults={'start_time': time(9, 0), 'end_time': time(20, 0)},
            )
        return profile

    def _schedule_template(self):
        template, created = ScheduleTemplate.objects.get_or_create(
            name='Пн–Пт 09:00–18:00',
            defaults={'description': 'Демо-шаблон: будни с 9 до 18'},
        )
        if created:
            for day in range(5):
                ScheduleTemplateDay.objects.create(
                    template=template, day_of_week=day, start_time=time(9, 0), end_time=time(18, 0),
                )

    def _bookings(self, rng, specialists, days_back, days_forward):
        admin = User.objects.get(username='demo_admin')
        buffer_minutes = SystemSettings.get_solo().buffer_time_minutes
        today = timezone.localdate()
        created = 0
        for offset in range(-days_back, days_forward + 1):
            day = today + timedelta(days=offset)
            for specialist in specialists:
                schedule = specialist.schedules.filter(day_of_week=day.weekday()).first()
                if not schedule:
                    continue
                variants = list(ServiceVariant.objects.filter(
                    service__in=specialist.services_can_perform.all()
                ).select_related('service'))
                cursor = datetime.combine(day, schedule.start_time)
                day_end = datetime.combine(day, schedule.end_time)
                for _ in range(rng.randint(0, 3)):
                    variant = rng.choice(variants)
                    cursor += timedelta(minutes=rng.choice([0, 30, 60, 90]))
                    if cursor + timedelta(minutes=variant.duration_minutes) > day_end:
                        break
                    start = timezone.make_aware(cursor)
                    end = start + timedelta(minutes=variant.duration_minutes + buffer_minutes)
                    busy_cabinets = Booking.objects.filter(
                        start_time__lt=end, end_time__gt=start,
                    ).values_list('cabinet_id', flat=True)
                    cabinet = Cabinet.objects.filter(
                        cabinet_type__in=variant.service.required_cabinet_types.all(), is_active=True,
                    ).exclude(pk__in=busy_cabinets).order_by('pk').first()
                    if cabinet is None:
                        cursor += timedelta(minutes=30)
                        continue
                    name = rng.choice(GUEST_NAMES)
                    guest, _ = Guest.objects.get_or_create(
                        normalized_name=normalize_guest_name(name), defaults={'display_name': name},
                    )
                    statuses = STATUSES_PAST if offset < 0 else STATUSES_FUTURE
                    Booking.objects.create(
                        guest=guest,
                        guest_name=name,
                        guest_room_number=str(rng.randint(101, 320)),
                        service_variant=variant,
                        specialist=specialist,
                        cabinet=cabinet,
                        start_time=start,
                        created_by=admin,
                        status=rng.choice(statuses),
                    )
                    created += 1
                    cursor += timedelta(minutes=variant.duration_minutes + buffer_minutes)
        return created

    def _write_credentials(self, path, credentials):
        new = [(login, password) for login, password in credentials if password]
        if not new:
            return
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as fh:
            fh.write(f'# seed_demo {timezone.localtime():%Y-%m-%d %H:%M} (только локальная/тестовая БД)\n')
            for login, password in new:
                fh.write(f'{login}\t{password}\n')
