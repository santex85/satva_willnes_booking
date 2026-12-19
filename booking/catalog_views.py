"""Раздел «Услуги»: каталог услуг и вариантов, кабинеты и их типы. Только для администраторов."""
from django.contrib import messages
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from . import catalog_service as svc
from .catalog_forms import CabinetForm, CabinetTypeForm, ServiceForm, VariantForm
from .decorators import admin_required
from .models import Cabinet, CabinetType, Service, ServiceVariant, SpecialistProfile


@admin_required
def service_list_view(request):
    active = Q(specialistprofile__status=SpecialistProfile.STATUS_ACTIVE, specialistprofile__user__is_active=True)
    services = (Service.objects
                .prefetch_related(Prefetch('variants', queryset=ServiceVariant.objects.order_by('duration_minutes', 'pk')),
                                  'required_cabinet_types')
                .annotate(performers_count=Count('specialistprofile', filter=active, distinct=True))
                .order_by('name'))
    return render(request, 'booking/catalog/list.html', {'services': services})


def _service_context(service, **extra):
    variants = list(service.variants.order_by('duration_minutes', 'pk')) if service.pk else []
    usage = {v.pk: svc.variant_usage(v) for v in variants}
    context = {
        'service': service,
        'is_new': service.pk is None,
        'variant_rows': [{'variant': v, 'form': VariantForm(instance=v, prefix=f'v{v.pk}', service=service),
                          'bookings': usage[v.pk][0], 'archived': usage[v.pk][1]} for v in variants],
        'new_variant_form': VariantForm(prefix='new', service=service) if service.pk else None,
        'performers': (SpecialistProfile.objects.filter(services_can_perform=service).active()
                       .select_related('user').order_by('full_name')) if service.pk else [],
        'service_form': ServiceForm(instance=service),
    }
    context.update(extra)
    return context


@admin_required
def service_create_view(request):
    form = ServiceForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        service = svc.save_service(form, request.user)
        messages.success(request, 'Услуга создана. Добавьте варианты: длительность и цену.')
        return redirect('catalog_service_detail', pk=service.pk)
    return render(request, 'booking/catalog/detail.html', _service_context(Service(), service_form=form))


@admin_required
@require_http_methods(['GET', 'POST'])
def service_detail_view(request, pk):
    service = get_object_or_404(Service, pk=pk)
    url = reverse('catalog_service_detail', args=[service.pk])
    if request.method != 'POST':
        return render(request, 'booking/catalog/detail.html', _service_context(service))

    action = request.POST.get('action', '')
    if action == 'service':
        form = ServiceForm(request.POST, instance=service)
        if not form.is_valid():
            return render(request, 'booking/catalog/detail.html', _service_context(service, service_form=form))
        svc.save_service(form, request.user)
        messages.success(request, 'Услуга сохранена.')
        return redirect(url)
    if action == 'variant_add':
        form = VariantForm(request.POST, prefix='new', service=service)
        if not form.is_valid():
            return render(request, 'booking/catalog/detail.html', _service_context(service, new_variant_form=form))
        svc.save_variant(form, request.user)
        messages.success(request, 'Вариант добавлен.')
        return redirect(url)
    if action in ('variant_save', 'variant_delete'):
        try:
            variant = service.variants.get(pk=int(request.POST.get('variant_id', '')))
        except (ValueError, ServiceVariant.DoesNotExist):
            messages.error(request, 'Вариант не найден.')
            return redirect(url)
        if action == 'variant_delete':
            try:
                label = svc.delete_variant(variant, request.user)
            except svc.CatalogError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, f'Вариант «{label}» удалён.')
            return redirect(url)
        form = VariantForm(request.POST, instance=variant, prefix=f'v{variant.pk}', service=service)
        if not form.is_valid():
            context = _service_context(service)
            for row in context['variant_rows']:
                if row['variant'].pk == variant.pk:
                    row['form'] = form
            return render(request, 'booking/catalog/detail.html', context)
        svc.save_variant(form, request.user)
        messages.success(request, 'Вариант сохранён. Цена и длительность влияют только на новые записи.')
        return redirect(url)
    if action == 'service_delete':
        try:
            name = svc.delete_service(service, request.user)
        except svc.CatalogError as error:
            messages.error(request, str(error))
            return redirect(url)
        messages.success(request, f'Услуга «{name}» удалена.')
        return redirect('catalog_list')
    messages.error(request, 'Неизвестное действие.')
    return redirect(url)


