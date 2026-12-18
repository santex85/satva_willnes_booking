    let calendar;
    let currentView = 'timeGridDay';
    let currentResourceType = 'specialist';
    let canManageClosures = false;
    let canManageNotes = false;
    let copyShortcutsEnabled = false;
    const SUPPORTED_VIEWS = ['dayGridMonth', 'timeGridWeek', 'timeGridThreeDay', 'timeGridDay'];
    const WIDTH_MODE_STORAGE_KEY = 'calendarWidthMode';
    const VIEW_STORAGE_KEY = 'calendarView';
    const DATE_STORAGE_KEY = 'calendarDate';
    let currentWidthMode = 'standard'; // standard | wide | fullscreen
    let currentDate = null;
    let quickBookingModal = null;
    let closureFeedUrl = '';
    let closureCreateUrl = '';
    const closureDeleteBaseUrl = "/calendar/closures/";
    let duplicateBookingUrl = '';
    const quickBookingFormEl = document.getElementById('quickBookingForm');
    const quickRecurrenceToggle = document.getElementById('quick_recurrence_enabled');
    const quickRecurrenceSettings = document.querySelector('[data-role="quick-recurrence-settings"]');
    const quickRecurrenceFrequency = document.getElementById('quick_recurrence_frequency');
    const quickRecurrenceIntervalLabel = document.querySelector('[data-role="quick-recurrence-interval-label"]');
    const quickRecurrenceWeekdaysBlock = document.querySelector('[data-role="quick-recurrence-weekdays"]');
    const quickRecurrenceEndType = document.getElementById('quick_recurrence_end_type');
    const quickRecurrenceCountField = document.querySelector('[data-role="quick-recurrence-count-field"]');
    const quickRecurrenceUntilField = document.querySelector('[data-role="quick-recurrence-until-field"]');
    const quickRecurrenceOccurrences = document.getElementById('quick_recurrence_occurrences');
    const quickRecurrenceExcludedDisplay = document.querySelector('[data-role="quick-recurrence-excluded-display"]');
    const quickRecurrenceExcludedHidden = document.getElementById('quick_recurrence_excluded_dates');
    let bookingEditModal;
    const bookingEditModalEl = document.getElementById('bookingEditModal');
    const bookingEditModalBody = document.getElementById('bookingEditModalBody');
    const closureFormEl = document.getElementById('cabinetClosureForm');
    const closureModalEl = document.getElementById('cabinetClosureModal');
    const closureDeleteModalEl = document.getElementById('closureDeleteModal');
    const closureDeleteCabinetNameEl = document.getElementById('closureDeleteCabinetName');
    const closureDeletePeriodEl = document.getElementById('closureDeletePeriod');
    const confirmClosureDeleteBtn = document.getElementById('confirmClosureDeleteBtn');
    let noteCreateUrl = '';
    let noteEditUrlTemplate = '';
    let noteDeleteUrlTemplate = '';
    let calendarNoteCreateModal = null;
    let calendarNoteEditModal = null;
    let calendarNoteDeleteModal = null;
    let noteCreateStartPicker = null;
    let noteCreateEndPicker = null;
    let currentEditNoteId = null;
    let pendingNoteDeleteId = null;
    let cabinetClosureModal;
    let closureDeleteModal;
    let pendingClosureDeleteId = null;
    let closureStartPicker = null;
    let closureEndPicker = null;
    let hoveredBookingEvent = null;
    let copiedBookingBuffer = null;
    let lastSlotSelection = null;
    let copyPasteHandlerAttached = false;
    let resultModalInstance = null;
    let resultModalHideTimeout = null;
    const isMacPlatform = typeof navigator !== 'undefined' && navigator.platform ? navigator.platform.toUpperCase().includes('MAC') : false;

    // Получаем CSRF token
    function getCookie(name) {
        let cookieValue = null;
        if (document.cookie && document.cookie !== '') {
            const cookies = document.cookie.split(';');
            for (let i = 0; i < cookies.length; i++) {
                const cookie = cookies[i].trim();
                if (cookie.substring(0, name.length + 1) === (name + '=')) {
                    cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                    break;
                }
            }
        }
        return cookieValue;
    }
    const csrftoken = getCookie('csrftoken');

    document.addEventListener('DOMContentLoaded', function() {
        // Читаем data-атрибуты из DOM
        const calendarPage = document.getElementById("calendar-page");
        if (calendarPage) {
            canManageClosures = calendarPage.dataset.canManageClosures === "true";
            canManageNotes = calendarPage.dataset.canManageNotes === "true";
            copyShortcutsEnabled = calendarPage.dataset.copyShortcutsEnabled === "true";
            closureFeedUrl = calendarPage.dataset.closureFeedUrl || '';
            closureCreateUrl = calendarPage.dataset.closureCreateUrl || '';
            noteCreateUrl = calendarPage.dataset.noteCreateUrl || '';
            noteEditUrlTemplate = calendarPage.dataset.noteEditUrl || '';
            noteDeleteUrlTemplate = calendarPage.dataset.noteDeleteUrl || '';
            duplicateBookingUrl = calendarPage.dataset.duplicateBookingUrl || '';
        }
        
        restoreWidthMode();
        applyWidthModeClass();
        restoreViewState();
        updateViewSwitcherButtons();
        initCalendar();
        if (copyShortcutsEnabled) {
            initCopyPasteShortcuts();
        }
        updateWidthButton();
        initQuickBookingModal();
        initCabinetClosureModals();
        if (canManageNotes) {
            initCalendarNoteModals();
        }
        attachNavigationControls();
        updateCalendarTitle();
    });

    function initCalendar() {
        const calendarEl = document.getElementById('calendar');

        const eventSources = [
            {
                url: '/calendar/feed/',
            }
        ];
        if (canManageClosures) {
            eventSources.push({
                url: closureFeedUrl,
                className: 'cabinet-closure-event',
            });
        }

        calendar = new FullCalendar.Calendar(calendarEl, {
            initialView: currentView,
            initialDate: currentDate || undefined,
            locale: 'ru',
            headerToolbar: false,
            nowIndicator: true,
            views: {
                timeGridThreeDay: {
                    type: 'timeGrid',
                    duration: { days: 3 }
                }
            },
            // Адаптивность для мобильных устройств
            height: 'auto',
            aspectRatio: window.innerWidth < 768 ? 1.5 : 1.8,
            eventDisplay: 'block',
            eventTimeFormat: {
                hour: '2-digit',
                minute: '2-digit',
                hour12: false
            },
            eventContent: function(arg) {
                const props = arg.event.extendedProps || {};
                if (props.eventType === 'booking') {
                    const wrap = document.createElement('div');
                    wrap.className = 'fc-event-main-frame';
                    const container = document.createElement('div');
                    container.className = 'fc-event-title-container';
                    const titleEl = document.createElement('div');
                    titleEl.className = 'fc-event-title';
                    titleEl.textContent = arg.event.title || '';
                    container.appendChild(titleEl);
                    if (props.comment && props.comment.trim()) {
                        const commentEl = document.createElement('div');
                        commentEl.className = 'fc-event-title fc-event-title-comment';
                        commentEl.textContent = props.comment.length > 80 ? props.comment.slice(0, 80) + '…' : props.comment;
                        container.appendChild(commentEl);
                    }
                    wrap.appendChild(container);
                    return { domNodes: [wrap] };
                }
                if (props.eventType === 'technical_note') {
                    const wrap = document.createElement('div');
                    wrap.className = 'fc-event-main-frame';
                    const container = document.createElement('div');
                    container.className = 'fc-event-title-container';
                    const titleEl = document.createElement('div');
                    titleEl.className = 'fc-event-title';
                    titleEl.textContent = arg.event.title || (props.comment ? (props.comment.length > 80 ? props.comment.slice(0, 80) + '…' : props.comment) : 'Заметка');
                    container.appendChild(titleEl);
                    wrap.appendChild(container);
                    return { domNodes: [wrap] };
                }
                if (props.eventType === 'closure') {
                    const titleEl = document.createElement('div');
                    titleEl.className = 'fc-event-title';
                    titleEl.textContent = arg.event.title + (props.reason ? ` — ${props.reason}` : '');
                    return { domNodes: [titleEl] };
                }
                return null;
            },
            eventSources: eventSources,
            // Часы сетки — по графикам, особым часам и реальным броням (считает сервер).
            slotMinTime: (document.getElementById('calendar-page') || {dataset: {}}).dataset.slotMin || '08:00:00',
            slotMaxTime: (document.getElementById('calendar-page') || {dataset: {}}).dataset.slotMax || '22:00:00',
            slotDuration: '00:30:00',
            eventClick: function(info) {
                info.jsEvent.preventDefault();
                const eventType = info.event.extendedProps ? info.event.extendedProps.eventType : 'booking';
                if (eventType === 'closure') {
                    if (canManageClosures && info.event.extendedProps.canDelete) {
                        promptClosureDelete(info.event);
                    }
                    return;
                }
                if (eventType === 'technical_note') {
                    const noteId = info.event.extendedProps && info.event.extendedProps.noteId != null
                        ? info.event.extendedProps.noteId
                        : (String(info.event.id).startsWith('note-') ? parseInt(info.event.id.replace('note-', ''), 10) : null);
                    if (canManageNotes && noteId) {
                        openCalendarNoteEditModal(noteId);
                    }
                    return;
                }
                saveViewState();
                openBookingEditModal(info.event.id);
            },
            dateClick: function(info) {
                // Обработка клика на свободный слот
                const view = info.view.type;
                let targetDate = new Date(info.date);

                if (view === 'dayGridMonth') {
                    if (copyShortcutsEnabled && copiedBookingBuffer) {
                        targetDate.setHours(copiedBookingBuffer.startHours, copiedBookingBuffer.startMinutes, 0, 0);
                    } else {
                        targetDate.setHours(9, 0, 0, 0);
                    }
                }

                lastSlotSelection = new Date(targetDate);

                if (copyShortcutsEnabled && copiedBookingBuffer) {
                    info.jsEvent.preventDefault();
                    duplicateCopiedBooking(targetDate);
                    return;
                }

                // Открываем модалку с вкладками «Бронирование» / «Заметка» и подставляем дату
                openSlotModal(targetDate, info.dateStr, 'booking');
            },
            eventDidMount: function(info) {
                const eventType = info.event.extendedProps ? info.event.extendedProps.eventType : 'booking';
                if (eventType === 'closure') {
                    info.el.classList.add('cabinet-closure-event');
                    info.el.style.right = '';
                    return;
                }
                if (eventType === 'technical_note') {
                    info.el.classList.add('technical-note-event');
                    info.el.style.right = '';
                    return;
                }
                const viewType = info.view ? info.view.type : calendar.view.type;
                if (viewType === 'timeGridWeek' || viewType === 'timeGridDay') {
                    const currentRight = info.el.style.right;
                    if (!currentRight || currentRight === '0%') {
                        info.el.style.right = '25%';
                    }
                } else {
                    info.el.style.right = '';
                }
            },
            eventDrop: function(info) {
                // Обработка перетаскивания события
                handleEventDrop(info);
            },
            eventMouseEnter: handleEventMouseEnter,
            eventMouseLeave: handleEventMouseLeave,
            datesSet: function() {
                saveViewState();
                updateViewSwitcherButtons();
                updateCalendarTitle();
            },
            eventStartEditable: true,
            eventDurationEditable: false,  // Запрещаем изменение длительности через drag
            editable: true,
            allDaySlot: false
        });

        calendar.render();
        setTimeout(() => calendar.updateSize(), 100);
    }

    function handleEventMouseEnter(info) {
        if (!copyShortcutsEnabled) {
            return;
        }
        if (!info || !info.event) {
            return;
        }
        const eventType = info.event.extendedProps ? info.event.extendedProps.eventType : 'booking';
        if (eventType !== 'booking') {
            return;
        }
        hoveredBookingEvent = info.event;
    }

    function handleEventMouseLeave(info) {
        if (!copyShortcutsEnabled) {
            return;
        }
        if (!info || !info.event) {
            return;
        }
        if (hoveredBookingEvent && hoveredBookingEvent.id === info.event.id) {
            hoveredBookingEvent = null;
        }
    }

    function initCopyPasteShortcuts() {
        if (copyPasteHandlerAttached) {
            return;
        }
        if (!copyShortcutsEnabled) {
            return;
        }
        document.addEventListener('keydown', handleCopyPasteShortcut, true);
        copyPasteHandlerAttached = true;
    }

    function handleCopyPasteShortcut(event) {
        if (!copyShortcutsEnabled) {
            return;
        }
        const activeElement = document.activeElement;
        const isIgnoredElement = activeElement
            && (activeElement.tagName === 'INPUT'
                || activeElement.tagName === 'TEXTAREA'
                || activeElement.isContentEditable);

        if (isIgnoredElement) {
            return;
        }

        const key = event.key ? event.key.toLowerCase() : '';
        const hasModifier = event.metaKey || event.ctrlKey;

        if (key === 'escape' && copiedBookingBuffer) {
            clearCopyBuffer(true);
            return;
        }

        if (!hasModifier) {
            return;
        }

        if (!event.shiftKey && !event.altKey && key === 'c') {
            if (!hoveredBookingEvent) {
                return;
            }
            const eventType = hoveredBookingEvent.extendedProps ? hoveredBookingEvent.extendedProps.eventType : 'booking';
            if (eventType !== 'booking') {
                return;
            }
            const seriesId = hoveredBookingEvent.extendedProps ? hoveredBookingEvent.extendedProps.seriesId : null;
            if (seriesId) {
                showResultModal('Копирование невозможно', 'Нельзя копировать бронирования из серии', false);
                event.preventDefault();
                return;
            }
            const startDate = hoveredBookingEvent.start ? new Date(hoveredBookingEvent.start) : null;
            copiedBookingBuffer = {
                bookingId: hoveredBookingEvent.id,
                title: hoveredBookingEvent.title || 'Бронирование',
                startHours: startDate ? startDate.getHours() : 0,
                startMinutes: startDate ? startDate.getMinutes() : 0,
                copiedAt: Date.now()
            };
            showResultModal(
                'Скопировано',
                `Выберите слот и нажмите ${getPasteShortcutLabel()} для вставки`,
                true
            );
            event.preventDefault();
            return;
        }

        if (!event.shiftKey && !event.altKey && key === 'v') {
            if (!copiedBookingBuffer) {
                showResultModal('Копирование не выполнено', `Сначала наведите на бронирование и нажмите ${getCopyShortcutLabel()}`, false);
                event.preventDefault();
                return;
            }
            if (!lastSlotSelection) {
                showResultModal('Нет выбранного слота', `Кликните по свободному времени и затем нажмите ${getPasteShortcutLabel()}`, false);
                event.preventDefault();
                return;
            }
            duplicateCopiedBooking(new Date(lastSlotSelection));
            event.preventDefault();
        }
    }

    /**
     * POST с подтверждением конфликтов: сервер отвечает 409 needs_confirmation со списком
     * конфликтов — спрашиваем пользователя и при согласии повторяем запрос с force=1.
     * Возвращает {ok, data} или {cancelled: true}.
     */
    function postWithConflictConfirm(url, formData, question) {
        const send = () => fetch(url, {
            method: 'POST',
            headers: {'X-CSRFToken': csrftoken, 'X-Requested-With': 'XMLHttpRequest'},
            body: formData
        }).then((response) => response.json()
            .catch(() => ({error: 'Сессия истекла или страница устарела. Обновите страницу и войдите снова.'}))
            .then((data) => ({ok: response.ok, status: response.status, data})));
        return send().then((result) => {
            if (result.status === 409 && result.data && result.data.needs_confirmation) {
                if (!window.confirm(`${result.data.error}\n\n${question}`)) {
                    return {cancelled: true};
                }
                formData.set('force', '1');
                return send();
            }
            return result;
        });
    }

    function duplicateCopiedBooking(targetDate) {
        if (!copyShortcutsEnabled) {
            return;
        }
        if (!copiedBookingBuffer) {
            return;
        }
        if (!(targetDate instanceof Date) || isNaN(targetDate.getTime())) {
            showResultModal('Ошибка', 'Не удалось определить целевую дату для вставки', false);
            return;
        }

        const whenText = targetDate.toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
        if (!window.confirm(`Вставить копию «${copiedBookingBuffer.title}» на ${whenText}?`)) {
            return;
        }
        const formData = new FormData();
        formData.append('booking_id', copiedBookingBuffer.bookingId);
        formData.append('start_datetime', formatDateForInput(targetDate));

        postWithConflictConfirm(duplicateBookingUrl, formData, 'Всё равно создать копию?')
            .then((result) => {
                if (result.cancelled) {
                    return;
                }
                const {ok, data} = result;
                if (ok && data.success) {
                    let message = data.message || 'Бронирование скопировано';
                    if (data.warning) {
                        message += `\n\n⚠️ ${data.warning}`;
                        showResultModal('Готово с предупреждением', message, true);
                    } else {
                        showResultModal('Готово', message, true);
                    }
                    if (calendar) {
                        calendar.refetchEvents();
                    }
                } else {
                    const errorMessage = (data && (data.error || data.message)) || 'Не удалось скопировать бронирование';
                    showResultModal('Ошибка', errorMessage, false);
                }
            })
            .catch((error) => {
                console.error('Error duplicating booking:', error);
                showResultModal('Ошибка', 'Произошла ошибка при копировании бронирования', false);
            });
    }

    function clearCopyBuffer(showMessage) {
        if (!copyShortcutsEnabled) {
            return;
        }
        copiedBookingBuffer = null;
        if (showMessage) {
            showResultModal('Буфер очищен', `Скопируйте бронирование клавишами ${getCopyShortcutLabel()}`, true);
        }
    }

    function getCopyShortcutLabel() {
        return isMacPlatform ? '⌘C' : 'Ctrl+C';
    }

    function getPasteShortcutLabel() {
        return isMacPlatform ? '⌘V' : 'Ctrl+V';
    }

    function switchView(viewType) {
        currentView = viewType;
        if (calendar) {
            calendar.setOption('visibleRange', null);
            calendar.changeView(viewType);
            saveViewState();
            updateViewSwitcherButtons();
            updateCalendarTitle();
        }
    }

    function updateWidthButton() {
        const btn = document.getElementById('toggle-width-btn');
        if (!btn) return;
        const modes = {
            standard: { text: 'Широкий режим', icon: 'bi bi-arrows-expand' },
            wide: { text: 'Полноэкр.', icon: 'bi bi-arrows-fullscreen' },
            fullscreen: { text: 'Стандартный режим', icon: 'bi bi-arrows-collapse' }
        };
        const mode = modes[currentWidthMode] || modes.standard;
        btn.innerHTML = `<i class="${mode.icon}"></i> ${mode.text}`;
    }

    function updateViewSwitcherButtons() {
        const buttons = document.querySelectorAll('[data-view-switch]');
        buttons.forEach(button => {
            const targetView = button.getAttribute('data-view-switch');
            if (targetView === currentView) {
                button.classList.add('active', 'btn-primary');
                button.classList.remove('btn-outline-primary');
            } else {
                button.classList.remove('active', 'btn-primary');
                button.classList.add('btn-outline-primary');
            }
        });
    }

    function attachNavigationControls() {
        const prevBtn = document.getElementById('calendar-prev-btn');
        const nextBtn = document.getElementById('calendar-next-btn');
        const todayBtn = document.getElementById('calendar-today-btn');

        if (prevBtn) {
            prevBtn.addEventListener('click', () => navigateCalendar(-1));
        }

        if (nextBtn) {
            nextBtn.addEventListener('click', () => navigateCalendar(1));
        }

        if (todayBtn) {
            todayBtn.addEventListener('click', () => goToToday());
        }
    }

    function updateCalendarTitle() {
        const titleContainer = document.getElementById('calendar-current-range');
        if (!titleContainer || !calendar || !calendar.view) {
            return;
        }
        titleContainer.textContent = calendar.view.title || '';
    }

    function toggleCalendarWidth() {
        const container = document.getElementById('calendar-page');
        if (!container) return;

        if (currentWidthMode === 'standard') {
            currentWidthMode = 'wide';
        } else if (currentWidthMode === 'wide') {
            currentWidthMode = 'fullscreen';
        } else {
            currentWidthMode = 'standard';
        }

        applyWidthModeClass();
        updateWidthButton();
        saveWidthMode();
        if (calendar) {
            setTimeout(() => calendar.updateSize(), 200);
        }
    }

    function applyWidthModeClass() {
        const container = document.getElementById('calendar-page');
        if (!container) return;

        container.classList.remove('calendar-wide', 'calendar-fullscreen');

        if (currentWidthMode === 'wide') {
            container.classList.add('calendar-wide');
        } else if (currentWidthMode === 'fullscreen') {
            container.classList.add('calendar-fullscreen');
        }
    }

    function saveWidthMode() {
        try {
            localStorage.setItem(WIDTH_MODE_STORAGE_KEY, currentWidthMode);
        } catch (e) {
            console.warn('Unable to save width mode preference', e);
        }
    }

    function restoreWidthMode() {
        try {
            const savedMode = localStorage.getItem(WIDTH_MODE_STORAGE_KEY);
            if (savedMode && ['standard', 'wide', 'fullscreen'].includes(savedMode)) {
                currentWidthMode = savedMode;
            }
        } catch (e) {
            console.warn('Unable to read width mode preference', e);
        }
    }

    function toggleQuickRecurrenceSettings(forceEnabled) {
        if (!quickRecurrenceSettings || !quickRecurrenceToggle) return;
        const enabled = typeof forceEnabled === 'boolean' ? forceEnabled : quickRecurrenceToggle.checked;
        quickRecurrenceSettings.classList.toggle('d-none', !enabled);
        if (!enabled) {
            if (quickRecurrenceExcludedDisplay) quickRecurrenceExcludedDisplay.value = '';
            if (quickRecurrenceExcludedHidden) quickRecurrenceExcludedHidden.value = '';
        }
    }

    function updateQuickRecurrenceIntervalLabel() {
        if (!quickRecurrenceIntervalLabel || !quickRecurrenceFrequency) return;
        const freq = quickRecurrenceFrequency.value;
        let suffix = 'дней';
        switch (freq) {
            case 'weekly':
                suffix = 'недель';
                break;
            case 'monthly':
                suffix = 'месяцев';
                break;
            case 'yearly':
                suffix = 'лет';
                break;
        }
        quickRecurrenceIntervalLabel.textContent = suffix;
    }

    function updateQuickRecurrenceFrequencyState() {
        updateQuickRecurrenceIntervalLabel();
        if (!quickRecurrenceWeekdaysBlock) return;
        if (quickRecurrenceFrequency && quickRecurrenceFrequency.value === 'weekly') {
            quickRecurrenceWeekdaysBlock.classList.remove('d-none');
        } else {
            quickRecurrenceWeekdaysBlock.classList.add('d-none');
        }
    }

    function updateQuickRecurrenceEndState() {
        if (!quickRecurrenceEndType) return;
        const type = quickRecurrenceEndType.value || 'count';
        if (quickRecurrenceCountField) {
            quickRecurrenceCountField.classList.toggle('d-none', type !== 'count');
        }
        if (quickRecurrenceUntilField) {
            quickRecurrenceUntilField.classList.toggle('d-none', type !== 'until');
        }
    }

    function syncQuickExcludedDates() {
        if (!quickRecurrenceExcludedHidden || !quickRecurrenceExcludedDisplay) return;
        const raw = quickRecurrenceExcludedDisplay.value.trim();
        if (!raw) {
            quickRecurrenceExcludedHidden.value = '';
            return;
        }
        const parts = raw.split(',').map((item) => item.trim()).filter(Boolean);
        const isoDates = [];
        parts.forEach((item) => {
            if (!item) return;
            const normalized = item.replace(/\//g, '.');
            const isoMatch = normalized.match(/^(\d{4})-(\d{2})-(\d{2})$/);
            if (isoMatch) {
                isoDates.push(`${isoMatch[1]}-${isoMatch[2]}-${isoMatch[3]}`);
                return;
            }
            const match = normalized.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/);
            if (match) {
                const day = match[1].padStart(2, '0');
                const month = match[2].padStart(2, '0');
                const year = match[3];
                isoDates.push(`${year}-${month}-${day}`);
            }
        });
        quickRecurrenceExcludedHidden.value = isoDates.length ? JSON.stringify(isoDates) : '';
    }

    function resetQuickRecurrenceControls() {
        if (!quickRecurrenceToggle) return;
        quickRecurrenceToggle.checked = false;
        toggleQuickRecurrenceSettings(false);
        if (quickRecurrenceFrequency && quickRecurrenceFrequency.options.length) {
            quickRecurrenceFrequency.value = quickRecurrenceFrequency.options[0].value;
        }
        if (quickRecurrenceOccurrences) {
            quickRecurrenceOccurrences.value = 2;
        }
        if (quickRecurrenceEndType) {
            quickRecurrenceEndType.value = 'count';
        }
        if (quickRecurrenceWeekdaysBlock) {
            quickRecurrenceWeekdaysBlock.querySelectorAll('input[type=\"checkbox\"]').forEach((checkbox) => {
                checkbox.checked = false;
            });
        }
        if (quickRecurrenceExcludedDisplay) quickRecurrenceExcludedDisplay.value = '';
        if (quickRecurrenceExcludedHidden) quickRecurrenceExcludedHidden.value = '';
        updateQuickRecurrenceFrequencyState();
        updateQuickRecurrenceEndState();
    }

    if (quickRecurrenceToggle) {
        quickRecurrenceToggle.addEventListener('change', function() {
            toggleQuickRecurrenceSettings();
        });
    }

    if (quickRecurrenceFrequency) {
        quickRecurrenceFrequency.addEventListener('change', function() {
            updateQuickRecurrenceFrequencyState();
        });
    }

    if (quickRecurrenceEndType) {
        quickRecurrenceEndType.addEventListener('change', function() {
            updateQuickRecurrenceEndState();
        });
    }

    if (quickRecurrenceExcludedDisplay) {
        quickRecurrenceExcludedDisplay.addEventListener('blur', syncQuickExcludedDates);
    }

    toggleQuickRecurrenceSettings(quickRecurrenceToggle ? quickRecurrenceToggle.checked : false);
    updateQuickRecurrenceFrequencyState();
    updateQuickRecurrenceEndState();

    function openBookingEditModal(bookingId) {
        if (!bookingEditModalEl || !bookingEditModalBody) {
            window.location.href = `/booking/${bookingId}/`;
            return;
        }

        if (!bookingEditModal) {
            bookingEditModal = new bootstrap.Modal(bookingEditModalEl);
        }

        bookingEditModalBody.innerHTML = `
            <div class="text-center py-5">
                <div class="spinner-border text-primary" role="status">
                    <span class="visually-hidden">Загрузка...</span>
                </div>
                <p class="mt-3 text-muted">Загружаем данные бронирования…</p>
            </div>
        `;

        bookingEditModal.show();

        fetch(`/booking/${bookingId}/?modal=1`, {
            headers: {
                'X-Requested-With': 'XMLHttpRequest'
            }
        })
            .then(response => {
                if (!response.ok) {
                    throw new Error('Network response was not ok');
                }
                return response.json();
            })
            .then(data => {
                if (!data || !data.success) {
                    throw new Error(data && data.error ? data.error : 'Ошибка загрузки бронирования');
                }
                bookingEditModalBody.innerHTML = data.html;
                initBookingEditForm(bookingEditModalBody, {
                    onInit(form) {
                        form.dataset.ajax = 'true';
                        form.addEventListener('submit', handleBookingModalSubmit);
                    }
                });
            })
            .catch(error => {
                console.error('Error loading booking form:', error);
                bookingEditModalBody.innerHTML = `
                    <div class="alert alert-danger mb-0">
                        <i class="bi bi-exclamation-triangle"></i> Не удалось загрузить форму. <a href="/booking/${bookingId}/" class="alert-link">Открыть на отдельной странице</a>.
                    </div>
                `;
            });
    }

    function handleBookingModalSubmit(event) {
        event.preventDefault();
        const form = event.target;
        if (!form) return;

        if (form.dataset.submitting === 'true') {
            return;
        }
        form.dataset.submitting = 'true';

        const submitButton = form.querySelector('button[type="submit"]');
        let originalButtonHTML = '';
        if (submitButton) {
            originalButtonHTML = submitButton.innerHTML;
            submitButton.disabled = true;
            submitButton.innerHTML = '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span> Сохранение...';
        }

        const formData = new FormData(form);
        const actionUrl = form.getAttribute('action') || `/booking/${form.dataset.bookingId}/`;

        fetch(actionUrl, {
            method: 'POST',
            headers: {
                'X-Requested-With': 'XMLHttpRequest'
            },
            body: formData
        })
            .then(response => response.json().catch(() => {
                // Сервер ответил не JSON (например, 500 HTML-страницей).
                throw new Error('Ошибка при сохранении бронирования');
            }))
            .then(data => {
                if (data.success) {
                    // Обновляем логи если форма еще открыта
                    const logsBody = bookingEditModalBody.querySelector('[data-role="booking-logs-body"]');
                    if (logsBody) {
                        const refreshBtn = bookingEditModalBody.querySelector('[data-role="refresh-logs"]');
                        if (refreshBtn) {
                            refreshBtn.click();
                        }
                    }
                    
                    bookingEditModal.hide();
                    calendar.refetchEvents();
                    // Показываем предупреждение если есть конфликты
                    let message = data.message || 'Бронирование успешно обновлено';
                    if (data.warning) {
                        message += `\n\n⚠️ Внимание: ${data.warning}`;
                        showResultModal('Успех с предупреждением', message, true);
                    } else {
                        showResultModal('Успех', message, true);
                    }
                } else {
                    if (data.html) {
                        bookingEditModalBody.innerHTML = data.html;
                        initBookingEditForm(bookingEditModalBody, {
                            onInit(newForm) {
                                newForm.dataset.ajax = 'true';
                                newForm.addEventListener('submit', handleBookingModalSubmit);
                            }
                        });
                    }
                    if (data.error) {
                        showResultModal('Ошибка', data.error, false);
                    }
                }
            })
            .catch(error => {
                console.error('Error submitting booking form:', error);
                const message = error && error.error ? error.error : (error && error.message ? error.message : 'Не удалось сохранить изменения. Попробуйте позже.');
                showResultModal('Ошибка', message, false);
            })
            .finally(() => {
                if (submitButton && submitButton.isConnected) {
                    submitButton.disabled = false;
                    submitButton.innerHTML = originalButtonHTML;
                }
                form.dataset.submitting = 'false';
            });
    }

    function openSlotModal(date, dateStr, activeTab) {
        activeTab = activeTab || 'booking';
        const staleError = document.getElementById('quickBookingError');
        if (staleError) {
            staleError.classList.add('d-none');
            staleError.textContent = '';
        }
        const localDate = new Date(date);
        const isMonthView = calendar && calendar.view && calendar.view.type === 'dayGridMonth';

        let formattedDate;
        if (isMonthView) {
            formattedDate = localDate.toLocaleDateString('ru-RU', {
                weekday: 'long',
                year: 'numeric',
                month: 'long',
                day: 'numeric'
            });
        } else {
            formattedDate = localDate.toLocaleString('ru-RU', {
                weekday: 'short',
                year: 'numeric',
                month: 'long',
                day: 'numeric',
                hour: '2-digit',
                minute: '2-digit'
            });
        }

        const titleEl = document.getElementById('slotModalTitle');
        if (titleEl) {
            titleEl.textContent = canManageNotes ? 'Создать запись' : 'Создать бронирование';
        }

        const selectedDateTimeEl = document.getElementById('selectedDateTime');
        if (selectedDateTimeEl) selectedDateTimeEl.textContent = formattedDate;

        const year = localDate.getFullYear();
        const month = String(localDate.getMonth() + 1).padStart(2, '0');
        const day = String(localDate.getDate()).padStart(2, '0');
        const hours = String(localDate.getHours()).padStart(2, '0');
        const minutes = String(localDate.getMinutes()).padStart(2, '0');
        const localDateTime = year + '-' + month + '-' + day + 'T' + hours + ':' + minutes;

        const startDatetimeEl = document.getElementById('start_datetime');
        if (startDatetimeEl) startDatetimeEl.value = localDateTime;

        // В виде «Месяц» время не выбрано кликом — показываем поле времени.
        const timeRow = document.getElementById('quickTimeRow');
        const timeInput = document.getElementById('quick_time');
        if (timeRow && timeInput) {
            timeRow.classList.toggle('d-none', !isMonthView);
            timeInput.value = hours + ':' + minutes;
            timeInput.oninput = () => {
                if (startDatetimeEl && timeInput.value) {
                    startDatetimeEl.value = year + '-' + month + '-' + day + 'T' + timeInput.value;
                }
            };
        }

        const quickForm = document.getElementById('quickBookingForm');
        if (quickForm) {
            quickForm.reset();
            if (startDatetimeEl) startDatetimeEl.value = localDateTime;
        }
        const specialistEl = document.getElementById('specialist');
        if (specialistEl) specialistEl.innerHTML = '<option value="">Сначала выберите услугу</option>';
        const cabinetEl = document.getElementById('cabinet');
        if (cabinetEl) cabinetEl.innerHTML = '<option value="">Сначала выберите услугу, специалиста и время</option>';
        resetQuickRecurrenceControls();

        if (canManageNotes) {
            const tabNoteBtn = document.getElementById('slot-tab-note-btn');
            const tabBookingBtn = document.getElementById('slot-tab-booking-btn');
            if (activeTab === 'note' && tabNoteBtn) {
                bootstrap.Tab.getOrCreateInstance(tabNoteBtn).show();
            } else if (tabBookingBtn) {
                bootstrap.Tab.getOrCreateInstance(tabBookingBtn).show();
            }
            setNoteFormDatetime(localDate);
        }

        if (!quickBookingModal) {
            quickBookingModal = new bootstrap.Modal(document.getElementById('quickBookingModal'));
        }
        quickBookingModal.show();

        const modalElement = document.getElementById('quickBookingModal');
        if (modalElement) {
            const handleModalShown = function() {
                setTimeout(function() {
                    const serviceVariantId = document.getElementById('service_variant') && document.getElementById('service_variant').value;
                    const specialistId = document.getElementById('specialist') && document.getElementById('specialist').value;
                    const startDatetime = document.getElementById('start_datetime') && document.getElementById('start_datetime').value;
                    if (serviceVariantId && specialistId && startDatetime && typeof loadAvailableCabinets === 'function') {
                        loadAvailableCabinets();
                    }
                    const guestNameInput = document.getElementById('guest_name');
                    if (guestNameInput && window.GuestAutocomplete && window.GuestAutocomplete.init) {
                        if (guestNameInput._autocompleteInstance) {
                            try { guestNameInput._autocompleteInstance.destroy(); } catch (e) {}
                        }
                        try {
                            guestNameInput._autocompleteInstance = window.GuestAutocomplete.init(guestNameInput, { minLength: 2, delay: 300, limit: 10 });
                        } catch (e) { console.error('Error initializing autocomplete:', e); }
                    }
                }, 100);
            };
            modalElement.addEventListener('shown.bs.modal', handleModalShown, { once: true });
        }
    }

    function setNoteFormDatetime(startDate) {
        const start = startDate instanceof Date ? new Date(startDate.getTime()) : new Date();
        start.setSeconds(0, 0);
        const end = new Date(start.getTime() + 2 * 60 * 60 * 1000);
        const modal = document.getElementById('quickBookingModal');
        if (!modal) return;
        const startInput = modal.querySelector('input[name="start_time"]');
        const endInput = modal.querySelector('input[name="end_time"]');
        if (noteCreateStartPicker) {
            noteCreateStartPicker.setDate(start, false);
            if (noteCreateEndPicker) {
                noteCreateEndPicker.set('minDate', start);
                noteCreateEndPicker.setDate(end, false);
            }
        } else if (startInput && endInput) {
            startInput.value = formatDateForInput(start);
            endInput.value = formatDateForInput(end);
        }
    }

    function openQuickBookingModal(date, dateStr) {
        openSlotModal(date, dateStr, 'booking');
    }

    function initQuickBookingModal() {
        const modalElement = document.getElementById('quickBookingModal');
        if (!modalElement) return;

        quickBookingModal = new bootstrap.Modal(modalElement);
        resetQuickRecurrenceControls();

        const cancelButton = modalElement.querySelector('[data-action="quick-booking-cancel"]');
        if (cancelButton) {
            cancelButton.addEventListener('click', function() {
                hideQuickBookingModal();
            });
        }
        
        // Инициализируем автодополнение при открытии модального окна
        modalElement.addEventListener('shown.bs.modal', function() {
            // Небольшая задержка для полной инициализации модального окна
            setTimeout(function() {
                const guestNameInput = modalElement.querySelector('#guest_name');
                if (guestNameInput) {
                    // Проверяем доступность GuestAutocomplete
                    if (typeof window.GuestAutocomplete !== 'undefined' && window.GuestAutocomplete && window.GuestAutocomplete.init) {
                        // Удаляем предыдущую инициализацию, если есть
                        if (guestNameInput._autocompleteInstance) {
                            try {
                                if (typeof guestNameInput._autocompleteInstance.destroy === 'function') {
                                    guestNameInput._autocompleteInstance.destroy();
                                }
                            } catch (e) {
                                console.warn('Error destroying autocomplete:', e);
                            }
                        }
                        try {
                            guestNameInput._autocompleteInstance = window.GuestAutocomplete.init(guestNameInput, {
                                minLength: 2,
                                delay: 300,
                                limit: 10
                            });
                        } catch (e) {
                            console.error('Error initializing autocomplete in modal:', e);
                        }
                    } else {
                        // Пробуем еще раз через небольшую задержку
                        setTimeout(function() {
                            if (typeof window.GuestAutocomplete !== 'undefined' && window.GuestAutocomplete && window.GuestAutocomplete.init) {
                                try {
                                    guestNameInput._autocompleteInstance = window.GuestAutocomplete.init(guestNameInput, {
                                        minLength: 2,
                                        delay: 300,
                                        limit: 10
                                    });
                                } catch (e) {
                                    console.error('Error initializing autocomplete in modal (retry):', e);
                                }
                            }
                        }, 500);
                    }
                }
            }, 200);
        });
    }

    function hideQuickBookingModal() {
        if (quickBookingModal) {
            quickBookingModal.hide();
            return;
        }

        const modalElement = document.getElementById('quickBookingModal');
        if (!modalElement) return;
        const instance = bootstrap.Modal.getInstance(modalElement);
        if (instance) {
            instance.hide();
        }
    }

    function initCabinetClosureModals() {
        if (!canManageClosures) {
            return;
        }
        // Поля ищем внутри формы закрытия: у формы заметки те же id (id_start_time/id_end_time).
        const startInput = closureFormEl ? closureFormEl.querySelector('[name="start_time"]') : null;
        const endInput = closureFormEl ? closureFormEl.querySelector('[name="end_time"]') : null;
        if (closureModalEl) {
            cabinetClosureModal = new bootstrap.Modal(closureModalEl);
            closureModalEl.addEventListener('hidden.bs.modal', () => {
                if (closureFormEl) {
                    closureFormEl.reset();
                }
                clearClosureErrors();
            });
        }
        if (closureFormEl) {
            closureFormEl.addEventListener('submit', handleCabinetClosureSubmit);
        }
        if (closureDeleteModalEl) {
            closureDeleteModal = new bootstrap.Modal(closureDeleteModalEl);
        }
        if (confirmClosureDeleteBtn) {
            confirmClosureDeleteBtn.addEventListener('click', handleClosureDelete);
        }
        if (window.flatpickr) {
            const localeConfig = window.flatpickr.l10ns && window.flatpickr.l10ns.ru ? window.flatpickr.l10ns.ru : 'ru';
            const baseOptions = {
                enableTime: true,
                time_24hr: true,
                dateFormat: 'Y-m-d\\TH:i',
                altInput: true,
                altFormat: 'd.m.Y, H:i',
                allowInput: true,
                minuteIncrement: 5,
                locale: localeConfig
            };
            if (startInput) {
                if (startInput._flatpickr) {
                    startInput._flatpickr.destroy();
                }
                closureStartPicker = window.flatpickr(startInput, Object.assign({}, baseOptions, {
                    onChange: function(selectedDates) {
                        if (!closureEndPicker || !selectedDates.length) {
                            return;
                        }
                        const startDate = selectedDates[0];
                        closureEndPicker.set('minDate', startDate);
                        const currentEnd = closureEndPicker.selectedDates[0];
                        if (!currentEnd || currentEnd <= startDate) {
                            const defaultEnd = new Date(startDate.getTime() + 60 * 60 * 1000);
                            closureEndPicker.setDate(defaultEnd, false);
                        }
                    }
                }));
            }
            if (endInput) {
                if (endInput._flatpickr) {
                    endInput._flatpickr.destroy();
                }
                closureEndPicker = window.flatpickr(endInput, Object.assign({}, baseOptions));
            }
            if (closureStartPicker && closureEndPicker) {
                const selectedStart = closureStartPicker.selectedDates[0];
                if (selectedStart) {
                    closureEndPicker.set('minDate', selectedStart);
                }
            }
        }
    }

    function clearClosureErrors() {
        const errorBlocks = document.querySelectorAll('[data-role^="closure-error-"]');
        errorBlocks.forEach((block) => {
            block.classList.add('d-none');
            block.textContent = '';
        });
    }

    function showClosureErrors(errors) {
        clearClosureErrors();
        if (!errors) return;

        const nonFieldBlock = document.querySelector('[data-role="closure-error-non-field"]');
        const errorMessages = [];
        Object.entries(errors).forEach(([field, messages]) => {
            const messageText = Array.isArray(messages) ? messages.join(' ') : messages;
            if (field === '__all__' && nonFieldBlock) {
                nonFieldBlock.textContent = messageText;
                nonFieldBlock.classList.remove('d-none');
            } else {
                const block = document.querySelector(`[data-role="closure-error-${field}"]`);
                if (block) {
                    block.textContent = messageText;
                    block.classList.remove('d-none');
                } else {
                    errorMessages.push(messageText);
                }
            }
        });
        if (nonFieldBlock && errorMessages.length) {
            nonFieldBlock.textContent = errorMessages.join(' ');
            nonFieldBlock.classList.remove('d-none');
        }
    }

    function formatDateForInput(date) {
        const pad = (value) => value.toString().padStart(2, '0');
        const year = date.getFullYear();
        const month = pad(date.getMonth() + 1);
        const day = pad(date.getDate());
        const hours = pad(date.getHours());
        const minutes = pad(date.getMinutes());
        return `${year}-${month}-${day}T${hours}:${minutes}`;
    }

    function openCabinetClosureModal(date) {
        if (!canManageClosures || !cabinetClosureModal || !closureFormEl) {
            return;
        }
        clearClosureErrors();
        closureFormEl.reset();

        const startInput = closureFormEl.querySelector('[name="start_time"]');
        const endInput = closureFormEl.querySelector('[name="end_time"]');

        const baseDate = date instanceof Date ? new Date(date) : new Date();
        const startDate = new Date(baseDate);
        startDate.setSeconds(0, 0);

        const endDate = new Date(startDate);
        endDate.setHours(endDate.getHours() + 1);

        if (closureStartPicker) {
            closureStartPicker.setDate(startDate, false);
            if (closureEndPicker) {
                closureEndPicker.set('minDate', startDate);
            }
        } else if (startInput) {
            startInput.value = formatDateForInput(startDate);
        }
        if (closureEndPicker) {
            closureEndPicker.setDate(endDate, false);
        } else if (endInput) {
            endInput.value = formatDateForInput(endDate);
        }

        cabinetClosureModal.show();
    }

    function handleCabinetClosureSubmit(event) {
        event.preventDefault();
        if (!closureFormEl) return;

        const submitButton = closureFormEl.querySelector('button[type="submit"]');
        if (submitButton) {
            submitButton.disabled = true;
            submitButton.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Сохранение...';
        }

        const formData = new FormData(closureFormEl);
        fetch(closureCreateUrl, {
            method: 'POST',
            headers: {
                'X-CSRFToken': csrftoken
            },
            body: formData
        })
            .then((response) => response.json().then((data) => ({ ok: response.ok, data })))
            .then(({ ok, data }) => {
                if (ok && data.success) {
                    if (cabinetClosureModal) {
                        cabinetClosureModal.hide();
                    }
                    showResultModal('Успех', data.message || 'Закрытие кабинета создано', true);
                    if (calendar) {
                        calendar.refetchEvents();
                    }
                } else {
                    showClosureErrors(data.errors);
                    const message = data.errors ? Object.values(data.errors).flat().join(' ') : (data.error || 'Не удалось создать закрытие');
                    showResultModal('Ошибка', message, false);
                }
            })
            .catch((error) => {
                console.error('Error creating cabinet closure:', error);
                showResultModal('Ошибка', 'Произошла ошибка при создании закрытия кабинета', false);
            })
            .finally(() => {
                if (submitButton) {
                    submitButton.disabled = false;
                    submitButton.innerHTML = '<i class="bi bi-door-closed-fill"></i> Закрыть';
                }
            });
    }

    function promptClosureDelete(event) {
        if (!canManageClosures || !closureDeleteModal || !event) {
            return;
        }
        pendingClosureDeleteId = event.id;

        if (closureDeleteCabinetNameEl) {
            closureDeleteCabinetNameEl.textContent = event.extendedProps.cabinet || '';
        }
        if (closureDeletePeriodEl) {
            const start = new Date(event.start);
            const end = new Date(event.end);
            const formatter = new Intl.DateTimeFormat('ru-RU', {
                day: '2-digit',
                month: 'long',
                hour: '2-digit',
                minute: '2-digit'
            });
            closureDeletePeriodEl.textContent = `${formatter.format(start)} — ${formatter.format(end)}`;
        }

        closureDeleteModal.show();
    }

    function handleClosureDelete() {
        if (!pendingClosureDeleteId) {
            return;
        }
        const deleteUrl = `${closureDeleteBaseUrl}${pendingClosureDeleteId}/delete/`;
        confirmClosureDeleteBtn.disabled = true;
        confirmClosureDeleteBtn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Удаление...';

        fetch(deleteUrl, {
            method: 'POST',
            headers: {
                'X-CSRFToken': csrftoken
            }
        })
            .then((response) => response.json().then((data) => ({ ok: response.ok, data })))
            .then(({ ok, data }) => {
                if (ok && data.success) {
                    closureDeleteModal.hide();
                    showResultModal('Успех', data.message || 'Закрытие кабинета удалено', true);
                    if (calendar) {
                        calendar.refetchEvents();
                    }
                } else {
                    const message = data.error || 'Не удалось удалить закрытие кабинета';
                    showResultModal('Ошибка', message, false);
                }
            })
            .catch((error) => {
                console.error('Error deleting cabinet closure:', error);
                showResultModal('Ошибка', 'Произошла ошибка при удалении закрытия кабинета', false);
            })
            .finally(() => {
                confirmClosureDeleteBtn.disabled = false;
                confirmClosureDeleteBtn.innerHTML = '<i class="bi bi-trash"></i> Удалить';
                pendingClosureDeleteId = null;
            });
    }

    function getNoteEditUrl(noteId) {
        return noteEditUrlTemplate.replace(/\/0\//, '/' + noteId + '/');
    }
    function getNoteDeleteUrl(noteId) {
        return noteDeleteUrlTemplate.replace(/\/0\//, '/' + noteId + '/');
    }

    function initCalendarNoteModals() {
        const editModalEl = document.getElementById('calendarNoteEditModal');
        const deleteModalEl = document.getElementById('calendarNoteDeleteModal');
        const createFormEl = document.getElementById('calendarNoteCreateForm');
        const editFormEl = document.getElementById('calendarNoteEditForm');
        const editBodyEl = document.getElementById('calendarNoteEditModalBody');
        const noteDeleteBtn = document.getElementById('calendarNoteDeleteBtn');
        const confirmNoteDeleteBtn = document.getElementById('confirmNoteDeleteBtn');

        if (editModalEl) {
            calendarNoteEditModal = new bootstrap.Modal(editModalEl);
        }
        if (deleteModalEl) {
            calendarNoteDeleteModal = new bootstrap.Modal(deleteModalEl);
        }

        if (createFormEl) {
            createFormEl.addEventListener('submit', handleCalendarNoteCreateSubmit);
        }
        if (editFormEl) {
            editFormEl.addEventListener('submit', function(e) {
                e.preventDefault();
                if (currentEditNoteId != null) {
                    handleCalendarNoteEditSubmit(e, currentEditNoteId);
                }
            });
        }
        if (noteDeleteBtn) {
            noteDeleteBtn.addEventListener('click', function() {
                if (currentEditNoteId != null) {
                    pendingNoteDeleteId = currentEditNoteId;
                    calendarNoteEditModal.hide();
                    if (calendarNoteDeleteModal) {
                        calendarNoteDeleteModal.show();
                    }
                }
            });
        }
        if (confirmNoteDeleteBtn) {
            confirmNoteDeleteBtn.addEventListener('click', handleCalendarNoteDelete);
        }

        const slotModal = document.getElementById('quickBookingModal');
        const createStartInput = slotModal ? slotModal.querySelector('input[name="start_time"]') : null;
        const createEndInput = slotModal ? slotModal.querySelector('input[name="end_time"]') : null;
        if (createStartInput && createEndInput && window.flatpickr) {
            const baseOptions = { enableTime: true, time_24hr: true, locale: 'ru', dateFormat: 'Y-m-d\\TH:i' };
            noteCreateStartPicker = window.flatpickr(createStartInput, Object.assign({}, baseOptions, {
                onChange: function(selectedDates) {
                    if (!noteCreateEndPicker || !selectedDates.length) return;
                    const startDate = selectedDates[0];
                    noteCreateEndPicker.set('minDate', startDate);
                    const currentEnd = noteCreateEndPicker.selectedDates[0];
                    if (!currentEnd || currentEnd <= startDate) {
                        const defaultEnd = new Date(startDate.getTime() + 2 * 60 * 60 * 1000);
                        noteCreateEndPicker.setDate(defaultEnd, false);
                    }
                }
            }));
            noteCreateEndPicker = window.flatpickr(createEndInput, Object.assign({}, baseOptions));
        }
    }

    function openCalendarNoteCreateModal(optionalDate) {
        if (!canManageNotes) return;
        const formEl = document.getElementById('calendarNoteCreateForm');
        if (formEl) formEl.reset();
        const dateToUse = optionalDate instanceof Date ? optionalDate : new Date();
        if (!quickBookingModal) {
            quickBookingModal = new bootstrap.Modal(document.getElementById('quickBookingModal'));
        }
        const titleEl = document.getElementById('slotModalTitle');
        if (titleEl) titleEl.textContent = canManageNotes ? 'Создать запись' : 'Создать бронирование';
        const tabNoteBtn = document.getElementById('slot-tab-note-btn');
        if (tabNoteBtn) bootstrap.Tab.getOrCreateInstance(tabNoteBtn).show();
        setNoteFormDatetime(dateToUse);
        quickBookingModal.show();
    }

    function openCalendarNoteEditModal(noteId) {
        if (!canManageNotes || !calendarNoteEditModal || !noteId) return;
        currentEditNoteId = noteId;
        const editBodyEl = document.getElementById('calendarNoteEditModalBody');
        if (!editBodyEl) return;
        editBodyEl.innerHTML = '<div class="text-center py-4 text-muted">Загрузка…</div>';
        calendarNoteEditModal.show();

        const url = getNoteEditUrl(noteId);
        fetch(url, { headers: { 'Accept': 'application/json' } })
            .then(function(response) { return response.json(); })
            .then(function(data) {
                if (data.html) {
                    editBodyEl.innerHTML = data.html;
                    const startInput = editBodyEl.querySelector('input[name="start_time"]');
                    const endInput = editBodyEl.querySelector('input[name="end_time"]');
                    if (startInput && endInput && window.flatpickr) {
                        const baseOptions = { enableTime: true, time_24hr: true, locale: 'ru', dateFormat: 'Y-m-d\\TH:i' };
                        window.flatpickr(startInput, Object.assign({}, baseOptions, {
                            onChange: function(selectedDates) {
                                if (!selectedDates.length || !endInput._flatpickr) return;
                                endInput._flatpickr.set('minDate', selectedDates[0]);
                            }
                        }));
                        window.flatpickr(endInput, baseOptions);
                    }
                }
            })
            .catch(function(err) {
                console.error('Error loading note form:', err);
                editBodyEl.innerHTML = '<p class="text-danger">Не удалось загрузить форму</p>';
            });
    }

    function handleCalendarNoteCreateSubmit(event) {
        event.preventDefault();
        const formEl = document.getElementById('calendarNoteCreateForm');
        if (!formEl || !noteCreateUrl) return;
        const submitBtn = formEl.querySelector('button[type="submit"]');
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Создание...';
        }
        const formData = new FormData(formEl);
        fetch(noteCreateUrl, {
            method: 'POST',
            headers: { 'X-CSRFToken': csrftoken },
            body: formData
        })
            .then(function(response) { return response.json().then(function(data) { return { ok: response.ok, data: data }; }); })
            .then(function(result) {
                if (result.ok && result.data.success) {
                    if (quickBookingModal) quickBookingModal.hide();
                    showResultModal('Успех', result.data.message || 'Заметка создана', true);
                    if (calendar) {
                        setTimeout(function() { calendar.refetchEvents(); }, 150);
                    }
                } else {
                    showResultModal('Ошибка', result.data.errors ? Object.values(result.data.errors).flat().join(' ') : 'Не удалось создать заметку', false);
                }
            })
            .catch(function(err) {
                console.error('Error creating note:', err);
                showResultModal('Ошибка', 'Произошла ошибка при создании заметки', false);
            })
            .finally(function() {
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.innerHTML = '<i class="bi bi-check-circle"></i> Создать';
                }
            });
    }

    function handleCalendarNoteEditSubmit(event, noteId) {
        event.preventDefault();
        const formEl = document.getElementById('calendarNoteEditForm');
        if (!formEl || noteId == null) return;
        const submitBtn = formEl.querySelector('button[type="submit"]');
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Сохранение...';
        }
        const formData = new FormData(formEl);
        const url = getNoteEditUrl(noteId);
        fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': csrftoken },
            body: formData
        })
            .then(function(response) { return response.json().then(function(data) { return { ok: response.ok, data: data }; }); })
            .then(function(result) {
                if (result.ok && result.data.success) {
                    calendarNoteEditModal.hide();
                    currentEditNoteId = null;
                    showResultModal('Успех', result.data.message || 'Заметка сохранена', true);
                    if (calendar) calendar.refetchEvents();
                } else {
                    showResultModal('Ошибка', result.data.errors ? Object.values(result.data.errors).flat().join(' ') : 'Не удалось сохранить', false);
                }
            })
            .catch(function(err) {
                console.error('Error saving note:', err);
                showResultModal('Ошибка', 'Произошла ошибка при сохранении заметки', false);
            })
            .finally(function() {
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.innerHTML = '<i class="bi bi-check-circle"></i> Сохранить';
                }
            });
    }

    function handleCalendarNoteDelete() {
        if (pendingNoteDeleteId == null) return;
        const url = getNoteDeleteUrl(pendingNoteDeleteId);
        const btn = document.getElementById('confirmNoteDeleteBtn');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Удаление...';
        }
        fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': csrftoken }
        })
            .then(function(response) { return response.json().then(function(data) { return { ok: response.ok, data: data }; }); })
            .then(function(result) {
                if (result.ok && result.data.success) {
                    calendarNoteDeleteModal.hide();
                    currentEditNoteId = null;
                    pendingNoteDeleteId = null;
                    showResultModal('Успех', result.data.message || 'Заметка удалена', true);
                    if (calendar) calendar.refetchEvents();
                } else {
                    showResultModal('Ошибка', result.data.error || 'Не удалось удалить заметку', false);
                }
            })
            .catch(function(err) {
                console.error('Error deleting note:', err);
                showResultModal('Ошибка', 'Произошла ошибка при удалении заметки', false);
            })
            .finally(function() {
                if (btn) {
                    btn.disabled = false;
                    btn.innerHTML = '<i class="bi bi-trash"></i> Удалить';
                }
                pendingNoteDeleteId = null;
            });
    }

    function handleEventDrop(info) {
        const event = info.event;
        const eventType = event.extendedProps && event.extendedProps.eventType;
        if (eventType === 'technical_note' || eventType === 'closure') {
            info.revert();
            return;
        }

        // Откатываем событие на случай ошибки
        const revert = info.revert;
        const newStart = event.start;
        const bookingId = event.id;

        // Форматируем дату в локальное время (YYYY-MM-DDTHH:MM)
        // FullCalendar работает с локальным временем, поэтому просто форматируем
        const year = newStart.getFullYear();
        const month = String(newStart.getMonth() + 1).padStart(2, '0');
        const day = String(newStart.getDate()).padStart(2, '0');
        const hours = String(newStart.getHours()).padStart(2, '0');
        const minutes = String(newStart.getMinutes()).padStart(2, '0');
        const startDatetime = `${year}-${month}-${day}T${hours}:${minutes}`;

        // Отправляем AJAX запрос
        const formData = new FormData();
        formData.append('booking_id', bookingId);
        formData.append('start_datetime', startDatetime);

        postWithConflictConfirm('/booking/update-time/', formData, 'Всё равно перенести?')
        .then((result) => {
            if (result.cancelled) {
                revert();
                return;
            }
            const data = result.data || {};
            if (!data.success) {
                showResultModal('Ошибка', data.error || 'Не удалось изменить время', false);
                revert();
                calendar.refetchEvents();
                return;
            }
            let message = data.message || 'Время бронирования изменено';
            if (data.warning) {
                message += `\n\n⚠️ ${data.warning}`;
                showResultModal('Успех с предупреждением', message, true);
            } else {
                showResultModal('Успех', message, true);
            }
        })
        .catch(error => {
            console.error('Error updating booking time:', error);
            showResultModal('Ошибка', 'Произошла ошибка при изменении времени', false);
            revert();
            calendar.refetchEvents();
        });
    }

    function saveViewState() {
        if (!calendar) return;
        try {
            currentView = calendar.view.type;
            const currentMoment = calendar.getDate();
            currentDate = currentMoment;
            localStorage.setItem(VIEW_STORAGE_KEY, currentView);
            // Дату помним только в рамках вкладки: новый день начинается с «сегодня».
            sessionStorage.setItem(DATE_STORAGE_KEY, currentMoment.toISOString());
        } catch (e) {
            console.warn('Unable to persist calendar view state', e);
        }
    }

    function restoreViewState() {
        try {
            const savedView = localStorage.getItem(VIEW_STORAGE_KEY);
            const allowedViews = ['dayGridMonth', 'timeGridWeek', 'timeGridDay', 'timeGridThreeDay'];
            if (savedView && allowedViews.includes(savedView)) {
                currentView = savedView;
            }
            localStorage.removeItem(DATE_STORAGE_KEY);
            const savedDate = sessionStorage.getItem(DATE_STORAGE_KEY);
            if (savedDate) {
                const parsedDate = new Date(savedDate);
                if (!isNaN(parsedDate.getTime())) {
                    currentDate = parsedDate;
                }
            }
        } catch (e) {
            console.warn('Unable to restore calendar view state', e);
        }
    }

    function cleanupModalBackdrops() {
        const backdrops = document.querySelectorAll('.modal-backdrop');
        backdrops.forEach((backdrop) => backdrop.remove());
        document.body.classList.remove('modal-open');
        document.body.style.removeProperty('padding-right');
    }

    function showResultModal(title, message, isSuccess) {
        const modalElement = document.getElementById('resultModal');
        if (!modalElement) {
            console.warn('Result modal element not found');
            return;
        }

        if (!resultModalInstance) {
            resultModalInstance = new bootstrap.Modal(modalElement, {
                backdrop: false,
                keyboard: true
            });

            modalElement.addEventListener('hidden.bs.modal', () => {
                cleanupModalBackdrops();
            });
        }

        if (resultModalHideTimeout) {
            clearTimeout(resultModalHideTimeout);
            resultModalHideTimeout = null;
        }

        document.getElementById('resultTitle').textContent = title;
        document.getElementById('resultHeader').className = isSuccess ? 'modal-header bg-success text-white' : 'modal-header bg-danger text-white';
        const resultBody = document.getElementById('resultBody');
        resultBody.textContent = '';
        const paragraph = document.createElement('p');
        paragraph.style.whiteSpace = 'pre-line';
        paragraph.textContent = message || '';
        resultBody.appendChild(paragraph);

        cleanupModalBackdrops();
        resultModalInstance.show();

        // Чистый успех закрываем автоматически; ошибки и предупреждения пользователь должен прочитать.
        if (isSuccess && !/предупрежд/i.test(title || '')) {
            resultModalHideTimeout = setTimeout(() => {
                if (resultModalInstance) {
                    resultModalInstance.hide();
                }
            }, 2000);
        }
    }

    // Функция загрузки доступных кабинетов
    function loadAvailableCabinets() {
        const serviceVariantId = document.getElementById('service_variant').value;
        const specialistId = document.getElementById('specialist').value;
        const startDatetime = document.getElementById('start_datetime').value;
        const cabinetSelect = document.getElementById('cabinet');

        if (!serviceVariantId || !specialistId || !startDatetime) {
            cabinetSelect.innerHTML = '<option value="">Сначала выберите услугу, специалиста и время</option>';
            return;
        }

        // Показываем загрузку
        cabinetSelect.innerHTML = '<option value="">Загрузка...</option>';
        cabinetSelect.disabled = true;

        // Загружаем доступные кабинеты
        fetch(`/api/available-cabinets/?service_variant_id=${serviceVariantId}&specialist_id=${specialistId}&datetime=${encodeURIComponent(startDatetime)}`)
            .then(response => response.json())
            .then(data => {
                cabinetSelect.disabled = false;
                if (data.error) {
                    cabinetSelect.innerHTML = `<option value="">${data.error}</option>`;
                    return;
                }

                cabinetSelect.innerHTML = '<option value="">-- Выберите кабинет (опционально) --</option>';
                if (data.cabinets && data.cabinets.length > 0) {
                    const labels = {busy: ' — занят', closed: ' — закрыт'};
                    data.cabinets.forEach(cabinet => {
                        const option = document.createElement('option');
                        option.value = cabinet.id;
                        option.textContent = cabinet.name + (labels[cabinet.status] || '');
                        if (cabinet.note) {
                            option.title = cabinet.note;
                        }
                        cabinetSelect.appendChild(option);
                    });
                } else {
                    cabinetSelect.innerHTML = '<option value="">Нет доступных кабинетов</option>';
                }
            })
            .catch(error => {
                console.error('Error loading cabinets:', error);
                cabinetSelect.disabled = false;
                cabinetSelect.innerHTML = '<option value="">Ошибка загрузки</option>';
            });
    }

    // Загрузка специалистов при выборе услуги
    document.getElementById('service_variant').addEventListener('change', function() {
        const serviceVariantId = this.value;
        const specialistSelect = document.getElementById('specialist');

        if (!serviceVariantId) {
            specialistSelect.innerHTML = '<option value="">Сначала выберите услугу</option>';
            document.getElementById('cabinet').innerHTML = '<option value="">Сначала выберите услугу, специалиста и время</option>';
            return;
        }

        // Показываем загрузку
        specialistSelect.innerHTML = '<option value="">Загрузка...</option>';

        // Загружаем специалистов
        const whenEl = document.getElementById('start_datetime');
        const when = whenEl && whenEl.value ? `&datetime=${encodeURIComponent(whenEl.value)}` : '';
        fetch(`/api/specialists-for-service/?service_variant_id=${serviceVariantId}${when}`)
            .then(response => response.json())
            .then(data => {
                specialistSelect.innerHTML = '<option value="">Выберите специалиста</option>';
                data.forEach(specialist => {
                    const option = document.createElement('option');
                    option.value = specialist.id;
                    option.textContent = specialist.full_name + (specialist.available === false ? ' — не работает' : '');
                    if (specialist.available === false) {
                        // В нерабочее время записать нельзя (жёсткий запрет) — сразу показываем почему.
                        option.disabled = true;
                        option.title = specialist.reason || '';
                    }
                    specialistSelect.appendChild(option);
                });
                
                // Сбрасываем кабинеты
                document.getElementById('cabinet').innerHTML = '<option value="">Сначала выберите специалиста и время</option>';
            })
            .catch(error => {
                console.error('Error loading specialists:', error);
                specialistSelect.innerHTML = '<option value="">Ошибка загрузки</option>';
            });
    });

    // Загрузка кабинетов при изменении специалиста
    document.getElementById('specialist').addEventListener('change', function() {
        loadAvailableCabinets();
    });

    // Обработка отправки формы
    document.getElementById('quickBookingForm').addEventListener('submit', function(e) {
        e.preventDefault();

        syncQuickExcludedDates();

        const formData = new FormData(this);
        const submitButton = this.querySelector('button[type="submit"]');
        submitButton.disabled = true;
        submitButton.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Создание...';

        fetch('/booking/quick-create/', {
            method: 'POST',
            body: formData,
            headers: {
                'X-CSRFToken': formData.get('csrfmiddlewaretoken'),
                'X-Requested-With': 'XMLHttpRequest'
            }
        })
        .then(response => response.json().catch(() => {
            // Не JSON: обычно истёкшая сессия или ошибка CSRF (сервер вернул HTML-страницу).
            throw new Error('session');
        }))
        .then(data => {
            submitButton.disabled = false;
            submitButton.innerHTML = '<i class="bi bi-check-circle"></i> Создать';

            const quickError = document.getElementById('quickBookingError');
            const forceInput = document.getElementById('quick_force');
            if (!data.success) {
                // Ошибка: форма остаётся открытой с введёнными данными, причина — внутри формы.
                if (quickError) {
                    quickError.textContent = data.error || 'Не удалось создать бронирование';
                    quickError.style.whiteSpace = 'pre-line';
                    if (data.needs_confirmation && forceInput) {
                        const confirmBtn = document.createElement('button');
                        confirmBtn.type = 'button';
                        confirmBtn.className = 'btn btn-sm btn-warning d-block mt-2';
                        confirmBtn.textContent = 'Всё равно создать';
                        confirmBtn.addEventListener('click', () => {
                            forceInput.value = '1';
                            quickBookingFormEl.requestSubmit();
                        });
                        quickError.appendChild(confirmBtn);
                    }
                    quickError.classList.remove('d-none');
                    quickError.scrollIntoView({block: 'nearest'});
                }
                if (forceInput) {
                    forceInput.value = '';
                }
                return;
            }
            if (quickError) {
                quickError.classList.add('d-none');
                quickError.textContent = '';
            }

            // Закрываем модальное окно формы
            hideQuickBookingModal();

            // Показываем результат
            const resultModal = new bootstrap.Modal(document.getElementById('resultModal'));

            if (data.success) {
                // Показываем предупреждение если есть конфликты
                if (data.warning) {
                    document.getElementById('resultTitle').textContent = 'Успех с предупреждением';
                    document.getElementById('resultHeader').className = 'modal-header bg-warning text-dark';
                    document.getElementById('resultBody').innerHTML = `<p>${data.message}</p><p class="mt-2"><strong>⚠️ Внимание:</strong> ${data.warning}</p>`;
                } else {
                    document.getElementById('resultTitle').textContent = 'Успех';
                    document.getElementById('resultHeader').className = 'modal-header bg-success text-white';
                    document.getElementById('resultBody').innerHTML = `<p>${data.message}</p>`;
                }
            } else {
                document.getElementById('resultTitle').textContent = 'Ошибка';
                document.getElementById('resultHeader').className = 'modal-header bg-danger text-white';
                document.getElementById('resultBody').innerHTML = `<p>${data.error}</p>`;
            }

            resultModal.show();

            // Обновляем календарь
            calendar.refetchEvents();

            // Закрываем модальное окно результата через 2 секунды
            setTimeout(() => {
                bootstrap.Modal.getInstance(document.getElementById('resultModal')).hide();
            }, 2000);
        })
        .catch(error => {
            console.error('Error creating booking:', error);
            submitButton.disabled = false;
            submitButton.innerHTML = '<i class="bi bi-check-circle"></i> Создать';

            // Форма остаётся открытой с введёнными данными — их можно скопировать.
            const quickError = document.getElementById('quickBookingError');
            if (quickError) {
                quickError.textContent = (error && error.message === 'session')
                    ? 'Сессия истекла или страница устарела. Бронь не создана. Откройте календарь в новой вкладке, войдите и создайте бронь заново.'
                    : 'Не удалось связаться с сервером. Бронь не создана — проверьте интернет и попробуйте ещё раз.';
                quickError.classList.remove('d-none');
            }
        });
    });

    function navigateCalendar(direction) {
        if (!calendar) return;
        if (direction < 0) {
            calendar.prev();
        } else {
            calendar.next();
        }
    }

    function goToToday() {
        if (!calendar) return;
        calendar.today();
    }

