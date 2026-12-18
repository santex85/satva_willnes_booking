"""Ключевые сценарии глазами пользователя."""
import re

import pytest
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
    modal.locator('.modal-footer button[type=submit]').click()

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
