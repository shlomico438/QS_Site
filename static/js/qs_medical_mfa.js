/**
 * Step-up TOTP sheet for stored medical patient data.
 * Verify goes through Flask so lockout cannot be skipped in the browser.
 */

function qsMfaT(key, fallback) {
    try {
        if (typeof window.t === 'function') {
            const got = window.t(key);
            if (got) return got;
        }
    } catch (_) {}
    return fallback;
}

function qsMfaIsEnglish() {
    const lang = String(window.currentLocale || document.documentElement.lang || 'he').toLowerCase();
    return lang.startsWith('en');
}

async function qsMfaHeaders() {
    const supabase = window.supabase;
    let token = '';
    try {
        const { data: { session } } = await supabase.auth.getSession();
        token = (session && session.access_token) || '';
    } catch (_) {}
    if (!token) {
        try {
            const { data } = await supabase.auth.refreshSession();
            token = (data && data.session && data.session.access_token) || '';
        } catch (_) {}
    }
    if (!token) throw new Error('medical_auth_required');
    return {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + token,
    };
}

function qsMfaEnsureSheet() {
    let root = document.getElementById('qs-medical-mfa-sheet');
    if (root && (
        !document.getElementById('qs-medical-mfa-loading')
        || !document.getElementById('qs-medical-mfa-rescan')
        || !document.getElementById('qs-medical-mfa-form')
        || !document.getElementById('qs-medical-mfa-verifying')
    )) {
        root.remove();
        root = null;
    }
    if (root) return root;
    root = document.createElement('div');
    root.id = 'qs-medical-mfa-sheet';
    root.className = 'qs-medical-mfa-sheet';
    root.hidden = true;
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'qs-medical-mfa-title');
    root.innerHTML = `
        <div class="qs-medical-mfa-backdrop" data-mfa-cancel="1"></div>
        <div class="qs-medical-mfa-card" dir="${qsMfaIsEnglish() ? 'ltr' : 'rtl'}">
            <form id="qs-medical-mfa-form" class="qs-medical-mfa-form" action="#" method="post">
            <h2 id="qs-medical-mfa-title"></h2>
            <p id="qs-medical-mfa-lead" class="qs-medical-mfa-lead"></p>
            <p id="qs-medical-mfa-loading" class="qs-medical-mfa-loading" hidden></p>
            <div id="qs-medical-mfa-enroll" hidden>
                <p id="qs-medical-mfa-app" class="qs-medical-mfa-app"></p>
                <ol id="qs-medical-mfa-steps" class="qs-medical-mfa-steps"></ol>
                <div id="qs-medical-mfa-qr" class="qs-medical-mfa-qr"></div>
                <details class="qs-medical-mfa-manual">
                    <summary id="qs-medical-mfa-secret-label"></summary>
                    <code id="qs-medical-mfa-secret" class="qs-medical-mfa-secret"></code>
                </details>
            </div>
            <label class="qs-medical-mfa-code-label" for="qs-medical-mfa-code" id="qs-medical-mfa-code-label"></label>
            <input id="qs-medical-mfa-code" class="qs-medical-mfa-code" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6" enterkeyhint="go">
            <p id="qs-medical-mfa-verifying" class="qs-medical-mfa-verifying" hidden role="status" aria-live="polite">
                <span class="qs-medical-mfa-spinner" aria-hidden="true"></span>
                <span id="qs-medical-mfa-verifying-text"></span>
            </p>
            <p id="qs-medical-mfa-status" class="qs-medical-mfa-status" hidden></p>
            <button type="button" id="qs-medical-mfa-rescan" class="qs-medical-mfa-cancel" hidden></button>
            <div class="qs-medical-mfa-actions">
                <button type="submit" id="qs-medical-mfa-submit" class="qs-medical-mfa-submit"></button>
                <button type="button" id="qs-medical-mfa-cancel" class="qs-medical-mfa-cancel"></button>
            </div>
            </form>
        </div>
    `;
    document.body.appendChild(root);
    return root;
}

function qsMfaSetStatus(text, show) {
    const el = document.getElementById('qs-medical-mfa-status');
    if (!el) return;
    el.hidden = !show;
    el.textContent = text || '';
}

