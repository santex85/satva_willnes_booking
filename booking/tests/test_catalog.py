"""Раздел «Услуги»: доступ только администраторам, каталог, кабинеты, защита данных, история."""
from decimal import Decimal

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.test import Client

from booking.booking_service import delete_booking
from booking.models import Booking, Cabinet, CabinetType, DeletedBooking, Service, ServiceVariant
from booking.tests import factories as f

pytestmark = pytest.mark.django_db


@pytest.fixture
def both_client(db):
    user = f.UserFactory(username='both', groups=['Admin', 'Specialist'])
    c = Client()
    c.force_login(user)
    return c


# --- доступ ------------------------------------------------------------------------------------

def _urls(service, variant, cabinet):
    vid = variant.pk
    return [
        ('get', '/services/', None),
        ('get', '/services/new/', None),
        ('post', '/services/new/', {'action': 'service', 'name': 'Хак'}),
        ('get', '/services/cabinets/', None),
        ('get', f'/services/{service.pk}/', None),
        ('post', f'/services/{service.pk}/', {'action': 'service', 'name': 'Хак'}),
        ('post', f'/services/{service.pk}/', {'action': 'variant_add', 'new-name_suffix': 'x',
                                              'new-duration_minutes': 10, 'new-price': 1}),
        ('post', f'/services/{service.pk}/', {'action': 'variant_save', 'variant_id': vid,
                                              f'v{vid}-name_suffix': 'x',
                                              f'v{vid}-duration_minutes': 10, f'v{vid}-price': 1}),
        ('post', f'/services/{service.pk}/', {'action': 'variant_delete', 'variant_id': vid}),
        ('post', f'/services/{service.pk}/', {'action': 'service_delete'}),
        ('post', '/services/cabinets/', {'action': 'cabinet_save', 'cab-name': 'Хак',
                                         'cab-cabinet_type': cabinet.cabinet_type_id}),
        ('post', '/services/cabinets/', {'action': 'cabinet_toggle', 'id': cabinet.pk, 'active': '0', 'confirm': '1'}),
        ('post', '/services/cabinets/', {'action': 'type_save', 'type-name': 'Хак'}),
        ('post', '/services/cabinets/', {'action': 'type_delete', 'id': cabinet.cabinet_type_id}),
    ]


def _state():
    return (list(Service.objects.values_list('pk', 'name')),
            list(ServiceVariant.objects.values_list('pk', 'name_suffix', 'duration_minutes', 'price')),
            list(Cabinet.objects.values_list('pk', 'name', 'is_active')),
            list(CabinetType.objects.values_list('pk', 'name')),
            LogEntry.objects.count())


def _call(client, method, url, data):
    return getattr(client, method)(url, data) if data else getattr(client, method)(url)


def test_anonymous_redirected_and_nothing_changes(anon_client, service, variant, cabinet):
    before = _state()
    for method, url, data in _urls(service, variant, cabinet):
        response = _call(anon_client, method, url, data)
        assert response.status_code == 302 and '/login' in response['Location'], (method, url)
    assert _state() == before


def test_specialist_refused_everywhere_and_nothing_changes(specialist_client, service, variant, cabinet):
    before = _state()
    for method, url, data in _urls(service, variant, cabinet):
        assert _call(specialist_client, method, url, data).status_code == 403, (method, url)
    assert _state() == before


@pytest.mark.parametrize('role', ['admin_client_', 'superuser_client', 'both_client'])
def test_admin_roles_can_open_pages(request, role, service, variant, cabinet):
    client = request.getfixturevalue(role)
    for url in ['/services/', '/services/new/', '/services/cabinets/', f'/services/{service.pk}/']:
        assert client.get(url).status_code == 200


def test_both_roles_can_write(both_client, cabinet_type):
    response = both_client.post('/services/new/', {'name': 'Новая', 'required_cabinet_types': [cabinet_type.pk]})
    assert response.status_code == 302 and Service.objects.filter(name='Новая').exists()


def test_menu_item_only_for_admins(admin_client_, specialist_client):
    assert 'href="/services/"' in admin_client_.get('/calendar/').content.decode()
    assert 'href="/services/"' not in specialist_client.get('/my-schedule/').content.decode()


# --- услуги и варианты -----------------------------------------------------------------------------

