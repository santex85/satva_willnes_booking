from django.db import models
from django.contrib.auth.models import User
from solo.models import SingletonModel
from datetime import timedelta
from django.utils import timezone
import calendar


class SystemSettings(SingletonModel):
    """Глобальные настройки системы"""
    spa_open_time = models.TimeField(default='09:00', verbose_name='Время открытия')
    spa_close_time = models.TimeField(default='21:00', verbose_name='Время закрытия')
    buffer_time_minutes = models.PositiveIntegerField(
        default=15,
        help_text="Время на уборку (в минутах) между бронями.",
        verbose_name='Буферное время (мин)'
    )
    send_email_notifications = models.BooleanField(
        default=True,
        help_text="Отправлять email-уведомления специалистам о новых бронированиях",
        verbose_name='Email уведомления'
    )
    enable_booking_copy_shortcuts = models.BooleanField(
        default=True,
        help_text="Разрешить копирование/вставку бронирований с помощью горячих клавиш на календаре",
        verbose_name='Горячие клавиши копирования брони'
    )

    class Meta:
        verbose_name = 'Настройки системы'
        verbose_name_plural = 'Настройки системы'

    def __str__(self):
        return 'Настройки системы'


class CabinetType(models.Model):
    """Тип кабинета"""
    name = models.CharField(
        max_length=100,
        unique=True,
        help_text="Напр., 'Массажный', 'Косметологический'",
        verbose_name='Название'
    )

    class Meta:
        verbose_name = 'Тип кабинета'
        verbose_name_plural = 'Типы кабинетов'

    def __str__(self):
        return self.name


class Cabinet(models.Model):
    """Кабинет"""
    name = models.CharField(
        max_length=100,
        help_text="Напр., 'Кабинет 1', 'VIP Комната'",
        verbose_name='Название'
    )
    cabinet_type = models.ForeignKey(
        CabinetType,
        on_delete=models.PROTECT,
        related_name='cabinets',
        verbose_name='Тип кабинета'
    )
    is_active = models.BooleanField(default=True, verbose_name='Активен')

    class Meta:
        verbose_name = 'Кабинет'
        verbose_name_plural = 'Кабинеты'

    def __str__(self):
        return self.name


class Service(models.Model):
    """Услуга"""
    name = models.CharField(
        max_length=200,
        help_text="Напр., 'Тайский массаж'",
        verbose_name='Название'
    )
    description = models.TextField(blank=True, verbose_name='Описание')
    required_cabinet_types = models.ManyToManyField(
        CabinetType,
        help_text="Какие типы кабинетов нужны для этой услуги.",
        verbose_name='Требуемые типы кабинетов'
    )

    class Meta:
        verbose_name = 'Услуга'
        verbose_name_plural = 'Услуги'

    def __str__(self):
        return self.name


class ServiceVariant(models.Model):
    """Вариант услуги"""
    service = models.ForeignKey(
        Service,
        on_delete=models.CASCADE,
        related_name='variants',
        verbose_name='Услуга'
    )
    name_suffix = models.CharField(
        max_length=100,
        help_text="Напр., '60 мин', '90 мин', 'Интенсив'",
        verbose_name='Суффикс названия'
    )
    duration_minutes = models.PositiveIntegerField(verbose_name='Длительность (мин)')
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        verbose_name='Цена'
    )

    class Meta:
        verbose_name = 'Вариант услуги'
        verbose_name_plural = 'Варианты услуг'

    def save(self, *args, **kwargs):
        """
        Перед сменой цены фиксируем СТАРУЮ цену в бронях и архивных бронях, где снимка ещё нет
        (пока не выполнен backfill_booking_prices), иначе новая цена переписала бы историю.
        Работает для любого пути записи (раздел «Услуги», Django-админка, код).
        """
        if self.pk is None or self._state.adding:
            return super().save(*args, **kwargs)
        from django.db import transaction
        with transaction.atomic():
            old = type(self).objects.select_for_update().filter(pk=self.pk).values_list('price', flat=True).first()
            if old is not None and old != self.price:
                Booking.objects.filter(service_variant_id=self.pk, price_at_booking__isnull=True) \
                    .update(price_at_booking=old)
                for archived in DeletedBooking.objects.filter(
                        booking_data__service_variant_id=self.pk, restored=False):
                    if archived.booking_data.get('price_at_booking') is None:
                        archived.booking_data['price_at_booking'] = str(old)
                        archived.save(update_fields=['booking_data'])
            return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.service.name} - {self.name_suffix}"


