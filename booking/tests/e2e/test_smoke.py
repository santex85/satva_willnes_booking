"""Ключевые сценарии глазами пользователя."""
import datetime as dt
import re

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone
from playwright.sync_api import expect

from booking.models import Booking

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_login_form_and_redirect_to_my_schedule(page, live_server, specialist):
    page.goto(f'{live_server.url}/accounts/login/')
    page.fill('input[name=username]', 'spec')
    page.fill('input[name=password]', 'pass-12345')
    page.locator('form button[type=submit]').click()
    expect(page).to_have_url(re.compile(r'/my-schedule/$'))


def test_admin_sees_booking_in_calendar(page, live_server, login_as, admin_user, booking):
    login_as(admin_user)
    page.goto(f'{live_server.url}/calendar/')
    page.evaluate('localStorage.clear()')
    page.reload()
    page.locator('#calendar-next-btn').click()  # бронь на завтра
    expect(page.locator('.fc-event').filter(has_text='Иванов Пётр').first).to_be_visible()


def test_admin_creates_booking_from_calendar_slot(page, live_server, login_as, admin_user,
                                                  variant, specialist, cabinet):
    login_as(admin_user)
    page.goto(f'{live_server.url}/calendar/')
    page.evaluate("localStorage.clear(); localStorage.setItem('calendarView', 'timeGridDay')")
    page.reload()
    page.locator('#calendar-next-btn').click()
    page.locator('td.fc-timegrid-slot-lane[data-time="11:00:00"]').click()

    modal = page.locator('#quickBookingModal')
    expect(modal).to_be_visible()
    modal.locator('#service_variant').select_option(str(variant.pk))
    expect(modal.locator(f'#specialist option[value="{specialist.pk}"]')).to_have_count(1)
    modal.locator('#specialist').select_option(str(specialist.pk))
    modal.locator('#guest_name').fill('Гость Из Браузера')
    modal.locator('#quickBookingForm .modal-footer button[type=submit]').click()

    expect(page.locator('#resultModal')).to_be_visible()
    booking = Booking.objects.get(guest_name='Гость Из Браузера')
    assert booking.specialist == specialist


def test_specialist_mobile_schedule_shows_only_own(page, live_server, login_as, specialist,
                                                   booking, other_booking):
    page.set_viewport_size({'width': 390, 'height': 844})
    login_as(specialist.user)
    page.goto(f'{live_server.url}/my-schedule/')
    expect(page.get_by_text('Иванов Пётр')).to_be_visible()
    expect(page.get_by_text('Чужой Гость')).to_have_count(0)
    # Нет горизонтальной прокрутки на телефоне.
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_specialist_sets_day_off_and_reception_cannot_book(page, live_server, login_as, browser,
                                                           specialist, admin_user, variant, cabinet):
    day_off = timezone.localdate() + dt.timedelta(days=2)

    # 1. Специалист с телефона отмечает выходной.
    page.set_viewport_size({'width': 390, 'height': 844})
    login_as(specialist.user)
    page.goto(f'{live_server.url}/my-schedule/hours/')
    form = page.locator('#exception-form')
    form.locator('select[name=exception_type]').select_option('day_off')
    expect(form.locator('input[name=start_time]')).to_be_hidden()
    form.locator('input[name=start_date]').fill(day_off.isoformat())
    form.locator('input[name=comment]').fill('отпуск')
    form.locator('button[type=submit]').click()
    expect(page.locator('#exception-list')).to_contain_text(day_off.strftime('%d.%m.%Y'))
    expect(page.locator('#exception-list')).to_contain_text('отпуск')
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')

    # 2. Ресепшн пытается записать гостя на этот день — запрет с причиной, форма не закрывается.
    admin_context = browser.new_context()
    admin_page = admin_context.new_page()
    client = Client()
    client.force_login(admin_user)
    admin_context.add_cookies([{'name': settings.SESSION_COOKIE_NAME,
                                'value': client.cookies[settings.SESSION_COOKIE_NAME].value,
                                'url': live_server.url}])
    admin_page.goto(f'{live_server.url}/calendar/')
    admin_page.evaluate("localStorage.clear(); localStorage.setItem('calendarView', 'timeGridDay')")
    admin_page.reload()
    admin_page.locator('#calendar-next-btn').click()
    admin_page.locator('#calendar-next-btn').click()
    admin_page.locator('td.fc-timegrid-slot-lane[data-time="11:00:00"]').click()
    modal = admin_page.locator('#quickBookingModal')
    expect(modal).to_be_visible()
    modal.locator('#service_variant').select_option(str(variant.pk))
    expect(modal.locator(f'#specialist option[value="{specialist.pk}"]')).to_have_count(1)
    modal.locator('#specialist').select_option(str(specialist.pk))
    modal.locator('#guest_name').fill('Гость В Выходной')
    modal.locator('#quickBookingForm .modal-footer button[type=submit]').click()

    error = modal.locator('#quickBookingError')
    expect(error).to_be_visible()
    expect(error).to_contain_text('не работает')
    expect(error).to_contain_text('отпуск')
    expect(modal.locator('#guest_name')).to_have_value('Гость В Выходной')  # данные не потеряны
    assert not Booking.objects.filter(guest_name='Гость В Выходной').exists()
    admin_context.close()


