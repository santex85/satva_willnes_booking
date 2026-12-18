"""Формы раздела «Сотрудники»."""
from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password

from .forms import normalize_full_name, validate_new_username
from .models import ScheduleTemplate, Service
from .staff_service import ROLE_CHOICES, ROLE_SPECIALIST, role_includes_specialist


class InvalidMarkMixin:
    """Поля с ошибкой получают класс is-invalid (красная рамка Bootstrap)."""

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                widget = self.fields[name].widget
                widget.attrs['class'] = (widget.attrs.get('class', '') + ' is-invalid').strip()


class ServicesField(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'})

    def label_from_instance(self, obj):
        return obj.name


class StaffCreateForm(InvalidMarkMixin, forms.Form):
    full_name = forms.CharField(label='Имя и фамилия', max_length=200,
                                widget=forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}))
    username = forms.CharField(
        label='Логин', max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocapitalize': 'none',
                                      'autocorrect': 'off', 'spellcheck': 'false'}),
        help_text='Буквы, цифры и @ . + - _ без пробелов. Например: anna.ivanova',
    )
    email = forms.EmailField(label='Email', required=False,
                             widget=forms.EmailInput(attrs={'class': 'form-control'}),
                             help_text='Для уведомлений о записях и восстановления пароля.')
    role = forms.ChoiceField(label='Роль', choices=ROLE_CHOICES, initial=ROLE_SPECIALIST,
                             widget=forms.RadioSelect(attrs={'class': 'form-check-input'}))
    services = ServicesField(label='Услуги', queryset=Service.objects.order_by('name'), required=False)
    template = forms.ModelChoiceField(
        label='График по шаблону', queryset=ScheduleTemplate.objects.order_by('name'), required=False,
        empty_label='— без графика (задать позже) —', widget=forms.Select(attrs={'class': 'form-select'}),
        help_text='Без графика специалиста нельзя записать: время будет недоступно.',
    )
    password1 = forms.CharField(
        label='Пароль', required=False, strip=False,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
        help_text='Оставьте пустым — система создаст временный пароль и покажет его один раз.',
    )
    password2 = forms.CharField(
        label='Пароль ещё раз', required=False, strip=False,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
    )

    def clean_username(self):
        return validate_new_username(self.cleaned_data.get('username'))

    def clean_full_name(self):
        return normalize_full_name(self.cleaned_data.get('full_name'))

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get('password1'), cleaned.get('password2')
        if p1 or p2:
            if p1 != p2:
                self.add_error('password2', 'Пароли не совпадают.')
            else:
                try:
                    validate_password(p1, user=User(username=cleaned.get('username') or '',
                                                    email=cleaned.get('email') or ''))
                except forms.ValidationError as error:
                    self.add_error('password1', error)
        role = cleaned.get('role')
        if role and not role_includes_specialist(role):
            cleaned['services'] = []
            cleaned['template'] = None
        return cleaned


class StaffProfileForm(InvalidMarkMixin, forms.Form):
    full_name = forms.CharField(label='Имя и фамилия', max_length=200,
                                widget=forms.TextInput(attrs={'class': 'form-control'}))
    email = forms.EmailField(label='Email', required=False,
                             widget=forms.EmailInput(attrs={'class': 'form-control'}))

    def clean_full_name(self):
        return normalize_full_name(self.cleaned_data.get('full_name'))


class StaffRoleForm(InvalidMarkMixin, forms.Form):
    role = forms.ChoiceField(label='Роль', choices=ROLE_CHOICES, widget=forms.RadioSelect(attrs={'class': 'form-check-input'}))


class StaffServicesForm(InvalidMarkMixin, forms.Form):
    services = ServicesField(label='Услуги', queryset=Service.objects.order_by('name'), required=False)


class StaffPasswordForm(InvalidMarkMixin, forms.Form):
    password1 = forms.CharField(label='Новый пароль', strip=False,
                                widget=forms.PasswordInput(attrs={'class': 'form-control',
                                                                  'autocomplete': 'new-password'}))
    password2 = forms.CharField(label='Ещё раз', strip=False,
                                widget=forms.PasswordInput(attrs={'class': 'form-control',
                                                                  'autocomplete': 'new-password'}))

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get('password1'), cleaned.get('password2')
        if p1 and p2:
            if p1 != p2:
                self.add_error('password2', 'Пароли не совпадают.')
            else:
                try:
                    validate_password(p1, user=self.user)
                except forms.ValidationError as error:
                    self.add_error('password1', error)
        return cleaned