class SpecialistProfileQuerySet(models.QuerySet):
    def active(self):
        """Работающие специалисты: профиль активен и вход не отключён."""
        return self.filter(status=SpecialistProfile.STATUS_ACTIVE, user__is_active=True)


class SpecialistProfile(models.Model):
    """Профиль специалиста"""
    STATUS_PENDING = 'pending'
    STATUS_ACTIVE = 'active'
    STATUS_INACTIVE = 'inactive'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Заявка'),
        (STATUS_ACTIVE, 'Работает'),
        (STATUS_INACTIVE, 'Отключён'),
    ]

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        help_text="Аккаунт для входа в систему.",
        verbose_name='Пользователь'
    )
    full_name = models.CharField(max_length=200, verbose_name='Полное имя')
    services_can_perform = models.ManyToManyField(
        Service,
        blank=True,
        help_text="Какие услуги может выполнять этот специалист.",
        verbose_name='Может выполнять услуги'
    )
    # db_default: все существующие профили (и вставки старым кодом при откате) — «Работает».
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_default=STATUS_ACTIVE,
        verbose_name='Статус',
        help_text='Заявка — зарегистрировался сам и ждёт подтверждения; Отключён — уволен или не работает.',
    )

    objects = SpecialistProfileQuerySet.as_manager()

    class Meta:
        verbose_name = 'Профиль специалиста'
        verbose_name_plural = 'Профили специалистов'

    def __str__(self):
        return self.full_name


class SpecialistSchedule(models.Model):
    """График работы специалиста"""
    DAYS_OF_WEEK = [
        (0, 'Понедельник'),
        (1, 'Вторник'),
        (2, 'Среда'),
        (3, 'Четверг'),
        (4, 'Пятница'),
        (5, 'Суббота'),
        (6, 'Воскресенье'),
    ]

    specialist = models.ForeignKey(
        SpecialistProfile,
        on_delete=models.CASCADE,
        related_name='schedules',
        verbose_name='Специалист'
    )
    day_of_week = models.IntegerField(choices=DAYS_OF_WEEK, verbose_name='День недели')
    start_time = models.TimeField(verbose_name='Начало работы')
    end_time = models.TimeField(verbose_name='Окончание работы')
    break_start = models.TimeField(null=True, blank=True, verbose_name='Перерыв с')
    break_end = models.TimeField(null=True, blank=True, verbose_name='Перерыв до')

    class Meta:
        verbose_name = 'График работы'
        verbose_name_plural = 'Графики работы'
        unique_together = ('specialist', 'day_of_week')

    def __str__(self):
        day_name = dict(self.DAYS_OF_WEEK)[self.day_of_week]
        return f"{self.specialist.full_name} - {day_name} ({self.start_time}-{self.end_time})"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError('Окончание работы должно быть позже начала.')
        if bool(self.break_start) != bool(self.break_end):
            raise ValidationError('Укажите и начало, и конец перерыва (или оставьте оба пустыми).')
        if self.break_start and self.break_end:
            if self.break_end <= self.break_start:
                raise ValidationError('Конец перерыва должен быть позже начала.')
            if self.break_start <= self.start_time or self.break_end >= self.end_time:
                raise ValidationError('Перерыв должен быть внутри рабочего времени.')