def test_reception_can_close_cabinet(page, live_server, login_as, admin_user, cabinet):
    """QA-REC-7: модалка закрытия кабинета открывается и сохраняет закрытие (роль Админ без is_staff)."""
    from booking.models import CabinetClosure

    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    login_as(admin_user)
    page.goto(f'{live_server.url}/calendar/')
    page.get_by_role('button', name=re.compile('Закрыть кабинет')).click()
    modal = page.locator('#cabinetClosureModal')
    expect(modal).to_be_visible()
    modal.locator('select[name=cabinet]').select_option(str(cabinet.pk))
    modal.locator('input[name=reason]').fill('Ремонт')
    modal.locator('button[type=submit]').click()
    expect(modal).to_be_hidden()
    assert CabinetClosure.objects.filter(cabinet=cabinet, reason='Ремонт').exists()
    assert not errors, errors


def test_quick_booking_conflict_needs_confirmation(page, live_server, login_as, admin_user, booking, variant,
                                                   cabinet):
    """Двойная запись: сначала список конфликтов, бронь создаётся только кнопкой «Всё равно создать»."""
    login_as(admin_user)
    page.goto(f'{live_server.url}/calendar/')
    page.evaluate("localStorage.clear(); localStorage.setItem('calendarView', 'timeGridDay')")
    page.reload()
    page.locator('#calendar-next-btn').click()
    lane = page.locator('td.fc-timegrid-slot-lane[data-time="10:00:00"]')
    box = lane.bounding_box()
    # Слот занят карточкой брони — кликаем у правого края, где FullCalendar оставляет свободную полосу.
    page.mouse.click(box['x'] + box['width'] - 3, box['y'] + box['height'] / 2)
    modal = page.locator('#quickBookingModal')
    modal.locator('#service_variant').select_option(str(variant.pk))
    expect(modal.locator(f'#specialist option[value="{booking.specialist_id}"]')).to_have_count(1)
    modal.locator('#specialist').select_option(str(booking.specialist_id))
    modal.locator('#guest_name').fill('Второй Гость')
    modal.locator('#quickBookingForm .modal-footer button[type=submit]').click()

    error = modal.locator('#quickBookingError')
    expect(error).to_contain_text('уже записан')
    assert Booking.objects.count() == 1
    error.get_by_role('button', name='Всё равно создать').click()
    expect(page.locator('#resultModal')).to_be_visible()
    assert Booking.objects.filter(guest_name='Второй Гость').exists()
