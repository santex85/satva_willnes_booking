"""
Утилиты для работы с именами гостей: нормализация, поиск похожих, объединение
"""
import re
from typing import List, Tuple, Dict
from django.db.models import CharField, Count, F, Q, Value
from django.db.models.functions import Cast, Concat
from django.db import transaction
from .models import Guest, Booking


def normalize_guest_name(name: str) -> str:
    """
    Нормализует имя гостя для сравнения и поиска.
    
    Правила нормализации:
    - Удаление лишних пробелов
    - Правильная капитализация (каждое слово с заглавной буквы)
    - Удаление начальных/конечных пробелов
    
    Примеры:
    "ИВАН ИВАНОВ" -> "Иван Иванов"
    "иван  иванов" -> "Иван Иванов"
    "  Петрова Мария  " -> "Петрова Мария"
    """
    if not name:
        return ""
    
    # Удаляем лишние пробелы и нормализуем
    normalized = re.sub(r'\s+', ' ', name.strip())
    
    # Капитализация: каждое слово с заглавной буквы
    # Разбиваем по пробелам, капитализируем каждое слово
    words = normalized.split()
    capitalized_words = []
    
    for word in words:
        if word:
            # Первая буква заглавная, остальные строчные
            capitalized = word[0].upper() + word[1:].lower() if len(word) > 1 else word.upper()
            capitalized_words.append(capitalized)
    
    return ' '.join(capitalized_words)


def calculate_similarity(name1: str, name2: str) -> float:
    """
    Схожесть двух имён гостей (0.0–1.0) для ПОДСКАЗОК о возможных дублях.

    Сравниваются строки (порядок букв важен) с учётом перестановки слов
    («Иван Иванов» = «Иванов Иван»). Раньше сравнивались наборы букв, и разные люди
    («Daniel Smith» / «Daniela Smith», «Maria Lopez» / «Mario Lopez») получали 1.0.
    Решение о слиянии всегда принимает человек.
    """
    from difflib import SequenceMatcher

    norm1 = normalize_guest_name(name1).lower()
    norm2 = normalize_guest_name(name2).lower()
    if not norm1 or not norm2:
        return 0.0
    if norm1 == norm2:
        return 1.0
    sorted1 = ' '.join(sorted(norm1.split()))
    sorted2 = ' '.join(sorted(norm2.split()))
    if sorted1 == sorted2:
        return 0.95  # перестановка слов
    return round(max(SequenceMatcher(None, norm1, norm2).ratio(),
                     SequenceMatcher(None, sorted1, sorted2).ratio()) * 0.95, 4)


def find_similar_guests(name: str, threshold: float = 0.8, limit: int = 10) -> List[Guest]:
    """
    Находит похожих гостей по имени.
    
    Args:
        name: Имя для поиска
        threshold: Минимальный порог схожести (0.0 - 1.0)
        limit: Максимальное количество результатов
        
    Returns:
        Список объектов Guest, отсортированных по схожести
    """
    if not name:
        return []
    
    normalized = normalize_guest_name(name)
    
    # Сначала ищем точные совпадения по normalized_name
    exact_matches = Guest.objects.filter(normalized_name=normalized)
    
    # Затем ищем похожие (по началу имени или частичному совпадению)
    # Используем простой поиск по началу нормализованного имени
    similar_queryset = Guest.objects.exclude(normalized_name=normalized).filter(
        Q(normalized_name__icontains=normalized[:3]) |  # Первые 3 символа
        Q(display_name__icontains=name[:3])
    )
    
    # Вычисляем схожесть для каждого результата
    candidates = []
    for guest in similar_queryset:
        similarity = calculate_similarity(name, guest.display_name)
        if similarity >= threshold:
            candidates.append((similarity, guest))
    
    # Сортируем по схожести (убывание)
    candidates.sort(key=lambda x: x[0], reverse=True)
    
    # Возвращаем только гостей, без коэффициентов схожести
    result = [guest for _, guest in candidates[:limit]]
    
    # Добавляем точные совпадения в начало
    exact_list = list(exact_matches)
    for guest in exact_list:
        if guest not in result:
            result.insert(0, guest)
    
    return result


