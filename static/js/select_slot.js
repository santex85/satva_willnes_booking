document.addEventListener('DOMContentLoaded', function () {
    // Работаем только с формой бронирования (на странице есть и форма «Выйти» в меню).
    const form = document.getElementById('slotBookingForm');
    if (!form) {
        return;
    }
    const slotRadios = form.querySelectorAll('.slot-radio');
    const cabinetSelections = form.querySelectorAll('.cabinet-selection');

    function syncCabinetSelection() {
        cabinetSelections.forEach(function (selection) {
            selection.style.display = 'none';
            const select = selection.querySelector('.cabinet-select');
            if (select) {
                select.removeAttribute('required');
            }
        });
        const checked = form.querySelector('.slot-radio:checked');
        if (!checked) {
            return;
        }
        const selection = form.querySelector('.cabinet-selection[data-slot-id="' + checked.id + '"]');
        if (selection) {
            selection.style.display = 'block';
            const select = selection.querySelector('.cabinet-select');
            if (select) {
                select.setAttribute('required', 'required');
                if (!select.value && select.options.length === 2) {
                    select.selectedIndex = 1; // единственный свободный кабинет — выбираем сразу
                }
            }
        }
    }

    slotRadios.forEach(function (radio) {
        radio.addEventListener('change', syncCabinetSelection);
    });
    // После «Назад» браузер восстанавливает выбор — показываем нужный кабинет и снимаем
    // required со скрытых списков (иначе форма молча не отправляется).
    window.addEventListener('pageshow', syncCabinetSelection);
    syncCabinetSelection();

    form.addEventListener('submit', function (e) {
        const selectedSlot = form.querySelector('.slot-radio:checked');
        if (!selectedSlot) {
            e.preventDefault();
            alert('Пожалуйста, выберите время');
            return;
        }
        const cabinetSelect = form.querySelector('.cabinet-select[data-slot-id="' + selectedSlot.id + '"]');
        if (cabinetSelect && !cabinetSelect.value) {
            e.preventDefault();
            alert('Пожалуйста, выберите кабинет');
            return;
        }
        // значение слота: «время|специалист», добавляем кабинет (без дублирования при повторной отправке)
        const base = selectedSlot.value.split('|').slice(0, 2).join('|');
        selectedSlot.value = cabinetSelect ? base + '|' + cabinetSelect.value : base;
        const submit = form.querySelector('button[type="submit"]');
        if (submit) {
            submit.disabled = true; // защита от двойного клика
        }
    });
});
