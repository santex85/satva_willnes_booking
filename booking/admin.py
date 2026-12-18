from django.contrib import admin
from django.urls import path
from django.shortcuts import render, redirect
from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from django.utils.html import format_html
from django.db.models import Count
from solo.admin import SingletonModelAdmin
from booking.guest_utils import find_duplicate_groups, merge_guests, calculate_similarity
from .models import (
    SystemSettings,
    CabinetType,
    Cabinet,
    Service,
    ServiceVariant,
    SpecialistProfile,
    SpecialistSchedule,
    Booking,
    ScheduleTemplate,
    ScheduleTemplateDay,
    CabinetClosure,
    CalendarNote,
    DeletedBooking,
    BookingLog,
    Guest,
    UserApiKey,
    SpecialistScheduleException,
    ScheduleChangeLog,
)
from django import forms as django_forms
from booking.availability import unavailability_reason


class ServiceVariantInline(admin.TabularInline):
    model = ServiceVariant
    extra = 1


class _ReadOnlyInlineMixin:
    """График меняется только на странице «Рабочее время» (проверка броней + журнал)."""
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class SpecialistScheduleInline(_ReadOnlyInlineMixin, admin.TabularInline):
    """Недельный график — только просмотр (редактирование: кнопка «Изменить график»)."""
    model = SpecialistSchedule
    fields = ('day_of_week', 'start_time', 'end_time', 'break_start', 'break_end')
    readonly_fields = fields
    verbose_name = 'День расписания'
    verbose_name_plural = 'Расписание работы (только просмотр — изменяйте через «Изменить график»)'


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ('name',)
    inlines = [ServiceVariantInline]
    filter_horizontal = ('required_cabinet_types',)


class SpecialistScheduleExceptionInline(_ReadOnlyInlineMixin, admin.TabularInline):
    model = SpecialistScheduleException
    fields = ('kind', 'start_date', 'end_date', 'start_time', 'end_time', 'comment', 'created_by')
    readonly_fields = fields
    verbose_name = 'Исключение'
    verbose_name_plural = 'Выходные, отпуска и особые часы (только просмотр)'


@admin.register(SpecialistProfile)
class SpecialistProfileAdmin(admin.ModelAdmin):
    """Резерв для владельца. Обычная работа с сотрудниками — раздел «Сотрудники» (/staff/)."""
    list_display = ('full_name', 'user', 'status', 'schedule_link')
    list_filter = ('status',)
    search_fields = ('full_name', 'user__username', 'user__email')
    autocomplete_fields = ('user',)
    filter_horizontal = ('services_can_perform',)
    # Статус меняется в разделе «Сотрудники» (одобрение, роль): там проверяются будущие записи.
    readonly_fields = ('status', 'schedule_link')
    inlines = [SpecialistScheduleInline, SpecialistScheduleExceptionInline]

    @admin.display(description='График работы')
    def schedule_link(self, obj):
        if not obj or not obj.pk:
            return 'Сначала сохраните профиль'
        from django.urls import reverse
        return format_html('<a class="button" href="{}">Изменить график</a>',
                           reverse('specialist_working_hours', args=[obj.pk]))


class BookingAdminForm(django_forms.ModelForm):
    class Meta:
        model = Booking
        fields = '__all__'

    def _post_clean(self):
        super()._post_clean()
        # Проверка рабочего времени — после переноса значений формы в instance.
        if not self.errors:
            try:
                self.clean_availability()
            except django_forms.ValidationError as error:
                self.add_error(None, error)

    def clean_availability(self):
        booking = self.instance
        if booking.specialist_id and booking.service_variant_id and booking.start_time \
                and booking.needs_availability_check():
            reason = unavailability_reason(
                booking.specialist, booking.start_time, booking.service_variant.duration_minutes,
            )
            if reason:
                raise django_forms.ValidationError(reason)


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    form = BookingAdminForm
    list_display = ('start_time', 'guest_name', 'service_variant', 'specialist', 'cabinet', 'status')
    list_filter = ('status', 'specialist', 'start_time')
    list_select_related = ('service_variant__service', 'specialist', 'cabinet')
    readonly_fields = ('end_time',)

    def delete_model(self, request, obj):
        from booking.booking_service import delete_booking
        delete_booking(obj, user=request.user, reason='Удалено в админ-панели', request=request)

    def delete_queryset(self, request, queryset):
        from booking.booking_service import delete_booking
        for obj in queryset:
            if Booking.objects.filter(pk=obj.pk).exists():
                delete_booking(obj, user=request.user, reason='Удалено в админ-панели', request=request)


