"""Раздел «Сотрудники» в браузере: создание одним экраном, вход нового сотрудника, матрица услуг."""
import re

import pytest
from playwright.sync_api import expect

from booking.models import SpecialistProfile

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_admin_creates_specialist_who_can_log_in(page, live_server, login_as, admin_user, service, browser):
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    login_as(admin_user)
    page.goto(f'{live_server.url}/staff/new/')
    page.fill('input[name=full_name]', 'Вера Тестова')
    page.fill('input[name=username]', 'vera test')
    page.check(f'input[name=services][value="{service.pk}"]')
    page.get_by_role('button', name='Создать сотрудника').click()
    expect(page.locator('.invalid-feedback')).to_contain_text('пробел')
    expect(page.locator('input[name=username]')).to_have_class(re.compile('is-invalid'))
    page.fill('input[name=username]', 'vera.test')
    page.get_by_role('button', name='Создать сотрудника').click()
    expect(page.get_by_text('Сотрудник «Вера Тестова» создан')).to_be_visible()
    password = page.locator('dd code.fs-5').inner_text().strip()
    profile = SpecialistProfile.objects.get(user__username='vera.test')
    assert list(profile.services_can_perform.all()) == [service]

    # Новый сотрудник входит с временным паролем в отдельном браузере.
    other = browser.new_context().new_page()
    other.goto(f'{live_server.url}/accounts/login/')
    other.fill('input[name=username]', 'vera.test')
    other.fill('input[name=password]', password)
    other.locator('form button[type=submit]').click()
    expect(other).to_have_url(re.compile(r'/my-schedule/$'))
    assert not errors, errors


def test_services_matrix_saves_instantly(page, live_server, login_as, admin_user, specialist, service):
    from booking.tests.factories import ServiceFactory

    extra = ServiceFactory(name='Скраб')
    login_as(admin_user)
    page.goto(f'{live_server.url}/staff/services/')
    box = page.locator(f'input[data-profile="{specialist.pk}"][data-service="{extra.pk}"]')
    box.check()
    expect(box).to_be_enabled()
    page.wait_for_function('() => !document.querySelector(".matrix td.saving")')
    assert specialist.services_can_perform.filter(pk=extra.pk).exists()
    page.reload()
    expect(page.locator(f'input[data-profile="{specialist.pk}"][data-service="{extra.pk}"]')).to_be_checked()
