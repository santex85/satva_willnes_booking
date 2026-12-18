"""Фабрики тестовых данных (factory_boy)."""
from datetime import time, timedelta
from decimal import Decimal

import factory
from django.contrib.auth.models import Group, User
from django.utils import timezone

from booking.models import (
    Booking,
    Cabinet,
    CabinetType,
    CalendarNote,
    CabinetClosure,
    Guest,
    Service,
    ServiceVariant,
    SpecialistProfile,
    SpecialistSchedule,
)
from booking.guest_utils import normalize_guest_name


def group(name):
    return Group.objects.get_or_create(name=name)[0]


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = User
        django_get_or_create = ('username',)
        skip_postgeneration_save = True

    username = factory.Sequence(lambda n: f'user{n}')
    email = factory.LazyAttribute(lambda o: f'{o.username}@example.test')
    password = factory.django.Password('pass-12345')

    @factory.post_generation
    def groups(self, create, extracted, **kwargs):
        if create and extracted:
            for name in extracted:
                self.groups.add(group(name))


class CabinetTypeFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CabinetType
        django_get_or_create = ('name',)

    name = 'Массажный'


class CabinetFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Cabinet

    name = factory.Sequence(lambda n: f'Кабинет {n}')
    cabinet_type = factory.SubFactory(CabinetTypeFactory)
    is_active = True


class ServiceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Service
        skip_postgeneration_save = True

    name = factory.Sequence(lambda n: f'Услуга {n}')

    @factory.post_generation
    def cabinet_types(self, create, extracted, **kwargs):
        if not create:
            return
        for cabinet_type in extracted or [CabinetTypeFactory()]:
            self.required_cabinet_types.add(cabinet_type)


class ServiceVariantFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ServiceVariant

    service = factory.SubFactory(ServiceFactory)
    name_suffix = '60 мин'
    duration_minutes = 60
    price = Decimal('2000.00')


class SpecialistFactory(factory.django.DjangoModelFactory):
    """Полноценный специалист: пользователь в группе Specialist + профиль + график Пн–Вс 09–20."""

    class Meta:
        model = SpecialistProfile
        skip_postgeneration_save = True

    user = factory.SubFactory(UserFactory, groups=['Specialist'])
    full_name = factory.Sequence(lambda n: f'Мастер {n}')

    @factory.post_generation
    def services(self, create, extracted, **kwargs):
        if create and extracted:
            self.services_can_perform.add(*extracted)

    @factory.post_generation
    def schedule(self, create, extracted, **kwargs):
        if not create or extracted is False:
            return
        for day in range(7):
            SpecialistSchedule.objects.create(
                specialist=self, day_of_week=day, start_time=time(9, 0), end_time=time(20, 0),
            )


class GuestFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Guest
        django_get_or_create = ('normalized_name',)

    display_name = factory.Sequence(lambda n: f'Гость {n}')
    normalized_name = factory.LazyAttribute(lambda o: normalize_guest_name(o.display_name))


def tomorrow_at(hour, minute=0):
    day = timezone.localdate() + timedelta(days=1)
    return timezone.make_aware(timezone.datetime.combine(day, time(hour, minute)))


class BookingFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Booking

    guest = factory.SubFactory(GuestFactory)
    guest_name = factory.LazyAttribute(lambda o: o.guest.display_name)
    service_variant = factory.SubFactory(ServiceVariantFactory)
    specialist = factory.LazyAttribute(
        lambda o: SpecialistFactory(services=[o.service_variant.service])
    )
    cabinet = factory.LazyAttribute(
        lambda o: CabinetFactory(cabinet_type=o.service_variant.service.required_cabinet_types.first())
    )
    start_time = factory.LazyFunction(lambda: tomorrow_at(10))
    status = 'confirmed'


class CalendarNoteFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CalendarNote

    start_time = factory.LazyFunction(lambda: tomorrow_at(12))
    end_time = factory.LazyFunction(lambda: tomorrow_at(13))
    comment = 'Тестовая заметка'


class CabinetClosureFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CabinetClosure

    cabinet = factory.SubFactory(CabinetFactory)
    start_time = factory.LazyFunction(lambda: tomorrow_at(14))
    end_time = factory.LazyFunction(lambda: tomorrow_at(15))
    reason = 'Ремонт'
