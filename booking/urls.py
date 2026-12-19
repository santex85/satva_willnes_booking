"""
URL configuration for booking app
"""
from django.urls import path
import logging

from . import views
from . import api_key_views
from . import schedule_views
from . import staff_views
from . import catalog_views

logger = logging.getLogger(__name__)

urlpatterns = [
    path('', views.index_view, name='index'),
    path('register/specialist/', views.specialist_register_view, name='specialist_register'),
    path('calendar/', views.calendar_view, name='calendar'),
    path('calendar/specialists/', views.specialists_overview_view, name='specialists_overview'),
    path('calendar/feed/', views.calendar_feed_view, name='calendar_feed'),
    path('calendar/closures/', views.cabinet_closure_feed_view, name='calendar_closure_feed'),
    path('calendar/closures/create/', views.create_cabinet_closure_view, name='create_cabinet_closure'),
    path('calendar/closures/<int:pk>/delete/', views.delete_cabinet_closure_view, name='delete_cabinet_closure'),
    path('calendar/notes/create/', views.create_calendar_note_view, name='create_calendar_note'),
    path('calendar/notes/<int:pk>/edit/', views.edit_calendar_note_view, name='edit_calendar_note'),
    path('calendar/notes/<int:pk>/delete/', views.delete_calendar_note_view, name='delete_calendar_note'),
    path('calendar/resources/specialists/', views.specialist_resources_view, name='specialist_resources'),
    path('calendar/resources/cabinets/', views.cabinet_resources_view, name='cabinet_resources'),
    path('api/specialists-for-service/', views.get_specialists_for_service_view, name='specialists_for_service'),
    path('api/available-cabinets/', views.get_available_cabinets_view, name='available_cabinets'),
    path('select-service/', views.select_service_view, name='select_service'),
    path('select-slot/', views.select_slot_view, name='select_slot'),
    path('create-booking/', views.create_booking_view, name='create_booking'),
    path('booking/quick-create/', views.quick_create_booking_view, name='quick_create_booking'),
    path('booking/duplicate/', views.duplicate_booking_view, name='duplicate_booking'),
    path('booking/update-time/', views.update_booking_time_view, name='update_booking_time'),
    path('booking/<int:pk>/', views.booking_detail_view, name='booking_detail'),
    path('booking/<int:pk>/validate/', views.validate_booking_edit_view, name='validate_booking_edit'),
    path('booking/<int:pk>/logs/', views.booking_logs_view, name='booking_logs'),
    path('booking/<int:pk>/delete/', views.BookingDeleteView.as_view(), name='booking_delete'),
    path('manage-schedules/', views.manage_schedules_view, name='manage_schedules'),
    path('schedules/copy/', views.copy_schedule_view, name='copy_schedule'),
    path('schedules/apply-template/', views.apply_template_view, name='apply_template'),
    path('reports/', views.reports_view, name='reports'),
    path('reports/download/', views.download_report_view, name='download_report'),
    path('reports/download-guest/', views.download_guest_report_view, name='download_guest_report'),
    path('reports/merge-guests-db/', views.merge_guests_in_db_view, name='merge_guests_in_db'),
    path('my-schedule/', views.my_schedule_view, name='my_schedule'),
    path('my-schedule/hours/', schedule_views.working_hours_view, name='my_working_hours'),
    path('staff/', staff_views.staff_list_view, name='staff_list'),
    path('staff/new/', staff_views.staff_create_view, name='staff_create'),
    path('staff/services/', staff_views.staff_services_matrix_view, name='staff_services_matrix'),
    path('staff/services/toggle/', staff_views.staff_service_toggle_view, name='staff_service_toggle'),
    path('staff/<int:user_id>/', staff_views.staff_detail_view, name='staff_detail'),
    path('services/', catalog_views.service_list_view, name='catalog_list'),
    path('services/new/', catalog_views.service_create_view, name='catalog_service_new'),
    path('services/cabinets/', catalog_views.cabinets_view, name='catalog_cabinets'),
    path('services/<int:pk>/', catalog_views.service_detail_view, name='catalog_service_detail'),
    path('specialists/<int:specialist_id>/hours/', schedule_views.working_hours_view,
         name='specialist_working_hours'),
    path('schedule-exceptions/<int:pk>/delete/', schedule_views.delete_schedule_exception_view,
         name='delete_schedule_exception'),

    # Deleted bookings
    path('deleted-bookings/', views.deleted_bookings_view, name='deleted_bookings'),
    path('deleted-bookings/<int:pk>/', views.deleted_booking_detail_view, name='deleted_booking_detail'),
    path('deleted-bookings/<int:pk>/restore/', views.restore_booking_view, name='restore_booking'),
    path('deleted-bookings/<int:pk>/delete/', views.permanently_delete_view, name='permanently_delete'),

    # API-ключи (профиль)
    path('profile/api-keys/', api_key_views.api_keys_profile_view, name='api_keys_profile'),
    path('profile/api-keys/create/', api_key_views.api_key_create_view, name='api_key_create'),
    path('profile/api-keys/<int:pk>/revoke/', api_key_views.api_key_revoke_view, name='api_key_revoke'),
]
