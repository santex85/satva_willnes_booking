"""
Права доступа для REST API.
Соответствуют логике booking/decorators.py (группы Admin/SuperAdmin/Specialist и is_staff).
"""
from rest_framework import permissions

from .models import SpecialistProfile


def user_in_groups(user, *group_names):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=group_names).exists()


def is_admin_user(user):
    return user_in_groups(user, 'Admin', 'SuperAdmin')


def is_staff_user(user):
    """
    Исторически «сотрудник» (is_staff) имел часть прав администратора. Теперь ролей две:
    Админ (группы Admin/SuperAdmin или суперпользователь) и Специалист (есть профиль).
    Функция оставлена для совместимости и означает «администратор».
    """
    return is_admin_user(user)


def is_specialist_user(user):
    """Специалист — у пользователя есть активный профиль (заявка до одобрения и отключённый — нет)."""
    if not user or not user.is_authenticated:
        return False
    return SpecialistProfile.objects.filter(user=user, status=SpecialistProfile.STATUS_ACTIVE).exists()


def pending_profile(user):
    """Профиль-заявка пользователя, ожидающая подтверждения администратором, или None."""
    if not user or not user.is_authenticated:
        return None
    return SpecialistProfile.objects.filter(user=user, status=SpecialistProfile.STATUS_PENDING).first()


def has_role(user):
    return is_admin_user(user) or is_specialist_user(user)


class IsAdminRole(permissions.BasePermission):
    """Полный доступ: группы Admin/SuperAdmin или superuser."""

    def has_permission(self, request, view):
        return is_admin_user(request.user)


class IsStaffRole(permissions.BasePermission):
    """Сотрудник: is_staff / Admin / SuperAdmin."""

    def has_permission(self, request, view):
        return is_staff_user(request.user)


class IsSpecialistRole(permissions.BasePermission):
    """Специалист с профилем SpecialistProfile."""

    def has_permission(self, request, view):
        return is_specialist_user(request.user)


class IsAdminOrReadOnly(permissions.BasePermission):
    """
    Чтение — администратору и специалисту (справочники: кабинеты, услуги);
    запись — только администратору. Пользователь без роли не получает ничего.
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if is_admin_user(request.user):
            return True
        return request.method in permissions.SAFE_METHODS and is_specialist_user(request.user)


# Совместимость: раньше запись разрешалась is_staff. Теперь — только администратору.
IsAdminOrStaffWrite = IsAdminOrReadOnly


class IsAdminOrOwnSpecialistRead(permissions.BasePermission):
    """
    Admin — полный доступ.
    Specialist — только чтение своих данных (фильтруется в queryset).
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if is_admin_user(request.user):
            return True
        return request.method in permissions.SAFE_METHODS and is_specialist_user(request.user)
