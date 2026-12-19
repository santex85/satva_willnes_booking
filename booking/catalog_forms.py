"""Формы раздела «Услуги»."""
from django import forms

from .catalog_service import MAX_DURATION_MINUTES
from .models import Cabinet, CabinetType, Service, ServiceVariant
from .staff_forms import InvalidMarkMixin


def _clean_unique_name(form, field, queryset, label):
    value = ' '.join((form.cleaned_data.get(field) or '').split())
    if not value:
        raise forms.ValidationError('Укажите название.')
    qs = queryset.filter(**{f'{field}__iexact': value})
    if form.instance.pk:
        qs = qs.exclude(pk=form.instance.pk)
    if qs.exists():
        raise forms.ValidationError(f'{label} с таким названием уже есть.')
    return value


class ServiceForm(InvalidMarkMixin, forms.ModelForm):
    required_cabinet_types = forms.ModelMultipleChoiceField(
        label='Типы кабинетов', queryset=CabinetType.objects.order_by('name'), required=True,
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
        help_text='Услугу можно записать только в кабинеты отмеченных типов.',
        error_messages={'required': 'Отметьте хотя бы один тип кабинета — без него на услугу нельзя записать.'},
    )

    class Meta:
        model = Service
        fields = ['name', 'description', 'required_cabinet_types']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def clean_name(self):
        return _clean_unique_name(self, 'name', Service.objects.all(), 'Услуга')


class VariantForm(InvalidMarkMixin, forms.ModelForm):
    duration_minutes = forms.IntegerField(
        label='Длительность (мин)', min_value=1, max_value=MAX_DURATION_MINUTES,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': MAX_DURATION_MINUTES}),
    )
    price = forms.DecimalField(
        label='Цена', min_value=0, max_digits=10, decimal_places=2,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01'}),
    )

    class Meta:
        model = ServiceVariant
        fields = ['name_suffix', 'duration_minutes', 'price']
        widgets = {'name_suffix': forms.TextInput(attrs={'class': 'form-control'})}

    def __init__(self, *args, service=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.service = service or getattr(self.instance, 'service', None)

    def clean_name_suffix(self):
        value = ' '.join((self.cleaned_data.get('name_suffix') or '').split())
        if not value:
            raise forms.ValidationError('Укажите название варианта.')
        qs = ServiceVariant.objects.filter(service=self.service, name_suffix__iexact=value)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('Вариант с таким названием у этой услуги уже есть.')
        return value

    def save(self, commit=True):
        self.instance.service = self.service
        return super().save(commit=commit)


class CabinetForm(InvalidMarkMixin, forms.ModelForm):
    class Meta:
        model = Cabinet
        fields = ['name', 'cabinet_type']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'cabinet_type': forms.Select(attrs={'class': 'form-select'}),
        }

    def clean_name(self):
        return _clean_unique_name(self, 'name', Cabinet.objects.all(), 'Кабинет')


class CabinetTypeForm(InvalidMarkMixin, forms.ModelForm):
    class Meta:
        model = CabinetType
        fields = ['name']
        widgets = {'name': forms.TextInput(attrs={'class': 'form-control'})}

    def clean_name(self):
        return _clean_unique_name(self, 'name', CabinetType.objects.all(), 'Тип кабинета')