function qsMfaQrImageSrc(qrCode) {
    const raw = String(qrCode || '').trim();
    if (!raw) return '';
    if (raw.startsWith('data:image')) {
        const comma = raw.indexOf(',');
        if (comma > 0) {
            const meta = raw.slice(0, comma);
            const payload = raw.slice(comma + 1);
            if (payload.includes('<svg') && !/;base64/i.test(meta)) {
                return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(payload);
            }
        }
        return raw;
    }
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(raw);
}

function qsMfaInlineSvg(container, qrCode) {
    let raw = String(qrCode || '').trim();
    if (raw.startsWith('data:image')) {
        const comma = raw.indexOf(',');
        raw = comma >= 0 ? decodeURIComponent(raw.slice(comma + 1)) : '';
    }
    if (!raw.startsWith('<svg') || /<script/i.test(raw)) return false;
    container.innerHTML = raw;
    const svg = container.querySelector('svg');
    if (!svg) {
        container.innerHTML = '';
        return false;
    }
    svg.setAttribute('width', '196');
    svg.setAttribute('height', '196');
    svg.setAttribute('role', 'img');
    return true;
}

function qsMfaRenderQr(container, qrCode) {
    if (!container) return false;
    container.innerHTML = '';
    const src = qsMfaQrImageSrc(qrCode);
    if (!src) return qsMfaInlineSvg(container, qrCode);
    const img = document.createElement('img');
    img.alt = qsMfaT('medical_mfa_qr_alt', 'קוד QR לחיבור אפליקציית המאמת');
    img.src = src;
    img.addEventListener('error', () => {
        qsMfaInlineSvg(container, qrCode);
    });
    container.appendChild(img);
    return true;
}

async function qsMfaFetchStatus() {
    const headers = await qsMfaHeaders();
    const rr = await fetch('/api/medical/mfa/status', { headers });
    const out = await rr.json().catch(() => ({}));
    if (!rr.ok) {
        const err = new Error(out.error || ('HTTP ' + rr.status));
        err.status = rr.status;
        err.code = out.code || out.error;
        throw err;
    }
    return out;
}

async function qsMfaApplySession(tokens) {
    const supabase = window.supabase;
    if (!supabase || !tokens || !tokens.access_token) return;
    await supabase.auth.setSession({
        access_token: tokens.access_token,
        refresh_token: tokens.refresh_token || '',
    });
}