class SpecialistScheduleException(models.Model):
    """
    Исключение из недельного графика на конкретные даты:
      * kind=off   — не работает: весь день/период (время не задано) или часы внутри дня;
      * kind=hours — особые часы работы на эти даты (заменяют недельный график).
    Время вне графика и выходные жёстко блокируют запись к специалисту.
    """
    KIND_OFF = 'off'
    KIND_HOURS = 'hours'
    KIND_CHOICES = [
        (KIND_OFF, 'Не работает'),
        (KIND_HOURS, 'Особые часы работы'),
    ]

    specialist = models.ForeignKey(
        SpecialistProfile,
        on_delete=models.CASCADE,
        related_name='schedule_exceptions',
        verbose_name='Специалист'
    )
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, verbose_name='Тип')
    start_date = models.DateField(verbose_name='С даты')
    end_date = models.DateField(verbose_name='По дату (включительно)')
    start_time = models.TimeField(null=True, blank=True, verbose_name='С')
    end_time = models.TimeField(null=True, blank=True, verbose_name='До')
    comment = models.CharField(max_length=200, blank=True, verbose_name='Комментарий')
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Кем создано'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')

    class Meta:
        verbose_name = 'Исключение в графике'
        verbose_name_plural = 'Исключения в графике (выходные, отпуска, особые часы)'
        ordering = ['start_date', 'start_time']
        indexes = [models.Index(fields=['specialist', 'end_date'])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F('start_date')),
                name='schedexc_end_date_gte_start_date',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(start_time__isnull=True, end_time__isnull=True)
                    | models.Q(start_time__isnull=False, end_time__isnull=False,
                               end_time__gt=models.F('start_time'))
                ),
                name='schedexc_times_both_or_none_and_ordered',
            ),
            models.CheckConstraint(
                condition=~models.Q(kind='hours') | models.Q(start_time__isnull=False),
                name='schedexc_hours_require_times',
            ),
        ]

    def __str__(self):
        period = self.start_date.strftime('%d.%m.%Y')
        if self.end_date != self.start_date:
            period += '–' + self.end_date.strftime('%d.%m.%Y')
        if self.start_time:
            period += f" {self.start_time:%H:%M}–{self.end_time:%H:%M}"
        return f"{self.specialist.full_name}: {self.get_kind_display()} {period}"

    @property
    def is_whole_day(self):
        return self.start_time is None


class ScheduleChangeLog(models.Model):
    """Журнал изменений графика: кто, когда и что поменял."""
    specialist = models.ForeignKey(
        SpecialistProfile,
        on_delete=models.CASCADE,
        related_name='schedule_logs',
        verbose_name='Специалист'
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Кто изменил'
    )
    message = models.TextField(verbose_name='Изменение')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Когда')

    class Meta:
        verbose_name = 'Изменение графика'
        verbose_name_plural = 'Журнал изменений графиков'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.specialist.full_name}: {self.message[:60]}"


class ScheduleTemplate(models.Model):
    """Шаблон расписания для применения к специалистам"""
    name = models.CharField(
        max_length=200,
        verbose_name='Название шаблона',
        help_text='Например: "Стандартное полное рабочее время", "Выходные дни"'
    )
    description = models.TextField(
        blank=True,
        verbose_name='Описание',
        help_text='Описание шаблона расписания'
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='Создано'
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name='Обновлено'
    )

    class Meta:
        verbose_name = 'Шаблон расписания'
        verbose_name_plural = 'Шаблоны расписания'
        ordering = ['name']

    def __str__(self):
        return self.name

    def apply_to_specialist(self, specialist):
        """
        Применить шаблон к специалисту.
        Создает или обновляет записи SpecialistSchedule для дней, указанных в шаблоне.
        """
        for template_day in self.days.all():
            schedule, created = SpecialistSchedule.objects.update_or_create(
                specialist=specialist,
                day_of_week=template_day.day_of_week,
                defaults={
                    'start_time': template_day.start_time,
                    'end_time': template_day.end_time,
                }
            )
        return self.days.count()


class ScheduleTemplateDay(models.Model):
    """День недели в шаблоне расписания"""
    DAYS_OF_WEEK = SpecialistSchedule.DAYS_OF_WEEK

    template = models.ForeignKey(
        ScheduleTemplate,
        on_delete=models.CASCADE,
        related_name='days',
        verbose_name='Шаблон'
    )
    day_of_week = models.IntegerField(
        choices=DAYS_OF_WEEK,
        verbose_name='День недели'
    )
    start_time = models.TimeField(verbose_name='Начало работы')
    end_time = models.TimeField(verbose_name='Окончание работы')

    class Meta:
        verbose_name = 'День шаблона'
        verbose_name_plural = 'Дни шаблона'
        unique_together = ('template', 'day_of_week')
        ordering = ['day_of_week']

    def __str__(self):
        day_name = dict(self.DAYS_OF_WEEK)[self.day_of_week]
        return f"{self.template.name} - {day_name} ({self.start_time}-{self.end_time})"