def find_duplicate_groups(threshold: float = 0.85) -> List[Dict]:
    """
    Находит группы потенциальных дублей среди всех гостей.
    
    Args:
        threshold: Минимальный порог схожести для группировки
        
    Returns:
        Список словарей с информацией о группах дублей:
        [
            {
                'primary': Guest,  # Основной гость (с наибольшим количеством бронирований)
                'duplicates': [Guest, ...],  # Похожие гости
                'similarity_scores': {guest_id: score},  # Оценки схожести
                'total_bookings': int,  # Общее количество бронирований в группе
            },
            ...
        ]
    """
    all_guests = Guest.objects.annotate(
        booking_count=Count('bookings')
    ).order_by('-booking_count')
    
    processed = set()
    groups = []
    
    for guest in all_guests:
        if guest.id in processed:
            continue
        
        # Ищем похожих гостей
        similar_guests = []
        similarity_scores = {}
        
        for other_guest in all_guests:
            if other_guest.id == guest.id or other_guest.id in processed:
                continue
            
            # Быстрый отсев заведомо разных имён до точного сравнения (иначе O(n²) медленно).
            from difflib import SequenceMatcher
            if SequenceMatcher(None, guest.display_name.lower(), other_guest.display_name.lower()).real_quick_ratio() \
                    < threshold:
                continue
            similarity = calculate_similarity(guest.display_name, other_guest.display_name)
            if similarity >= threshold:
                similar_guests.append(other_guest)
                similarity_scores[other_guest.id] = similarity
                processed.add(other_guest.id)
        
        if similar_guests:
            # Определяем основного гостя (с наибольшим количеством бронирований)
            all_in_group = [guest] + similar_guests
            primary = max(all_in_group, key=lambda g: g.booking_count)
            
            # Убираем основного из списка дублей
            duplicates = [g for g in all_in_group if g.id != primary.id]
            
            total_bookings = sum(g.booking_count for g in all_in_group)
            
            groups.append({
                'primary': primary,
                'duplicates': duplicates,
                'similarity_scores': similarity_scores,
                'total_bookings': total_bookings,
            })
            
            processed.add(guest.id)
    
    return groups


def models_concat_id():
    """Временное уникальное значение normalized_name для гостей, которые сейчас будут удалены."""
    return Concat(Value('__merged__'), Cast(F('id'), CharField()))


class GuestMergeError(ValueError):
    """Слияние невозможно (например, выбранное имя уже занято другим гостем)."""


@transaction.atomic
def merge_guests(primary_guest: Guest, duplicate_guests: List[Guest], primary_display_name: str = None,
                 user=None) -> int:
    """
    Объединяет гостей-дублей в основного.

    * Дубли без повторов и без самого основного (раньше «слияние с собой» удаляло гостя).
    * Новое имя основного меняет и display_name, и normalized_name; если такое имя уже у другого
      гостя (не из сливаемых) — GuestMergeError, ничего не меняется.
    * Все брони основного и дублей (и старые брони без карточки с именами дублей) получают
      единое имя; каждое изменение пишется в историю брони.
    Возвращает количество перенесённых на основного броней.
    """
    from .models import BookingLog

    primary_guest = Guest.objects.select_for_update().get(pk=primary_guest.pk)
    duplicates = {g.pk: g for g in duplicate_guests if g.pk != primary_guest.pk}
    duplicate_list = list(Guest.objects.select_for_update().filter(pk__in=list(duplicates)))
    duplicate_ids = [g.pk for g in duplicate_list]

    if primary_display_name and primary_display_name.strip():
        display = ' '.join(primary_display_name.split())
        normalized = normalize_guest_name(display)
        taken = Guest.objects.filter(normalized_name=normalized).exclude(pk__in=[primary_guest.pk, *duplicate_ids])
        if taken.exists():
            raise GuestMergeError(f'Имя «{display}» уже у другого гостя — выберите другое или объедините и его.')
        # Сначала освобождаем normalized_name у дублей (уникальный индекс), затем переименовываем основного.
        Guest.objects.filter(pk__in=duplicate_ids).update(normalized_name=models_concat_id())
        primary_guest.display_name = display
        primary_guest.normalized_name = normalized
        primary_guest.save(update_fields=['display_name', 'normalized_name', 'updated_at'])

    name = primary_guest.display_name
    affected = list(Booking.objects.filter(
        Q(guest_id__in=[primary_guest.pk, *duplicate_ids])
        | Q(guest__isnull=True, guest_name__in=[g.display_name for g in duplicate_list])
    ).values_list('pk', 'guest_name', 'guest_id'))
    moved = sum(1 for _pk, _n, gid in affected if gid != primary_guest.pk)
    Booking.objects.filter(pk__in=[pk for pk, *_ in affected]).update(guest=primary_guest, guest_name=name)
    BookingLog.objects.bulk_create([
        BookingLog(booking_id=pk, booking_ref_id=pk, action='updated', user=user,
                   message=f'Гость объединён: «{old}» → «{name}»',
                   old_values={'guest_name': old, 'guest_id': gid},
                   new_values={'guest_name': name, 'guest_id': primary_guest.pk})
        for pk, old, gid in affected if old != name or gid != primary_guest.pk
    ])
    Guest.objects.filter(pk__in=duplicate_ids).delete()
    return moved
