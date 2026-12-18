"""Флаги ролей для шаблонов (меню, кнопки)."""
from .permissions import is_admin_user, is_specialist_user


def roles(request):
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {'is_admin_role': False, 'is_specialist_role': False}
    is_admin = is_admin_user(user)
    context = {
        'is_admin_role': is_admin,
        'is_specialist_role': is_specialist_user(user),
        'pending_staff_count': 0,
    }
    if is_admin:
        from .models import SpecialistProfile
        context['pending_staff_count'] = SpecialistProfile.objects.filter(
            status=SpecialistProfile.STATUS_PENDING).count()
    return context