class BookingSeries(models.Model):
    """Правило для повторяющихся бронирований"""

    FREQUENCY_DAILY = 'daily'
    FREQUENCY_WEEKLY = 'weekly'
    FREQUENCY_MONTHLY = 'monthly'
    FREQUENCY_YEARLY = 'yearly'

    FREQUENCY_CHOICES = [
        (FREQUENCY_DAILY, 'Каждый день'),
        (FREQUENCY_WEEKLY, 'Каждую неделю'),
        (FREQUENCY_MONTHLY, 'Каждый месяц'),
        (FREQUENCY_YEARLY, 'Каждый год'),
    ]

    start_time = models.DateTimeField(verbose_name='Начало серии')
    frequency = models.CharField(max_length=20, choices=FREQUENCY_CHOICES, verbose_name='Частота')
    interval = models.PositiveIntegerField(default=1, verbose_name='Интервал повторов')
    end_date = models.DateField(null=True, blank=True, verbose_name='Дата окончания')
    occurrence_count = models.PositiveIntegerField(null=True, blank=True, verbose_name='Количество повторений')
    weekdays = models.JSONField(default=list, blank=True, verbose_name='Дни недели (для еженедельных повторов)')
    excluded_dates = models.JSONField(default=list, blank=True, verbose_name='Исключенные даты')
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='booking_series',
        verbose_name='Создано пользователем'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлено')

    class Meta:
        verbose_name = 'Серия бронирований'
        verbose_name_plural = 'Серии бронирований'

    def __str__(self):
        return f"Серия #{self.id} ({self.get_frequency_display()})"

    def add_exception(self, date_obj):
        iso_date = date_obj.isoformat()
        if iso_date not in self.excluded_dates:
            self.excluded_dates.append(iso_date)
            self.save(update_fields=['excluded_dates'])

    def remove_exception(self, date_obj):
        iso_date = date_obj.isoformat()
        if iso_date in self.excluded_dates:
            self.excluded_dates.remove(iso_date)
            self.save(update_fields=['excluded_dates'])

    def _add_months(self, dt, months):
        month = dt.month - 1 + months
        year = dt.year + month // 12
        month = month % 12 + 1
        day = min(dt.day, calendar.monthrange(year, month)[1])
        return dt.replace(year=year, month=month, day=day)

    def _add_years(self, dt, years):
        try:
            return dt.replace(year=dt.year + years)
        except ValueError:
            # 29 февраля в невисокосный год -> 28 февраля
            return dt.replace(month=2, day=28, year=dt.year + years)

    # Защита от бесконечных серий: не больше 500 повторений и 5 лет.
    MAX_OCCURRENCES = 500
    MAX_YEARS = 5

    def generate_datetimes(self, *, from_datetime=None):
        """
        Даты начала повторений (aware datetime, по местному времени салона).

        Каждое k-е повторение считается от исходной даты (без накопления сдвига):
          * ежемесячно с 31-го: 31.01 → 28.02 → 31.03 (а не 28.03);
          * ежегодно с 29.02: в невисокосные годы 28.02, в високосные снова 29.02;
          * еженедельно по дням недели: неделя считается от понедельника недели старта,
            дни раньше дня старта в первой неделе пропускаются, в следующих — входят;
            единственный выбранный день недели тоже учитывается.
        Исключённые даты пропускаются и не расходуют количество повторений.
        """
        import datetime as _dt

        start = from_datetime or self.start_time
        if timezone.is_naive(start):
            start = timezone.make_aware(start)
        local_start = timezone.localtime(start)
        start_date, start_clock = local_start.date(), local_start.time().replace(tzinfo=None)
        excluded = {str(d).split('T')[0] for d in (self.excluded_dates or [])}
        interval = max(1, self.interval or 1)
        remaining = self.occurrence_count
        hard_limit = self._add_years(start_date, self.MAX_YEARS)
        limit_date = min(self.end_date, hard_limit) if self.end_date else hard_limit

        def candidates():
            k = 0
            if self.frequency == self.FREQUENCY_WEEKLY:
                weekdays = sorted(set(self.weekdays or [])) or [start_date.weekday()]
                week_start = start_date - _dt.timedelta(days=start_date.weekday())
                while True:
                    base = week_start + _dt.timedelta(weeks=k * interval)
                    for weekday in weekdays:
                        day = base + _dt.timedelta(days=weekday)
                        if day >= start_date:
                            yield day
                    k += 1
            while True:
                if self.frequency == self.FREQUENCY_DAILY:
                    yield start_date + _dt.timedelta(days=k * interval)
                elif self.frequency == self.FREQUENCY_MONTHLY:
                    yield self._add_months(start_date, k * interval)
                elif self.frequency == self.FREQUENCY_YEARLY:
                    yield self._add_years(start_date, k * interval)
                else:
                    if k == 0:
                        yield start_date
                    return
                k += 1

        occurrences = []
        for day in candidates():
            if day > limit_date or len(occurrences) >= self.MAX_OCCURRENCES:
                break
            if remaining is not None and len(occurrences) >= remaining:
                break
            if day.isoformat() in excluded:
                continue
            occurrences.append(timezone.make_aware(_dt.datetime.combine(day, start_clock)))
        return occurrences


