/* Layout-only helpers for the clinical workspace. Existing record and summary handlers stay in app_logic.js. */
(function () {
    'use strict';

    var BETA_KEY = 'qs_medical_beta_bar_dismissed';
    var EXPAND_KEY = 'qs_medical_transcript_expanded';

    function byId(id) {
        return document.getElementById(id);
    }

    function t(key, fallback) {
        try {
            if (typeof window.t === 'function') {
                var value = window.t(key);
                if (value && value !== key) return value;
            }
        } catch (_) {}
        return fallback;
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

    function isTranscriptExpanded() {
        return document.documentElement.classList.contains('qs-medical-transcript-expanded');
    }

    function dockIsVisible() {
        var zone = document.querySelector('#main-app-container.medical-mode > .upload-zone');
        if (!zone) return false;
        var style = window.getComputedStyle(zone);
        if (style.display === 'none' || style.visibility === 'hidden') return false;
        var rect = zone.getBoundingClientRect();
        return rect.height > 8 && rect.bottom > 0 && rect.top < window.innerHeight;
    }

    function syncExpandedLayout() {
        if (!isTranscriptExpanded()) {
            document.documentElement.style.removeProperty('--qs-medical-expand-top');
            document.documentElement.style.removeProperty('--qs-medical-expand-bottom');
            return;
        }
        var header = document.querySelector('.site-header');
        var top = 8;
        if (header) {
            top = Math.max(8, Math.round(header.getBoundingClientRect().bottom) + 8);
        }
        var bottom = 12;
        if (dockIsVisible()) {
            var zone = document.querySelector('#main-app-container.medical-mode > .upload-zone');
            var zoneTop = zone.getBoundingClientRect().top;
            bottom = Math.max(12, Math.round(window.innerHeight - zoneTop) + 8);
        }
        document.documentElement.style.setProperty('--qs-medical-expand-top', top + 'px');
        document.documentElement.style.setProperty('--qs-medical-expand-bottom', bottom + 'px');
    }

    function syncExpandButton() {
        var btn = byId('medical-transcript-expand-btn');
        if (!btn) return;
        var expanded = isTranscriptExpanded();
        var key = expanded ? 'medical_collapse_transcript' : 'medical_expand_transcript';
        var fallback = expanded ? 'הקטן חלון' : 'הגדל חלון';
        var label = t(key, fallback);
        btn.setAttribute('aria-pressed', expanded ? 'true' : 'false');
        btn.setAttribute('data-i18n-aria-label', key);
        btn.setAttribute('data-i18n-title', key);
        btn.setAttribute('aria-label', label);
        btn.title = label;
        var text = btn.querySelector('.medical-transcript-expand-label');
        if (text) {
            text.setAttribute('data-i18n', key);
            text.textContent = label;
        }
    }

    function setTranscriptExpanded(expanded) {
        document.documentElement.classList.toggle('qs-medical-transcript-expanded', !!expanded);
        try { sessionStorage.setItem(EXPAND_KEY, expanded ? '1' : '0'); } catch (_) {}
        syncExpandButton();
        syncExpandedLayout();
    }

    function restoreTranscriptExpanded() {
        var expanded = false;
        try { expanded = sessionStorage.getItem(EXPAND_KEY) === '1'; } catch (_) {}
        setTranscriptExpanded(expanded);
    }

    function bindExpandButton() {
        var btn = byId('medical-transcript-expand-btn');
        if (!btn || btn.dataset.qsBound === '1') return;
        btn.dataset.qsBound = '1';
        btn.addEventListener('click', function () {
            setTranscriptExpanded(!isTranscriptExpanded());
        });
        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || !isTranscriptExpanded()) return;
            if (event.defaultPrevented) return;
            const modal = byId('post-export-feedback-modal');
            if (modal && !modal.hidden && !modal.inert && window.getComputedStyle(modal).display !== 'none') return;
            setTranscriptExpanded(false);
        });
        window.addEventListener('resize', syncExpandedLayout);
        window.addEventListener('scroll', syncExpandedLayout, { passive: true });
        var layoutObserver = new MutationObserver(function () {
            if (isTranscriptExpanded()) syncExpandedLayout();
        });
        layoutObserver.observe(document.body, { attributes: true, attributeFilter: ['class'] });
        var container = byId('main-app-container');
        if (container) {
            layoutObserver.observe(container, { attributes: true, attributeFilter: ['class'] });
        }
        var zone = document.querySelector('#main-app-container.medical-mode > .upload-zone');
        if (zone) {
            layoutObserver.observe(zone, { attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
        }
        restoreTranscriptExpanded();
    }

    function bind() {
        restoreBetaBar();
        parkTimerInDock();
        syncDockCopy();
        bindExpandButton();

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