function qsShowMedicalMfaSheet(status) {
    return new Promise((resolve) => {
        const root = qsMfaEnsureSheet();
        const card = root.querySelector('.qs-medical-mfa-card');
        if (card) card.setAttribute('dir', qsMfaIsEnglish() ? 'ltr' : 'rtl');
        const title = document.getElementById('qs-medical-mfa-title');
        const lead = document.getElementById('qs-medical-mfa-lead');
        const loadingEl = document.getElementById('qs-medical-mfa-loading');
        const enrollBox = document.getElementById('qs-medical-mfa-enroll');
        const appEl = document.getElementById('qs-medical-mfa-app');
        const stepsEl = document.getElementById('qs-medical-mfa-steps');
        const qr = document.getElementById('qs-medical-mfa-qr');
        const secretLabel = document.getElementById('qs-medical-mfa-secret-label');
        const secretEl = document.getElementById('qs-medical-mfa-secret');
        const codeLabel = document.getElementById('qs-medical-mfa-code-label');
        const codeInput = document.getElementById('qs-medical-mfa-code');
        const submitBtn = document.getElementById('qs-medical-mfa-submit');
        const cancelBtn = document.getElementById('qs-medical-mfa-cancel');
        const form = document.getElementById('qs-medical-mfa-form');
        const locked = !!(status && status.locked);
        const enrolled = !!(status && status.enrolled);
        const pending = !enrolled && !!(status && status.pending);

        if (title) title.textContent = qsMfaT('medical_mfa_title', 'אימות באפליקציית מאמת');
        if (lead) {
            lead.textContent = enrolled
                ? qsMfaT('medical_mfa_challenge_lead', 'גישה להיסטוריית מטופלים ולביקורים שמורים דורשת קוד מאפליקציית המאמת.')
                : pending
                    ? qsMfaT('medical_mfa_pending_lead', 'החיבור למאמת עדיין לא הושלם. הזינו את הקוד מהאפליקציה שכבר סרקה את הקוד. אם הקוד נכשל, סרקו קוד QR חדש.')
                    : qsMfaT('medical_mfa_enroll_lead', 'כדי לפתוח היסטוריית מטופלים יש לחבר אפליקציית מאמת לחשבון.');
        }
        if (codeLabel) codeLabel.textContent = qsMfaT('medical_mfa_code_label', 'קוד בן 6 ספרות');
        if (submitBtn) submitBtn.textContent = qsMfaT('medical_mfa_submit', 'אמתו והמשיכו');
        if (cancelBtn) cancelBtn.textContent = qsMfaT('medical_mfa_cancel', 'ביטול');
        if (secretLabel) secretLabel.textContent = qsMfaT('medical_mfa_secret_label', 'לא מצליחים לסרוק? הזינו את המפתח ידנית');
        if (appEl) appEl.textContent = qsMfaT('medical_mfa_app_recommend', 'אפשר להשתמש בכל אפליקציית מאמת שכבר יש לכם.');
        if (stepsEl) {
            stepsEl.innerHTML = '';
            [
                qsMfaT('medical_mfa_step_install', 'אם אין לכם אפליקציית מאמת, התקינו את Google Authenticator או Microsoft Authenticator.'),
                qsMfaT('medical_mfa_step_scan', 'באפליקציה לחצו על + ואז על סריקת קוד QR, וסרקו את הקוד שכאן.'),
                qsMfaT('medical_mfa_step_code', 'הזינו למטה את הקוד בן 6 הספרות שמופיע באפליקציה.'),
            ].forEach((text) => {
                const li = document.createElement('li');
                li.textContent = text;
                stepsEl.appendChild(li);
            });
        }
        if (loadingEl) {
            loadingEl.hidden = enrolled || pending || locked;
            loadingEl.textContent = qsMfaT('medical_mfa_loading', 'מכין קוד לחיבור האפליקציה...');
        }
        const rescanBtn = document.getElementById('qs-medical-mfa-rescan');
        if (rescanBtn) {
            rescanBtn.hidden = enrolled || locked;
            rescanBtn.textContent = qsMfaT('medical_mfa_rescan', 'סרקו קוד QR חדש');
        }
        if (enrollBox) enrollBox.hidden = true;
        if (qr) qr.innerHTML = '';
        if (secretEl) secretEl.textContent = '';
        if (codeInput) {
            codeInput.value = '';
            codeInput.disabled = locked;
        }
        if (submitBtn) submitBtn.disabled = locked;
        qsMfaSetStatus('', false);
        if (locked) {
            const minutes = Math.max(1, Math.ceil(Number(status.retry_after || 0) / 60));
            qsMfaSetStatus(
                qsMfaT('medical_mfa_locked', 'יותר מדי ניסיונות שגויים. נסו שוב בעוד {minutes} דקות.').replace('{minutes}', String(minutes)),
                true
            );
        }

        let factorId = String((status && status.factor_id) || '');
        const finish = (ok) => {
            root.hidden = true;
            document.removeEventListener('keydown', onKey);
            resolve(!!ok);
        };
        const onKey = (ev) => {
            if (ev.key === 'Escape') finish(false);
        };
        document.addEventListener('keydown', onKey);

        const startEnroll = async (replace) => {
            if ((enrolled || pending || locked) && !replace) {
                if (enrollBox) enrollBox.hidden = true;
                if (loadingEl) loadingEl.hidden = true;
                return;
            }
            try {
                if (loadingEl) loadingEl.hidden = false;
                const headers = await qsMfaHeaders();
                const rr = await fetch('/api/medical/mfa/enroll', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ replace: !!replace }),
                });
                const out = await rr.json().catch(() => ({}));
                if (!rr.ok) throw new Error(out.error || ('HTTP ' + rr.status));
                if (out.enrolled) {
                    if (lead) lead.textContent = qsMfaT('medical_mfa_challenge_lead', 'גישה להיסטוריית מטופלים ולביקורים שמורים דורשת קוד מאפליקציית המאמת.');
                    if (enrollBox) enrollBox.hidden = true;
                    if (loadingEl) loadingEl.hidden = true;
                    return;
                }
                if (out.pending && !out.qr_code) {
                    factorId = String(out.factor_id || factorId);
                    if (enrollBox) enrollBox.hidden = true;
                    if (loadingEl) loadingEl.hidden = true;
                    return;
                }
                factorId = String(out.factor_id || '');
                const rendered = qsMfaRenderQr(qr, out.qr_code);
                if (secretEl) secretEl.textContent = String(out.secret || '');
                if (enrollBox) enrollBox.hidden = false;
                if (loadingEl) loadingEl.hidden = true;
                if (lead) lead.textContent = qsMfaT('medical_mfa_enroll_lead', 'כדי לפתוח היסטוריית מטופלים יש לחבר אפליקציית מאמת לחשבון.');
                if (!rendered) {
                    qsMfaSetStatus(qsMfaT('medical_mfa_qr_failed', 'לא ניתן להציג את קוד ה-QR. השתמשו במפתח הידני.'), true);
                }
            } catch (err) {
                if (loadingEl) loadingEl.hidden = true;
                qsMfaSetStatus((err && err.message) || qsMfaT('medical_mfa_enroll_failed', 'לא ניתן להתחיל חיבור מאמת.'), true);
            }
        };

        let verifying = false;
        let inputLocked = locked;
        let reselectCode = false;
        const setVerifying = (on) => {
            verifying = !!on;
            const verifyingEl = document.getElementById('qs-medical-mfa-verifying');
            const verifyingText = document.getElementById('qs-medical-mfa-verifying-text');
            const verifyingLabel = qsMfaT('medical_mfa_verifying', 'מאמת את הקוד...');
            if (card) card.classList.toggle('is-verifying', verifying);
            if (form) form.setAttribute('aria-busy', verifying ? 'true' : 'false');
            if (verifyingEl) verifyingEl.hidden = !verifying;
            if (verifyingText) verifyingText.textContent = verifyingLabel;
            if (codeInput) codeInput.disabled = inputLocked || verifying;
            if (submitBtn) {
                submitBtn.disabled = inputLocked || verifying;
                submitBtn.classList.toggle('is-busy', verifying);
                submitBtn.textContent = verifying
                    ? verifyingLabel
                    : qsMfaT('medical_mfa_submit', 'אמתו והמשיכו');
            }
            if (rescanBtn) rescanBtn.disabled = verifying;
        };
        const submit = async () => {
            if (locked || verifying) return;
            const code = String((codeInput && codeInput.value) || '').replace(/\D+/g, '').slice(0, 6);
            if (code.length !== 6) {
                qsMfaSetStatus(qsMfaT('medical_mfa_need_code', 'הזינו את הקוד בן 6 הספרות.'), true);
                return;
            }
            qsMfaSetStatus('', false);
            setVerifying(true);
            try {
                const headers = await qsMfaHeaders();
                const rr = await fetch('/api/medical/mfa/verify', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ code, factor_id: factorId }),
                });
                const out = await rr.json().catch(() => ({}));
                if (rr.status === 429 || out.code === 'mfa_locked') {
                    const minutes = Math.max(1, Math.ceil(Number(out.retry_after || 900) / 60));
                    qsMfaSetStatus(
                        qsMfaT('medical_mfa_locked', 'יותר מדי ניסיונות שגויים. נסו שוב בעוד {minutes} דקות.').replace('{minutes}', String(minutes)),
                        true
                    );
                    inputLocked = true;
                    if (codeInput) codeInput.disabled = true;
                    return;
                }
                if (!rr.ok) {
                    const unavailable = rr.status === 503
                        || rr.status === 401 && String(out.code || '') !== 'invalid_code'
                        || String(out.code || '').indexOf('mfa_') === 0
                        || String(out.error || '') === 'Authorization required';
                    qsMfaSetStatus(
                        unavailable
                            ? qsMfaT('medical_mfa_unavailable', 'האימות לא הושלם. נסו שוב עם קוד חדש מהאפליקציה.')
                            : qsMfaT('medical_mfa_bad_code', 'הקוד שגוי. נסו שוב.'),
                        true
                    );
                    reselectCode = true;
                    return;
                }
                await qsMfaApplySession(out);
                finish(true);
            } catch (err) {
                qsMfaSetStatus((err && err.message) || qsMfaT('medical_mfa_bad_code', 'הקוד שגוי. נסו שוב.'), true);
            } finally {
                if (!root.hidden) setVerifying(false);
                if (reselectCode && codeInput && !codeInput.disabled) {
                    reselectCode = false;
                    try { codeInput.select(); } catch (_) {}
                }
            }
        };

        root.hidden = false;
        root.onclick = (ev) => {
            const target = ev.target;
            if (target && target.getAttribute && target.getAttribute('data-mfa-cancel')) finish(false);
        };
        if (cancelBtn) cancelBtn.onclick = () => finish(false);
        if (rescanBtn) rescanBtn.onclick = () => { void startEnroll(true); };
        const pressSubmit = (ev) => {
            if (ev) ev.preventDefault();
            if (locked || (submitBtn && submitBtn.disabled) || (codeInput && codeInput.disabled)) return;
            if (submitBtn) submitBtn.click();
            else void submit();
        };
        if (form) form.onsubmit = (ev) => {
            ev.preventDefault();
            void submit();
        };
        if (submitBtn) submitBtn.onclick = null;
        if (codeInput) {
            codeInput.onkeydown = (ev) => {
                if (ev.key === 'Enter' || ev.key === 'NumpadEnter') pressSubmit(ev);
            };
            setTimeout(() => { try { codeInput.focus(); } catch (_) {} }, 30);
        }
        void startEnroll(false);
    });
}