class Guest(models.Model):
    """Гость - нормализованная модель для работы с именами"""
    normalized_name = models.CharField(
        max_length=200,
        unique=True,
        db_index=True,
        verbose_name='Нормализованное имя',
        help_text='Имя для поиска и сравнения (автоматически нормализуется)'
    )
    display_name = models.CharField(
        max_length=200,
        verbose_name='Отображаемое имя',
        help_text='Имя как его ввел пользователь (для отображения)'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлено')

    class Meta:
        verbose_name = 'Гость'
        verbose_name_plural = 'Гости'
        ordering = ['normalized_name']
        indexes = [
            models.Index(fields=['normalized_name']),
            models.Index(fields=['display_name']),
        ]

    def __str__(self):
        return self.display_name

    def get_booking_count(self):
        """Количество бронирований у гостя"""
        return self.bookings.count()
    get_booking_count.short_description = 'Бронирований'


class Booking(models.Model):
    """Бронирование"""
    # Статусы, которые НЕ занимают время специалиста и кабинет. Все остальные
    # («Не подтверждено», «Подтверждено», «Оплачено», «Выполнено») — занимают.
    NON_BLOCKING_STATUSES = ('canceled',)

    STATUS_CHOICES = [
        ('unconfirmed', 'Не подтверждено'),
        ('confirmed', 'Подтверждено'),
        ('paid', 'Оплачено'),
        ('completed', 'Выполнено'),
        ('canceled', 'Отменено'),
    ]

    guest = models.ForeignKey(
        Guest,
        on_delete=models.PROTECT,
        related_name='bookings',
        null=True,
        blank=True,
        verbose_name='Гость',
        help_text='Связанный гость (новая система)'
    )
    guest_name = models.CharField(
        max_length=200,
        verbose_name='Имя гостя',
        help_text='Временное поле для обратной совместимости (deprecated)'
    )
    guest_room_number = models.CharField(
        max_length=20,
        blank=True,
        verbose_name='Номер комнаты гостя'
    )
    comment = models.TextField(
        blank=True,
        verbose_name='Комментарий'
    )
    service_variant = models.ForeignKey(
        ServiceVariant,
        on_delete=models.PROTECT,
        verbose_name='Вариант услуги'
    )
    specialist = models.ForeignKey(
        SpecialistProfile,
        on_delete=models.PROTECT,
        verbose_name='Специалист'
    )
    cabinet = models.ForeignKey(
        Cabinet,
        on_delete=models.PROTECT,
        verbose_name='Кабинет'
    )
    start_time = models.DateTimeField(verbose_name='Время начала')
    end_time = models.DateTimeField(
        editable=False,
        help_text="Рассчитывается автоматически: start_time + duration + buffer.",
        verbose_name='Время окончания'
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_bookings',
        verbose_name='Создано пользователем'
    )
    series = models.ForeignKey(
        BookingSeries,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='bookings',
        verbose_name='Серия'
    )
    sequence = models.PositiveIntegerField(default=1, verbose_name='Порядок в серии')
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='confirmed',
        verbose_name='Статус'
    )
    price_at_booking = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        editable=False,
        verbose_name='Цена на момент записи',
        help_text='Цена варианта услуги, зафиксированная при записи. Пусто у старых броней — '
                  'тогда в отчётах берётся текущая цена варианта.'
    )

    class Meta:
        verbose_name = 'Бронирование'
        verbose_name_plural = 'Бронирования'
        ordering = ['start_time']

    def __str__(self):
        guest_display = self.guest.display_name if self.guest else (self.guest_name or 'Без имени')
        return f"{guest_display} - {self.service_variant} ({self.start_time})"

    _SLOT_FIELDS = ('start_time', 'specialist_id', 'service_variant_id', 'status')

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._snapshot()
        return instance

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        self._snapshot()

    @property
    def effective_price(self):
        """Цена брони для отчётов: зафиксированная при записи, иначе (старые брони) текущая цена варианта."""
        if self.price_at_booking is not None:
            return self.price_at_booking
        return self.service_variant.price

    @staticmethod
    def effective_price_expr():
        """SQL-выражение той же логики для агрегатов: Sum(Booking.effective_price_expr())."""
        from django.db.models.functions import Coalesce
        return Coalesce('price_at_booking', 'service_variant__price')

    def _snapshot(self):
        """Запомнить значения, загруженные из БД, чтобы понимать, что именно меняется при save()."""
        if all(f in self.__dict__ for f in self._SLOT_FIELDS):
            self._original_slot = tuple(self.__dict__[f] for f in self._SLOT_FIELDS)
        if 'guest_name' in self.__dict__:
            self._original_guest_name = self.__dict__['guest_name']

    def _resolve_guest(self):
        """
        Привязать бронь к карточке гостя по имени (нормализованному).
        Перепривязываем, только если гостя нет или имя действительно изменили — иначе
        обычная правка статуса откатила бы ручные слияния гостей.
        """
        from booking.guest_utils import normalize_guest_name

        name = ' '.join((self.guest_name or '').split())
        if not name:
            if self.guest_id:
                self.guest_name = self.guest.display_name
            return
        name_changed = self._state.adding or getattr(self, '_original_guest_name', name) != self.guest_name
        normalized = normalize_guest_name(name)
        if self.guest_id is None or (name_changed and self.guest.normalized_name != normalized):
            self.guest, _ = Guest.objects.get_or_create(normalized_name=normalized,
                                                        defaults={'display_name': name})

    def needs_availability_check(self):
        """
        Проверять рабочее время специалиста нужно при создании брони, переносе, смене
        мастера/услуги и при возврате отменённой брони в работу. Смена статуса или
        комментария у существующей брони не проверяется.
        """
        if self.status == 'canceled':
            return False
        if self._state.adding:
            return True
        original = getattr(self, '_original_slot', None)
        if original is None:
            return False
        start, specialist_id, variant_id, status = original
        return (
            start != self.start_time
            or specialist_id != self.specialist_id
            or variant_id != self.service_variant_id
            or status == 'canceled'
        )

    def _slot_moved(self):
        original = getattr(self, '_original_slot', None)
        if self._state.adding or original is None or self.end_time is None:
            return True
        start, _specialist, variant_id, _status = original
        return start != self.start_time or variant_id != self.service_variant_id

    def _fix_price_snapshot(self):
        """
        Зафиксировать цену: при создании (если не задана явно, напр. при восстановлении из архива)
        и при смене варианта услуги. Остальные правки (статус, комментарий, перенос) цену не трогают.
        Возвращает True, если значение изменено.
        """
        original = getattr(self, '_original_slot', None)
        variant_changed = (not self._state.adding and original is not None
                           and original[2] != self.service_variant_id)
        if (self._state.adding and self.price_at_booking is None) or variant_changed:
            self.price_at_booking = self.service_variant.price
            return True
        return False

    def save(self, *args, skip_availability_check=False, **kwargs):
        """
        * не даёт записать к мастеру в нерабочее время (при создании/переносе);
        * end_time = начало + длительность + буфер — пересчитывается только при создании,
          смене времени или услуги (правка статуса не сдвигает историю при смене буфера);
        * привязывает бронь к карточке гостя.
        """
        if not skip_availability_check and self.needs_availability_check():
            from booking.availability import ensure_specialist_available

            ensure_specialist_available(self.specialist, self.start_time, self.service_variant.duration_minutes)
        if self._slot_moved():
            settings = SystemSettings.get_solo()
            total_duration = self.service_variant.duration_minutes + settings.buffer_time_minutes
            self.end_time = self.start_time + timedelta(minutes=total_duration)
        self._resolve_guest()
        price_set = self._fix_price_snapshot()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            extra = {'end_time', 'guest', 'guest_name'}
            if price_set:
                extra.add('price_at_booking')
            kwargs['update_fields'] = set(update_fields) | extra
        super().save(*args, **kwargs)
        self._snapshot()


