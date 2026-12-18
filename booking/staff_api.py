"""
Staff API: /api/v1/staff/ — те же операции, что в разделе «Сотрудники» (через booking.staff_service).
Только для администратора. Идентификатор — id пользователя.
"""
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django import forms as django_forms
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from . import staff_service as svc
from .forms import normalize_full_name, validate_new_username
from .models import ScheduleTemplate, Service, SpecialistProfile
from .permissions import IsAdminRole
from .staff_views import _row


def _as_drf_error(error):
    if isinstance(error, django_forms.ValidationError):
        return serializers.ValidationError(error.messages)
    return error


class StaffSerializer(serializers.Serializer):
    id = serializers.IntegerField(source='user.pk', read_only=True)
    username = serializers.CharField(source='user.username', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)
    full_name = serializers.CharField(source='name', read_only=True)
    status = serializers.CharField(read_only=True)
    role = serializers.SerializerMethodField()
    is_admin = serializers.BooleanField(read_only=True)
    is_specialist = serializers.BooleanField(read_only=True)
    specialist_id = serializers.SerializerMethodField()
    service_ids = serializers.SerializerMethodField()
    problems = serializers.ListField(child=serializers.CharField(), read_only=True)

    def get_role(self, row) -> str:
        return row['role']

    def get_specialist_id(self, row) -> int | None:
        return row['profile'].pk if row['profile'] else None

    def get_service_ids(self, row) -> list[int]:
        if not row['profile']:
            return []
        return sorted(s.pk for s in row['profile'].services_can_perform.all())


class StaffCreateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=200)
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField(required=False, allow_blank=True, default='')
    role = serializers.ChoiceField(choices=svc.ROLE_CHOICES, default=svc.ROLE_SPECIALIST)
    service_ids = serializers.PrimaryKeyRelatedField(queryset=Service.objects.all(), many=True, required=False,
                                                     default=list)
    template_id = serializers.PrimaryKeyRelatedField(queryset=ScheduleTemplate.objects.all(), required=False,
                                                     allow_null=True, default=None)
    password = serializers.CharField(required=False, allow_blank=True, write_only=True, default='',
                                     help_text='Пусто — будет создан временный пароль (вернётся в ответе один раз).')

    def validate_username(self, value):
        try:
            return validate_new_username(value)
        except django_forms.ValidationError as error:
            raise _as_drf_error(error)

    def validate_full_name(self, value):
        try:
            return normalize_full_name(value)
        except django_forms.ValidationError as error:
            raise _as_drf_error(error)

    def validate(self, attrs):
        if attrs.get('password'):
            try:
                validate_password(attrs['password'], user=User(username=attrs.get('username', ''),
                                                               email=attrs.get('email', '')))
            except django_forms.ValidationError as error:
                raise serializers.ValidationError({'password': error.messages})
        return attrs


class StaffUpdateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=200, required=False)
    email = serializers.EmailField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=svc.ROLE_CHOICES, required=False)
    service_ids = serializers.PrimaryKeyRelatedField(queryset=Service.objects.all(), many=True, required=False)

    def validate_full_name(self, value):
        try:
            return normalize_full_name(value)
        except django_forms.ValidationError as error:
            raise _as_drf_error(error)


class StaffPasswordSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True)


def _conflict_response(error):
    return Response({
        'code': 'staff_conflict',
        'detail': str(error),
        'bookings': [{'id': b.pk, 'start_time': b.start_time, 'guest_name': b.guest_name}
                     for b in error.bookings],
    }, status=status.HTTP_409_CONFLICT)


class StaffViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Сотрудники салона (администраторы и специалисты), заявки на регистрацию, отключение."""
    permission_classes = [IsAdminRole]
    serializer_class = StaffSerializer
    queryset = User.objects.none()

    def _rows(self):
        from .staff_views import _load_rows
        rows = _load_rows()
        wanted = self.request.query_params.get('status')
        if wanted:
            rows = [r for r in rows if r['status'] == wanted]
        return rows

    def _row_for(self, user):
        profile = SpecialistProfile.objects.prefetch_related('services_can_perform').annotate(
            services_count=Count('services_can_perform', distinct=True),
            schedule_days=Count('schedules', distinct=True),
        ).filter(user=user).first()
        return _row(user, profile)

    def _user(self):
        staff_ids = svc.staff_users().values_list('pk', flat=True)
        return get_object_or_404(User.objects.filter(pk__in=list(staff_ids)), pk=self.kwargs['pk'])

    def list(self, request, *args, **kwargs):
        rows = self._rows()
        page = self.paginate_queryset(rows)
        if page is not None:
            return self.get_paginated_response(StaffSerializer(page, many=True).data)
        return Response(StaffSerializer(rows, many=True).data)

    def retrieve(self, request, *args, **kwargs):
        return Response(StaffSerializer(self._row_for(self._user())).data)

    @extend_schema(request=StaffCreateSerializer, responses={201: StaffSerializer})
    def create(self, request, *args, **kwargs):
        data = StaffCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        try:
            created = svc.create_staff(
                actor=request.user, username=v['username'], full_name=v['full_name'], email=v['email'],
                role=v['role'], services=v['service_ids'], template=v['template_id'],
                password=v['password'] or None,
            )
        except IntegrityError:
            raise serializers.ValidationError({'username': ['Пользователь с таким логином уже существует.']})
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        body = StaffSerializer(self._row_for(created.user)).data
        if created.generated_password:
            body['generated_password'] = created.generated_password
        return Response(body, status=status.HTTP_201_CREATED)

    @extend_schema(request=StaffUpdateSerializer, responses={200: StaffSerializer})
    def partial_update(self, request, *args, **kwargs):
        user = self._user()
        data = StaffUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        try:
            # Все изменения одного запроса — одной транзакцией: ошибка откатывает и уже сделанные шаги.
            with transaction.atomic():
                if 'full_name' in v or 'email' in v:
                    svc.update_profile(user, request.user, full_name=v.get('full_name', ''),
                                       email=v.get('email', user.email))
                if 'role' in v:
                    svc.set_role(user, v['role'], request.user)
                if 'service_ids' in v:
                    profile = svc.get_profile(user)
                    if profile is None or profile.status != SpecialistProfile.STATUS_ACTIVE:
                        raise svc.StaffError('Услуги назначаются только работающему специалисту.')
                    svc.set_services(profile, v['service_ids'], request.user)
        except svc.StaffConflictError as error:
            return _conflict_response(error)
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        return Response(StaffSerializer(self._row_for(user)).data)

    def _profile_or_404(self, user):
        profile = svc.get_profile(user)
        if profile is None:
            from django.http import Http404
            raise Http404
        return profile

    @extend_schema(request=None, responses={200: StaffSerializer})
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        user = self._user()
        try:
            svc.approve(self._profile_or_404(user), request.user)
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        return Response(StaffSerializer(self._row_for(user)).data)

    @extend_schema(request=None, responses={204: None, 200: StaffSerializer})
    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        """204 — заявка и пользователь удалены; 200 — у пользователя были данные, он только закрыт."""
        user = self._user()
        try:
            deleted = svc.reject(self._profile_or_404(user), request.user)
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        if deleted:
            return Response(status=status.HTTP_204_NO_CONTENT)
        user.refresh_from_db()
        return Response(StaffSerializer(self._row_for(user)).data)

    @extend_schema(request=None, responses={200: StaffSerializer})
    @action(detail=True, methods=['post'])
    def deactivate(self, request, pk=None):
        user = self._user()
        try:
            svc.deactivate(user, request.user)
        except svc.StaffConflictError as error:
            return _conflict_response(error)
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        return Response(StaffSerializer(self._row_for(user)).data)

    @extend_schema(request=None, responses={200: StaffSerializer})
    @action(detail=True, methods=['post'])
    def activate(self, request, pk=None):
        user = self._user()
        try:
            svc.activate(user, request.user)
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        return Response(StaffSerializer(self._row_for(user)).data)

    @extend_schema(request=StaffPasswordSerializer, responses={204: None})
    @action(detail=True, methods=['post'], url_path='set-password')
    def set_password(self, request, pk=None):
        user = self._user()
        data = StaffPasswordSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            validate_password(data.validated_data['password'], user=user)
            svc.set_password(user, data.validated_data['password'], request.user)
        except django_forms.ValidationError as error:
            raise serializers.ValidationError({'password': error.messages})
        except svc.StaffError as error:
            raise serializers.ValidationError({'detail': str(error)})
        return Response(status=status.HTTP_204_NO_CONTENT)