def test_create_service_and_variants(admin_client_, admin_user, cabinet_type):
    r = admin_client_.post('/services/new/', {'name': ' Стоун  терапия ', 'description': 'd',
                                              'required_cabinet_types': [cabinet_type.pk]})
    service = Service.objects.get(name='Стоун терапия')
    assert r.status_code == 302 and r['Location'] == f'/services/{service.pk}/'
    assert list(service.required_cabinet_types.all()) == [cabinet_type]
    url = f'/services/{service.pk}/'
    admin_client_.post(url, {'action': 'variant_add', 'new-name_suffix': '60 мин',
                             'new-duration_minutes': 60, 'new-price': '2500.50'})
    variant = service.variants.get()
    assert variant.price == Decimal('2500.50') and variant.duration_minutes == 60
    admin_client_.post(url, {'action': 'variant_save', 'variant_id': variant.pk, f'v{variant.pk}-name_suffix': '75 мин',
                             f'v{variant.pk}-duration_minutes': 75, f'v{variant.pk}-price': '2700'})
    variant.refresh_from_db()
    assert (variant.name_suffix, variant.duration_minutes, variant.price) == ('75 мин', 75, Decimal('2700'))
    flags = set(LogEntry.objects.filter(user=admin_user).values_list('action_flag', flat=True))
    assert ADDITION in flags and CHANGE in flags


def test_edit_service(admin_client_, service, cabinet_type):
    admin_client_.post(f'/services/{service.pk}/', {'action': 'service', 'name': 'Переименовано', 'description': '',
                                                    'required_cabinet_types': [cabinet_type.pk]})
    service.refresh_from_db()
    assert service.name == 'Переименовано' and list(service.required_cabinet_types.all()) == [cabinet_type]


def test_cabinet_type_is_required(admin_client_, service, cabinet_type):
    # Без типа кабинета запись не найдёт ни одного кабинета, поэтому форма требует хотя бы один тип.
    response = admin_client_.post('/services/new/', {'name': 'Без кабинета'})
    assert response.status_code == 200 and not Service.objects.filter(name='Без кабинета').exists()
    assert 'Отметьте хотя бы один тип кабинета' in response.content.decode()
    admin_client_.post(f'/services/{service.pk}/', {'action': 'service', 'name': 'Переименовано', 'description': ''})
    service.refresh_from_db()
    assert service.name == 'Тайский массаж' and list(service.required_cabinet_types.all()) == [cabinet_type]


def test_duplicate_service_name_refused_case_insensitive(admin_client_, service):
    r = admin_client_.post('/services/new/', {'name': 'тайский МАССАЖ'})
    assert r.status_code == 200 and 'уже есть' in r.content.decode()
    assert Service.objects.count() == 1


def test_duplicate_variant_and_validation(admin_client_, service, variant):
    url = f'/services/{service.pk}/'
    for data in [
        {'new-name_suffix': variant.name_suffix.upper(), 'new-duration_minutes': 30, 'new-price': 1},
        {'new-name_suffix': 'a', 'new-duration_minutes': 0, 'new-price': 1},
        {'new-name_suffix': 'a', 'new-duration_minutes': 601, 'new-price': 1},
        {'new-name_suffix': 'a', 'new-duration_minutes': 30, 'new-price': -1},
        {'new-name_suffix': '  ', 'new-duration_minutes': 30, 'new-price': 1},
    ]:
        r = admin_client_.post(url, dict(data, action='variant_add'))
        assert r.status_code == 200, data
    assert service.variants.count() == 1


def test_service_name_required(admin_client_):
    assert admin_client_.post('/services/new/', {'name': '  '}).status_code == 200
    assert Service.objects.count() == 0


def test_delete_unused_variant_ok_and_logged(admin_client_, admin_user, service, variant):
    admin_client_.post(f'/services/{service.pk}/', {'action': 'variant_delete', 'variant_id': variant.pk})
    assert not ServiceVariant.objects.filter(pk=variant.pk).exists()
    assert LogEntry.objects.filter(user=admin_user, action_flag=DELETION).exists()


def test_delete_used_variant_refused(admin_client_, service, variant, booking):
    r = admin_client_.post(f'/services/{service.pk}/', {'action': 'variant_delete', 'variant_id': variant.pk},
                           follow=True)
    assert ServiceVariant.objects.filter(pk=variant.pk).exists()
    assert Booking.objects.filter(pk=booking.pk).exists()
    assert 'на этот вариант есть записи' in r.content.decode().lower()


def test_delete_variant_with_archived_booking_refused(admin_client_, admin_user, service, variant, booking):
    delete_booking(booking, user=admin_user)
    assert DeletedBooking.objects.count() == 1 and not Booking.objects.exists()
    r = admin_client_.post(f'/services/{service.pk}/', {'action': 'variant_delete', 'variant_id': variant.pk},
                           follow=True)
    assert ServiceVariant.objects.filter(pk=variant.pk).exists()
    assert 'на этот вариант есть записи' in r.content.decode().lower()