class CabinetClosure(models.Model):
    """Запланированное закрытие кабинета на период."""

    cabinet = models.ForeignKey(
        Cabinet,
        on_delete=models.CASCADE,
        related_name='closures',
        verbose_name='Кабинет'
    )
    start_time = models.DateTimeField(verbose_name='Начало закрытия')
    end_time = models.DateTimeField(verbose_name='Окончание закрытия')
    reason = models.CharField(
        max_length=255,
        blank=True,
        verbose_name='Причина'
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cabinet_closures',
        verbose_name='Создано пользователем'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлено')

    class Meta:
        verbose_name = 'Закрытие кабинета'
        verbose_name_plural = 'Закрытия кабинетов'
        ordering = ['-start_time']
        constraints = [
            models.CheckConstraint(
                check=models.Q(end_time__gt=models.F('start_time')),
                name='cabinetclosure_end_after_start'
            )
        ]

    def __str__(self):
        start = timezone.localtime(self.start_time).strftime('%d.%m.%Y %H:%M')
        end = timezone.localtime(self.end_time).strftime('%d.%m.%Y %H:%M')
        return f"{self.cabinet.name}: {start} — {end}"


class CalendarNote(models.Model):
    """Техническая запись (информационная заметка) в календаре без привязки к кабинету и специалисту."""
    start_time = models.DateTimeField(verbose_name='Время начала')
    end_time = models.DateTimeField(verbose_name='Время окончания')
    comment = models.TextField(verbose_name='Комментарий')
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='calendar_notes',
        verbose_name='Создано пользователем'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлено')

    class Meta:
        verbose_name = 'Техническая запись'
        verbose_name_plural = 'Технические записи'
        ordering = ['start_time']
        constraints = [
            models.CheckConstraint(
                check=models.Q(end_time__gt=models.F('start_time')),
                name='calendarnote_end_after_start'
            )
        ]

    def __str__(self):
        start = timezone.localtime(self.start_time).strftime('%d.%m.%Y %H:%M')
        short = (self.comment[:40] + '…') if len(self.comment) > 40 else self.comment
        return f"{short}: {start}"


class DeletedBooking(models.Model):
    """Архив удаленных бронирований для возможности восстановления."""
    
    original_id = models.IntegerField(
        null=True,
        blank=True,
        verbose_name='ID оригинального бронирования',
        help_text='ID бронирования до удаления'
    )
    booking_data = models.JSONField(
        verbose_name='Данные бронирования',
        help_text='Полные данные удаленного бронирования в формате JSON'
    )
    series_id = models.IntegerField(
        null=True,
        blank=True,
        verbose_name='ID серии',
        help_text='ID серии, если бронирование входило в серию'
    )
    series_data = models.JSONField(
        null=True,
        blank=True,
        verbose_name='Данные серии',
        help_text='Данные серии, если бронирование входило в серию'
    )
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_bookings',
        verbose_name='Удалено пользователем'
    )
    deleted_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='Дата удаления'
    )
    deletion_reason = models.CharField(
        max_length=500,
        blank=True,
        verbose_name='Причина удаления',
        help_text='Опциональная причина удаления'
    )
    deletion_scope = models.CharField(
        max_length=20,
        choices=[
            ('single', 'Одиночное бронирование'),
            ('series', 'Серия бронирований'),
        ],
        default='single',
        verbose_name='Область удаления'
    )
    restored = models.BooleanField(
        default=False,
        verbose_name='Восстановлено',
        help_text='Было ли бронирование восстановлено'
    )
    restored_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Дата восстановления'
    )
    restored_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='restored_bookings',
        verbose_name='Восстановлено пользователем'
    )

    class Meta:
        verbose_name = 'Удаленное бронирование'
        verbose_name_plural = 'Удаленные бронирования'
        ordering = ['-deleted_at']
        indexes = [
            models.Index(fields=['original_id']),
            models.Index(fields=['deleted_at']),
            models.Index(fields=['restored']),
            models.Index(fields=['series_id']),
        ]

    def __str__(self):
        booking_data = self.booking_data or {}
        guest_name = booking_data.get('guest_name', 'Неизвестно')
        start_time = booking_data.get('start_time', '')
        if start_time:
            try:
                from datetime import datetime
                if isinstance(start_time, str):
                    dt = datetime.fromisoformat(start_time.replace('Z', '+00:00'))
                    start_time = timezone.localtime(dt).strftime('%d.%m.%Y %H:%M')
            except:
                pass
        return f"{guest_name} - {start_time} (удалено {timezone.localtime(self.deleted_at).strftime('%d.%m.%Y %H:%M')})"


