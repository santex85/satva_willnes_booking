"""Флаги ролей для шаблонов (меню, кнопки)."""
from .permissions import is_admin_user, is_specialist_user


def roles(request):
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {'is_admin_role': False, 'is_specialist_role': False}
    return {
        'is_admin_role': is_admin_user(user),
        'is_specialist_role': is_specialist_user(user),
    }
