/* Layout-only helpers for the clinical workspace. Existing record and summary handlers stay in app_logic.js. */
(function () {
    'use strict';

    var BETA_KEY = 'qs_medical_beta_bar_dismissed';

    function byId(id) {
        return document.getElementById(id);
    }

    function dismissBetaBar() {
        var bar = byId('medical-beta-bar');
        if (!bar) return;
        bar.classList.add('is-dismissed');
        try { localStorage.setItem(BETA_KEY, '1'); } catch (_) {}
    }

    function restoreBetaBar() {
        var bar = byId('medical-beta-bar');
        if (!bar) return;
        try {
            if (localStorage.getItem(BETA_KEY) === '1') bar.classList.add('is-dismissed');
        } catch (_) {}
    }

    function copyFromDock() {
        // The original copy button keeps the existing auth and clipboard handler.
        var copyBtn = byId('medical-copy-btn');
        if (copyBtn) copyBtn.click();
    }

    function parkTimerInDock() {
        // app_logic.js moves the timer into the transcript while recording; keep it in the dock visually.
        var slot = byId('medical-recording-timer-slot');
        var wrap = byId('medical-recording-wrap');
        if (!slot || !wrap) return;
        if (slot.parentNode !== wrap) wrap.appendChild(slot);
    }

    function syncDockCopy() {
        var dockCopy = byId('medical-dock-copy-btn');
        var copyBtn = byId('medical-copy-btn');
        if (!dockCopy || !copyBtn) return;
        var shown = copyBtn.style.display !== 'none' && window.getComputedStyle(copyBtn).display !== 'none';
        // Transcript copy is visually hidden while the dock is open, but its inline display still tracks availability.
        if (copyBtn.style.display === 'none') shown = false;
        if (copyBtn.style.display === 'inline-flex') shown = true;
        dockCopy.style.display = shown ? 'inline-flex' : 'none';
    }

    function bind() {
        restoreBetaBar();
        parkTimerInDock();
        syncDockCopy();

        var dismiss = byId('medical-beta-dismiss');
        if (dismiss && dismiss.dataset.qsBound !== '1') {
            dismiss.dataset.qsBound = '1';
            dismiss.addEventListener('click', dismissBetaBar);
        }
        var dockCopy = byId('medical-dock-copy-btn');
        if (dockCopy && dockCopy.dataset.qsBound !== '1') {
            dockCopy.dataset.qsBound = '1';
            dockCopy.addEventListener('click', copyFromDock);
        }

        var slot = byId('medical-recording-timer-slot');
        if (slot && slot.dataset.qsDockObserved !== '1') {
            slot.dataset.qsDockObserved = '1';
            var observer = new MutationObserver(function () {
                parkTimerInDock();
            });
            observer.observe(document.body, { childList: true, subtree: true });
        }
        var copyBtn = byId('medical-copy-btn');
        if (copyBtn && copyBtn.dataset.qsDockObserved !== '1') {
            copyBtn.dataset.qsDockObserved = '1';
            var copyObserver = new MutationObserver(syncDockCopy);
            copyObserver.observe(copyBtn, { attributes: true, attributeFilter: ['style'] });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bind);
    } else {
        bind();
    }
})();