class BookingLog(models.Model):
    """История действий с бронированием"""
    
    ACTION_CHOICES = [
        ('created', 'Создано'),
        ('updated', 'Обновлено'),
        ('deleted', 'Удалено'),
        ('status_changed', 'Изменен статус'),
        ('time_changed', 'Изменено время'),
        ('specialist_changed', 'Изменен специалист'),
        ('cabinet_changed', 'Изменен кабинет'),
        ('service_changed', 'Изменена услуга'),
        ('series_created', 'Создана серия'),
        ('series_updated', 'Обновлена серия'),
        ('duplicated', 'Скопировано'),
        ('restored', 'Восстановлено'),
    ]

    # История переживает удаление брони: связь обнуляется, а id брони остаётся в booking_ref_id.
    booking = models.ForeignKey(
        Booking,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='logs',
        verbose_name='Бронирование'
    )
    booking_ref_id = models.BigIntegerField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name='ID бронирования',
        help_text='Сохраняется и после удаления брони'
    )
    action = models.CharField(
        max_length=50,
        choices=ACTION_CHOICES,
        verbose_name='Действие'
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='booking_logs',
        verbose_name='Пользователь'
    )
    message = models.TextField(
        verbose_name='Сообщение',
        help_text='Описание действия'
    )
    old_values = models.JSONField(
        null=True,
        blank=True,
        verbose_name='Старые значения',
        help_text='Значения полей до изменения (JSON)'
    )
    new_values = models.JSONField(
        null=True,
        blank=True,
        verbose_name='Новые значения',
        help_text='Значения полей после изменения (JSON)'
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='Дата и время'
    )
    ip_address = models.GenericIPAddressField(
        null=True,
        blank=True,
        verbose_name='IP адрес'
    )
    
    class Meta:
        verbose_name = 'Лог бронирования'
        verbose_name_plural = 'Логи бронирований'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['booking', '-created_at']),
            models.Index(fields=['action']),
            models.Index(fields=['user']),
        ]
    
    def save(self, *args, **kwargs):
        if self.booking_ref_id is None and self.booking_id is not None:
            self.booking_ref_id = self.booking_id
        super().save(*args, **kwargs)

    def __str__(self):
        created = timezone.localtime(self.created_at).strftime('%d.%m.%Y %H:%M') if self.created_at else ''
        return f"{self.booking_ref_id} - {self.get_action_display()} ({created})"