def test_price_change_via_ui_keeps_booking_snapshot(admin_client_, service, variant, booking):
    admin_client_.post(f'/services/{service.pk}/', {
        'action': 'variant_save', 'variant_id': variant.pk, f'v{variant.pk}-name_suffix': variant.name_suffix,
        f'v{variant.pk}-duration_minutes': 90, f'v{variant.pk}-price': '9999'})
    variant.refresh_from_db()
    booking_after = Booking.objects.get(pk=booking.pk)
    assert variant.price == Decimal('9999')
    assert booking_after.price_at_booking == Decimal('2000.00')
    assert booking_after.end_time == booking.end_time  # длительность не двигает старую бронь


def test_delete_service_rules(admin_client_, service, variant, specialist):
    url = f'/services/{service.pk}/'
    admin_client_.post(url, {'action': 'service_delete'})
    assert Service.objects.filter(pk=service.pk).exists()  # есть варианты
    variant.delete()
    admin_client_.post(url, {'action': 'service_delete'})
    assert Service.objects.filter(pk=service.pk).exists()  # есть исполнители
    specialist.services_can_perform.clear()
    admin_client_.post(url, {'action': 'service_delete'})
    assert not Service.objects.filter(pk=service.pk).exists()


def test_list_has_no_n_plus_one(admin_client_, django_assert_max_num_queries):
    for _ in range(5):
        f.ServiceVariantFactory(service=f.ServiceFactory())
    with django_assert_max_num_queries(15):
        assert admin_client_.get('/services/').status_code == 200


# --- кабинеты ----------------------------------------------------------------------------------

def test_cabinet_add_edit_and_duplicate(admin_client_, admin_user, cabinet, cabinet_type):
    admin_client_.post('/services/cabinets/', {'action': 'cabinet_save', 'cab-name': 'Новый',
                                               'cab-cabinet_type': cabinet_type.pk})
    new = Cabinet.objects.get(name='Новый')
    admin_client_.post('/services/cabinets/', {'action': 'cabinet_save', 'id': new.pk, 'cab-name': 'Переим',
                                               'cab-cabinet_type': cabinet_type.pk})
    new.refresh_from_db()
    assert new.name == 'Переим'
    r = admin_client_.post('/services/cabinets/', {'action': 'cabinet_save', 'cab-name': 'кабинет 1',
                                                   'cab-cabinet_type': cabinet_type.pk})
    assert r.status_code == 200 and Cabinet.objects.count() == 2
    assert LogEntry.objects.filter(user=admin_user, action_flag=ADDITION).exists()


def test_deactivate_cabinet_with_future_bookings_needs_confirm(admin_client_, admin_user, booking, cabinet):
    before = list(Booking.objects.values())
    data = {'action': 'cabinet_toggle', 'id': cabinet.pk, 'active': '0'}
    r = admin_client_.post('/services/cabinets/', data)
    cabinet.refresh_from_db()
    assert r.status_code == 200 and cabinet.is_active
    assert 'будущих записей' in r.content.decode()
    admin_client_.post('/services/cabinets/', dict(data, confirm='1'))
    cabinet.refresh_from_db()
    assert not cabinet.is_active
    assert list(Booking.objects.values()) == before
    assert LogEntry.objects.filter(user=admin_user, change_message__contains='отключён').exists()
    admin_client_.post('/services/cabinets/', {'action': 'cabinet_toggle', 'id': cabinet.pk, 'active': '1'})
    cabinet.refresh_from_db()
    assert cabinet.is_active


def test_deactivate_cabinet_without_future_bookings_no_confirm(admin_client_, cabinet):
    admin_client_.post('/services/cabinets/', {'action': 'cabinet_toggle', 'id': cabinet.pk, 'active': '0'})
    cabinet.refresh_from_db()
    assert not cabinet.is_active


def test_canceled_future_booking_does_not_require_confirm(admin_client_, booking, cabinet):
    Booking.objects.filter(pk=booking.pk).update(status='canceled')
    admin_client_.post('/services/cabinets/', {'action': 'cabinet_toggle', 'id': cabinet.pk, 'active': '0'})
    cabinet.refresh_from_db()
    assert not cabinet.is_active