def _errors(form):
    return ' '.join(str(e) for errs in form.errors.values() for e in errs)


def _cabinets_context(**extra):
    context = {
        'cabinets': Cabinet.objects.select_related('cabinet_type').order_by('cabinet_type__name', 'name'),
        'types': CabinetType.objects.annotate(cabinets_count=Count('cabinets', distinct=True),
                                              services_count=Count('service', distinct=True)).order_by('name'),
        'cabinet_form': CabinetForm(prefix='cab'),
        'type_form': CabinetTypeForm(prefix='type'),
        'confirm_cabinet': None,
    }
    context.update(extra)
    return context


@admin_required
@require_http_methods(['GET', 'POST'])
def cabinets_view(request):
    if request.method != 'POST':
        return render(request, 'booking/catalog/cabinets.html', _cabinets_context())

    url = reverse('catalog_cabinets')
    action = request.POST.get('action', '')

    def _object(model):
        try:
            return model.objects.get(pk=int(request.POST.get('id', '')))
        except (ValueError, model.DoesNotExist):
            return None

    if action == 'cabinet_save':
        editing = bool(request.POST.get('id'))
        instance = _object(Cabinet) if editing else None
        if editing and instance is None:
            messages.error(request, 'Кабинет не найден.')
            return redirect(url)
        form = CabinetForm(request.POST, instance=instance, prefix='cab')
        if not form.is_valid():
            if editing:
                messages.error(request, f'Кабинет «{instance.name}»: {_errors(form)}')
                return redirect(url)
            return render(request, 'booking/catalog/cabinets.html', _cabinets_context(cabinet_form=form))
        svc.save_cabinet(form, request.user)
        messages.success(request, 'Кабинет сохранён.')
        return redirect(url)
    if action == 'cabinet_toggle':
        cabinet = _object(Cabinet)
        if cabinet is None:
            messages.error(request, 'Кабинет не найден.')
            return redirect(url)
        active = request.POST.get('active') == '1'
        try:
            svc.set_cabinet_active(cabinet, active, request.user, confirmed=request.POST.get('confirm') == '1')
        except svc.NeedsConfirmation as need:
            return render(request, 'booking/catalog/cabinets.html',
                          _cabinets_context(confirm_cabinet=cabinet, confirm_count=need.count))
        messages.success(request, f'Кабинет «{cabinet.name}» {"включён" if active else "отключён"}. '
                                  'Существующие записи не изменены.')
        return redirect(url)
    if action == 'type_save':
        editing = bool(request.POST.get('id'))
        instance = _object(CabinetType) if editing else None
        if editing and instance is None:
            messages.error(request, 'Тип не найден.')
            return redirect(url)
        form = CabinetTypeForm(request.POST, instance=instance, prefix='type')
        if not form.is_valid():
            if editing:
                messages.error(request, f'Тип «{instance.name}»: {_errors(form)}')
                return redirect(url)
            return render(request, 'booking/catalog/cabinets.html', _cabinets_context(type_form=form))
        svc.save_cabinet_type(form, request.user)
        messages.success(request, 'Тип кабинета сохранён.')
        return redirect(url)
    if action == 'type_delete':
        cabinet_type = _object(CabinetType)
        if cabinet_type is None:
            messages.error(request, 'Тип не найден.')
            return redirect(url)
        try:
            name = svc.delete_cabinet_type(cabinet_type, request.user)
        except svc.CatalogError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f'Тип «{name}» удалён.')
        return redirect(url)
    messages.error(request, 'Неизвестное действие.')
    return redirect(url)