class UserApiKey(models.Model):
    """Персональный API-ключ пользователя (действует от его имени с его правами)."""
    PREFIX_DISPLAY_LEN = 12

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='api_keys',
        verbose_name='Пользователь',
    )
    name = models.CharField(max_length=100, verbose_name='Название')
    prefix = models.CharField(max_length=16, db_index=True, verbose_name='Префикс ключа')
    key_hash = models.CharField(max_length=64, verbose_name='Хеш ключа')
    is_active = models.BooleanField(default=True, verbose_name='Активен')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    last_used_at = models.DateTimeField(null=True, blank=True, verbose_name='Последнее использование')
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name='Истекает')

    class Meta:
        verbose_name = 'API-ключ'
        verbose_name_plural = 'API-ключи'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'is_active']),
            models.Index(fields=['prefix']),
        ]

    def __str__(self):
        return f"{self.name} ({self.prefix}…) — {self.user.username}"

    @classmethod
    def generate_key_pair(cls):
        """Возвращает (полный_ключ, prefix, key_hash)."""
        import hashlib
        import secrets
        raw = f"satva_{secrets.token_urlsafe(32)}"
        prefix = raw[: cls.PREFIX_DISPLAY_LEN]
        key_hash = hashlib.sha256(raw.encode()).hexdigest()
        return raw, prefix, key_hash

    @classmethod
    def create_for_user(cls, user, name, expires_at=None):
        raw, prefix, key_hash = cls.generate_key_pair()
        obj = cls.objects.create(
            user=user,
            name=name.strip(),
            prefix=prefix,
            key_hash=key_hash,
            expires_at=expires_at,
        )
        obj._plain_key = raw  # только для ответа при создании
        return obj

    @classmethod
    def authenticate(cls, raw_key):
        """Проверяет ключ и возвращает UserApiKey или None."""
        import hashlib
        if not raw_key or not raw_key.startswith('satva_'):
            return None
        prefix = raw_key[: cls.PREFIX_DISPLAY_LEN]
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        try:
            api_key = cls.objects.select_related('user').get(
                prefix=prefix,
                key_hash=key_hash,
                is_active=True,
            )
        except cls.DoesNotExist:
            return None
        if api_key.expires_at and timezone.now() >= api_key.expires_at:
            return None
        if not api_key.user.is_active:
            return None
        return api_key

    def touch_last_used(self):
        UserApiKey.objects.filter(pk=self.pk).update(last_used_at=timezone.now())