def test_cabinet_type_rules(admin_client_, admin_user, cabinet, service, cabinet_type):
    admin_client_.post('/services/cabinets/', {'action': 'type_save', 'type-name': 'Новый тип'})
    fresh = CabinetType.objects.get(name='Новый тип')
    r = admin_client_.post('/services/cabinets/', {'action': 'type_save', 'type-name': 'новый ТИП'})
    assert r.status_code == 200 and CabinetType.objects.filter(name__iexact='новый тип').count() == 1
    admin_client_.post('/services/cabinets/', {'action': 'type_save', 'id': fresh.pk, 'type-name': 'Тип 2'})
    fresh.refresh_from_db()
    assert fresh.name == 'Тип 2'
    admin_client_.post('/services/cabinets/', {'action': 'type_delete', 'id': cabinet_type.pk})
    assert CabinetType.objects.filter(pk=cabinet_type.pk).exists()  # используется
    admin_client_.post('/services/cabinets/', {'action': 'type_delete', 'id': fresh.pk})
    assert not CabinetType.objects.filter(pk=fresh.pk).exists()
    assert LogEntry.objects.filter(user=admin_user, action_flag=DELETION).exists()


# --- ревью: устаревшие id, ошибки инлайн-правок, подсказки ----------------------------------------

@pytest.mark.parametrize('bad_id', ['999999', 'abc'])
def test_stale_id_never_creates(admin_client_, cabinet, bad_id):
    cabinets, types = Cabinet.objects.count(), CabinetType.objects.count()
    r = admin_client_.post('/services/cabinets/', {'action': 'cabinet_save', 'id': bad_id, 'cab-name': 'Призрак',
                                                   'cab-cabinet_type': cabinet.cabinet_type_id}, follow=True)
    assert 'не найден' in r.content.decode()
    r = admin_client_.post('/services/cabinets/', {'action': 'type_save', 'id': bad_id, 'type-name': 'Призрак'},
                           follow=True)
    assert 'не найден' in r.content.decode()
    assert (Cabinet.objects.count(), CabinetType.objects.count()) == (cabinets, types)


def test_invalid_inline_cabinet_edit_shows_message_and_add_form_clean(admin_client_, cabinet, cabinet_type):
    other = f.CabinetFactory(name='Кабинет 2', cabinet_type=cabinet_type)
    r = admin_client_.post('/services/cabinets/', {'action': 'cabinet_save', 'id': other.pk, 'cab-name': 'кабинет 1',
                                                   'cab-cabinet_type': cabinet_type.pk}, follow=True)
    page = r.content.decode()
    assert 'Кабинет «Кабинет 2»' in page and 'уже есть' in page
    assert 'invalid-feedback' not in page  # форма «Добавить» не помечена ошибкой
    other.refresh_from_db()
    assert other.name == 'Кабинет 2'


def test_invalid_inline_type_edit_shows_message(admin_client_, cabinet_type):
    other = CabinetType.objects.create(name='Другой')
    r = admin_client_.post('/services/cabinets/', {'action': 'type_save', 'id': other.pk,
                                                   'type-name': cabinet_type.name.upper()}, follow=True)
    page = r.content.decode()
    assert 'Тип «Другой»' in page and 'invalid-feedback' not in page
    other.refresh_from_db()
    assert other.name == 'Другой'


def test_invalid_inline_variant_edit_error_on_that_variant_not_add_form(admin_client_, service, variant):
    other = f.ServiceVariantFactory(service=service, name_suffix='90 мин', duration_minutes=90)
    r = admin_client_.post(f'/services/{service.pk}/', {
        'action': 'variant_save', 'variant_id': other.pk, f'v{other.pk}-name_suffix': variant.name_suffix,
        f'v{other.pk}-duration_minutes': 90, f'v{other.pk}-price': '1'})
    assert r.status_code == 200
    row = next(x for x in r.context['variant_rows'] if x['variant'].pk == other.pk)
    assert row['form'].errors and not r.context['new_variant_form'].is_bound
    other.refresh_from_db()
    assert other.name_suffix == '90 мин'


def test_list_chip_hides_suffix_equal_to_duration(admin_client_, service):
    f.ServiceVariantFactory(service=service, name_suffix='120 мин', duration_minutes=120, price=Decimal('5000'))
    f.ServiceVariantFactory(service=service, name_suffix='Премиум', duration_minutes=45, price=Decimal('1'))
    page = admin_client_.get('/services/').content.decode()
    assert '120 мин · 120 мин' not in page
    assert 'Премиум · 45 мин' in page


def test_delete_button_disabled_for_used_variant(admin_client_, service, variant, booking):
    page = admin_client_.get(f'/services/{service.pk}/').content.decode()
    assert 'disabled title="На вариант есть записи' in page
