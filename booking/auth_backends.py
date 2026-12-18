"""
Вход без учёта регистра логина.

Телефоны (особенно iPhone) часто делают первую букву заглавной: «Demo_spec1» вместо «demo_spec1».
Если в базе ровно один пользователь с таким логином без учёта регистра — входим под ним.
Если таких несколько (исторические дубли по регистру), используется точное совпадение.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class CaseInsensitiveModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        if username is None:
            username = kwargs.get(user_model.USERNAME_FIELD)
        if username is None or password is None:
            return None
        username = username.strip()
        matches = list(user_model._default_manager.filter(**{f'{user_model.USERNAME_FIELD}__iexact': username})[:2])
        if len(matches) == 1:
            username = matches[0].get_username()
        return super().authenticate(request, username=username, password=password, **kwargs)


def axes_username(request, credentials):
    """Логин для учёта неудачных попыток — без учёта регистра и пробелов по краям."""
    username = (credentials or {}).get('username') or (request.POST.get('username') if request else '') or ''
    return username.strip().lower()
