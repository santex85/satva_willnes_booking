"""Группы ролей Admin и Specialist должны существовать (раздел «Сотрудники» назначает роли через них).

Идемпотентно: get_or_create, членство пользователей в группах не меняется. Откат ничего не удаляет.
"""
from django.db import migrations

ROLE_GROUPS = ('Admin', 'Specialist')


def ensure_groups(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    for name in ROLE_GROUPS:
        Group.objects.get_or_create(name=name)


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('booking', '0017_specialist_status'),
    ]

    operations = [
        migrations.RunPython(ensure_groups, migrations.RunPython.noop),
    ]