export async function qsEnsureMedicalStoredAccess(options) {
    const force = !!(options && options.force);
    try {
        const status = await qsMfaFetchStatus();
        if (!force && status.unlocked) return true;
        if (status.unlocked && !force) return true;
        const ok = await qsShowMedicalMfaSheet(status);
        if (!ok) return false;
        const again = await qsMfaFetchStatus();
        return !!again.unlocked;
    } catch (err) {
        if (err && err.status === 401) return false;
        const ok = await qsShowMedicalMfaSheet({ enrolled: true, locked: false });
        return !!ok;
    }
}

export function qsIsAal2RequiredError(status, body) {
    const code = String((body && (body.code || body.error)) || '');
    return Number(status) === 403 && code === 'aal2_required';
}

export async function qsHandleMedicalStoredAccessError(status, body) {
    if (!qsIsAal2RequiredError(status, body)) return false;
    return qsEnsureMedicalStoredAccess({ force: true });
}

export async function qsResetMedicalMfa() {
    const headers = await qsMfaHeaders();
    const rr = await fetch('/api/medical/mfa/reset', { method: 'POST', headers, body: '{}' });
    const out = await rr.json().catch(() => ({}));
    if (!rr.ok) {
        const err = new Error(out.error || ('HTTP ' + rr.status));
        err.status = rr.status;
        err.code = out.code || out.error;
        throw err;
    }
    try {
        await window.supabase.auth.refreshSession();
    } catch (_) {}
    return out;
}

export function qsBindMedicalMfaReset() {
    const btn = document.getElementById('medical-mfa-reset-btn');
    if (!btn || btn.dataset.bound === '1') return;
    btn.dataset.bound = '1';
    btn.addEventListener('click', async () => {
        const allowed = await qsEnsureMedicalStoredAccess();
        if (!allowed) return;
        const confirmText = qsMfaT(
            'medical_mfa_reset_confirm',
            'לאפס את אפליקציית המאמת? היסטוריית המטופלים תישאר סגורה עד שתחברו מאמת חדש.'
        );
        if (!window.confirm(confirmText)) return;
        try {
            await qsResetMedicalMfa();
            window.alert(qsMfaT('medical_mfa_reset_done', 'המאמת אופס. בפעם הבאה שתפתחו היסטוריית מטופלים תחברו מאמת חדש.'));
        } catch (err) {
            window.alert((err && err.message) || qsMfaT('medical_mfa_reset_failed', 'איפוס המאמת נכשל.'));
        }
    });
}