@admin.register(SpecialistScheduleException)
class SpecialistScheduleExceptionAdmin(admin.ModelAdmin):
    """Только просмотр: изменения через страницу «Рабочее время» (проверка броней + журнал)."""
    list_display = ('specialist', 'kind', 'start_date', 'end_date', 'start_time', 'end_time', 'comment')
    list_filter = ('kind', 'specialist')
    date_hierarchy = 'start_date'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ScheduleChangeLog)
class ScheduleChangeLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'specialist', 'user', 'message')
    list_filter = ('specialist',)
    readonly_fields = ('specialist', 'user', 'message', 'created_at')

    def has_add_permission(self, request):
        return False


class SpecialistScheduleAdmin(admin.ModelAdmin):
    """Недельный вид расписания — только просмотр; изменения через страницу «Рабочее время»."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    list_display = ('specialist', 'day_of_week', 'start_time', 'end_time')
    list_filter = ('specialist', 'day_of_week')
    search_fields = ('specialist__full_name',)
    ordering = ('specialist__full_name', 'day_of_week')
    change_list_template = 'admin/booking/specialistschedule/change_list.html'
    
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('week-view/', self.admin_site.admin_view(self.week_view), name='booking_specialistschedule_week_view'),
        ]
        return custom_urls + urls
    
    def week_view(self, request):
        """Недельный вид расписания: специалисты - строки, дни недели - колонки"""
        specialists = SpecialistProfile.objects.all().order_by('full_name')
        days_of_week = SpecialistSchedule.DAYS_OF_WEEK
        
        # Получаем все расписания с prefetch для оптимизации
        schedules = SpecialistSchedule.objects.select_related('specialist').all()
        
        # Создаем словарь для быстрого доступа: {specialist_id: {day_of_week: schedule}}
        schedule_dict = {}
        for schedule in schedules:
            if schedule.specialist.id not in schedule_dict:
                schedule_dict[schedule.specialist.id] = {}
            schedule_dict[schedule.specialist.id][schedule.day_of_week] = schedule
        
        # Формируем данные для шаблона
        schedule_data = []
        for specialist in specialists:
            row = {
                'specialist': specialist,
                'days': []
            }
            for day_value, day_name in days_of_week:
                schedule = schedule_dict.get(specialist.id, {}).get(day_value)
                row['days'].append({
                    'day_value': day_value,
                    'day_name': day_name,
                    'schedule': schedule,
                })
            schedule_data.append(row)
        
        context = {
            **self.admin_site.each_context(request),
            'title': 'Недельный вид расписания',
            'schedule_data': schedule_data,
            'days_of_week': days_of_week,
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request),
        }
        
        return render(request, 'admin/booking/specialistschedule/week_view.html', context)


class ScheduleTemplateDayInline(admin.TabularInline):
    """Inline для дней шаблона расписания"""
    model = ScheduleTemplateDay
    extra = 0
    max_num = 7
    fields = ('day_of_week', 'start_time', 'end_time')
    verbose_name = 'День шаблона'
    verbose_name_plural = 'Дни шаблона'


@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(admin.ModelAdmin):
    """Admin для шаблонов расписания"""
    list_display = ('name', 'description_short', 'days_count', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('name', 'description')
    inlines = [ScheduleTemplateDayInline]
    readonly_fields = ('created_at', 'updated_at')
    
    fieldsets = (
        ('Основная информация', {
            'fields': ('name', 'description')
        }),
        ('Системная информация', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    def description_short(self, obj):
        """Короткое описание для списка"""
        if obj.description:
            return obj.description[:50] + '...' if len(obj.description) > 50 else obj.description
        return '-'
    description_short.short_description = 'Описание'
    
    def days_count(self, obj):
        """Количество дней в шаблоне"""
        return obj.days.count()
    days_count.short_description = 'Дней в шаблоне'
    
    actions = ['create_template_from_specialist']
    
    def create_template_from_specialist(self, request, queryset):
        """Действие для создания шаблона из расписания специалиста"""
        specialist_id = request.POST.get('specialist_id')
        if not specialist_id:
            messages.error(request, 'Не указан специалист')
            return
        
        try:
            specialist = SpecialistProfile.objects.get(id=specialist_id)
            schedules = SpecialistSchedule.objects.filter(specialist=specialist)
            
            if not schedules.exists():
                messages.error(request, f'У специалиста {specialist.full_name} нет расписания')
                return
            
            # Создаем шаблон
            template_name = f'Шаблон из расписания {specialist.full_name}'
            template = ScheduleTemplate.objects.create(
                name=template_name,
                description=f'Создан из расписания специалиста {specialist.full_name}'
            )
            
            # Копируем дни
            for schedule in schedules:
                ScheduleTemplateDay.objects.create(
                    template=template,
                    day_of_week=schedule.day_of_week,
                    start_time=schedule.start_time,
                    end_time=schedule.end_time
                )
            
            messages.success(request, f'Шаблон "{template_name}" успешно создан из расписания {specialist.full_name}')
        except SpecialistProfile.DoesNotExist:
            messages.error(request, 'Специалист не найден')
        except Exception as e:
            messages.error(request, f'Ошибка при создании шаблона: {e}')
    
    create_template_from_specialist.short_description = 'Создать шаблон из расписания специалиста'


@admin.register(DeletedBooking)
class DeletedBookingAdmin(admin.ModelAdmin):
    """Admin для удаленных бронирований"""
    list_display = ('get_guest_name', 'get_service', 'get_specialist', 'get_deleted_at', 'restored', 'deletion_scope')
    list_filter = ('restored', 'deletion_scope', 'deleted_at')
    search_fields = ('booking_data__guest_name', 'booking_data__specialist_name', 'booking_data__cabinet_name')
    readonly_fields = ('original_id', 'booking_data', 'series_id', 'series_data', 'deleted_at', 'restored_at')
    date_hierarchy = 'deleted_at'
    ordering = ('-deleted_at',)
    
    fieldsets = (
        ('Данные бронирования', {
            'fields': ('original_id', 'booking_data', 'series_id', 'series_data')
        }),
        ('Информация об удалении', {
            'fields': ('deleted_by', 'deleted_at', 'deletion_reason', 'deletion_scope')
        }),
        ('Информация о восстановлении', {
            'fields': ('restored', 'restored_at', 'restored_by'),
            'classes': ('collapse',)
        }),
    )
    
    def get_guest_name(self, obj):
        """Имя гостя из JSON данных"""
        return obj.booking_data.get('guest_name', '—') if obj.booking_data else '—'
    get_guest_name.short_description = 'Гость'
    
    def get_service(self, obj):
        """Услуга из JSON данных"""
        return obj.booking_data.get('service_variant_name', '—') if obj.booking_data else '—'
    get_service.short_description = 'Услуга'
    
    def get_specialist(self, obj):
        """Специалист из JSON данных"""
        return obj.booking_data.get('specialist_name', '—') if obj.booking_data else '—'
    get_specialist.short_description = 'Специалист'
    
    def get_deleted_at(self, obj):
        """Дата удаления"""
        from django.utils import timezone
        return timezone.localtime(obj.deleted_at).strftime('%d.%m.%Y %H:%M')
    get_deleted_at.short_description = 'Удалено'
    get_deleted_at.admin_order_field = 'deleted_at'


@admin.register(BookingLog)
class BookingLogAdmin(admin.ModelAdmin):
    """Admin для логов бронирований"""
    list_display = ('booking', 'action', 'user', 'created_at', 'message_short')
    list_filter = ('action', 'created_at', 'user')
    search_fields = ('booking__guest_name', 'message', 'user__username')
    readonly_fields = ('booking', 'action', 'user', 'message', 'old_values', 'new_values', 'created_at', 'ip_address')
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)
    
    fieldsets = (
        ('Основная информация', {
            'fields': ('booking', 'action', 'user', 'message', 'created_at', 'ip_address')
        }),
        ('Детали изменений', {
            'fields': ('old_values', 'new_values'),
            'classes': ('collapse',)
        }),
    )
    
    def message_short(self, obj):
        """Короткое сообщение для списка"""
        if obj.message:
            return obj.message[:50] + '...' if len(obj.message) > 50 else obj.message
        return '-'
    message_short.short_description = 'Сообщение'
    
    def has_add_permission(self, request):
        """Запрещаем создание логов вручную"""
        return False
    
    def has_change_permission(self, request, obj=None):
        """Запрещаем редактирование логов"""
        return False


@admin.register(Guest)
class GuestAdmin(admin.ModelAdmin):
    """Admin для управления гостями"""
    list_display = ('display_name', 'normalized_name', 'get_booking_count', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('display_name', 'normalized_name')
    readonly_fields = ('normalized_name', 'created_at', 'updated_at')
    date_hierarchy = 'created_at'
    ordering = ('normalized_name',)
    
    fieldsets = (
        ('Основная информация', {
            'fields': ('display_name', 'normalized_name')
        }),
        ('Системная информация', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    def get_booking_count(self, obj):
        """Количество бронирований"""
        return obj.bookings.count()
    get_booking_count.short_description = 'Бронирований'
    get_booking_count.admin_order_field = 'bookings__count'
    
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'merge-duplicates/',
                self.admin_site.admin_view(self.merge_duplicates_view),
                name='booking_guest_merge_duplicates'
            ),
            path(
                'merge-duplicates/execute/',
                self.admin_site.admin_view(self.execute_merge),
                name='booking_guest_execute_merge'
            ),
        ]
        return custom_urls + urls
    
    def merge_duplicates_view(self, request):
        """Страница для просмотра и выбора дублей для объединения"""
        threshold = float(request.GET.get('threshold', 0.85))
        
        # Находим группы дублей
        duplicate_groups = find_duplicate_groups(threshold=threshold)
        
        # Подготавливаем данные для шаблона
        groups_data = []
        for group in duplicate_groups:
            primary = group['primary']
            duplicates = group['duplicates']
            
            groups_data.append({
                'primary': {
                    'id': primary.id,
                    'display_name': primary.display_name,
                    'normalized_name': primary.normalized_name,
                    'booking_count': primary.booking_count,
                },
                'duplicates': [
                    {
                        'id': dup.id,
                        'display_name': dup.display_name,
                        'normalized_name': dup.normalized_name,
                        'booking_count': dup.booking_count,
                        'similarity': calculate_similarity(primary.display_name, dup.display_name),
                    }
                    for dup in duplicates
                ],
                'total_bookings': group['total_bookings'],
            })
        
        context = {
            **self.admin_site.each_context(request),
            'title': 'Объединение дублей гостей',
            'groups': groups_data,
            'threshold': threshold,
            'total_groups': len(groups_data),
            'opts': self.model._meta,
            'has_view_permission': self.has_view_permission(request),
        }
        
        return render(request, 'admin/booking/guest/merge_duplicates.html', context)
    
    @require_http_methods(["POST"])
    def execute_merge(self, request):
        """Выполняет объединение выбранных гостей"""
        try:
            import json
            data = json.loads(request.body)
            primary_id = data.get('primary_id')
            duplicate_ids = data.get('duplicate_ids', [])
            
            if not primary_id or not duplicate_ids:
                return JsonResponse({'success': False, 'error': 'Не указаны ID гостей'}, status=400)
            
            # Получаем гостей
            try:
                primary_guest = Guest.objects.get(id=primary_id)
            except Guest.DoesNotExist:
                return JsonResponse({'success': False, 'error': 'Основной гость не найден'}, status=404)
            
            duplicate_guests = Guest.objects.filter(id__in=duplicate_ids)
            if duplicate_guests.count() != len(duplicate_ids):
                return JsonResponse({'success': False, 'error': 'Некоторые гости-дубли не найдены'}, status=404)
            
            # Выполняем объединение
            bookings_updated = merge_guests(primary_guest, list(duplicate_guests), user=request.user)
            
            return JsonResponse({
                'success': True,
                'message': f'Объединено {len(duplicate_ids)} гостей, перенесено {bookings_updated} бронирований'
            })
            
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)
    
    actions = ['merge_selected_guests']
    
    def merge_selected_guests(self, request, queryset):
        """Действие для объединения выбранных гостей"""
        if queryset.count() < 2:
            messages.error(request, 'Выберите минимум 2 гостя для объединения')
            return
        
        # Определяем основного гостя (с наибольшим количеством бронирований)
        primary = queryset.annotate(booking_count=Count('bookings')).order_by('-booking_count').first()
        duplicates = queryset.exclude(id=primary.id)
        
        bookings_updated = merge_guests(primary, list(duplicates), user=request.user)
        
        messages.success(
            request,
            f'Объединено {duplicates.count()} гостей с "{primary.display_name}". '
            f'Перенесено {bookings_updated} бронирований.'
        )
    
    merge_selected_guests.short_description = 'Объединить выбранных гостей'


admin.site.register(SystemSettings, SingletonModelAdmin)
admin.site.register(CabinetType)
admin.site.register(Cabinet)
admin.site.register(SpecialistSchedule, SpecialistScheduleAdmin)
admin.site.register(ServiceVariant)
admin.site.register(CabinetClosure)


@admin.register(UserApiKey)
class UserApiKeyAdmin(admin.ModelAdmin):
    list_display = ('name', 'user', 'prefix', 'is_active', 'created_at', 'last_used_at', 'expires_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'user__username', 'prefix')
    readonly_fields = ('prefix', 'key_hash', 'created_at', 'last_used_at')
    raw_id_fields = ('user',)

    def has_add_permission(self, request):
        return False


@admin.register(CalendarNote)
class CalendarNoteAdmin(admin.ModelAdmin):
    list_display = ('start_time', 'end_time', 'comment_short', 'created_by', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('comment',)
    readonly_fields = ('created_at', 'updated_at')
    date_hierarchy = 'start_time'

    def comment_short(self, obj):
        return (obj.comment[:50] + '…') if obj.comment and len(obj.comment) > 50 else (obj.comment or '')
    comment_short.short_description = 'Комментарий'
