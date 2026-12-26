// State variables
let currentSessionId = null;
let isLiveActive = false;
let currentUser = null;
let authMode = 'login';
let timelineChart = null;
let speakerData = {}; // Maps speaker name -> array of emotion scores
let timestamps = []; // Timeline x-axis labels
let linesCount = 0;
let micStream = null;
let micRecorder = null;
let micCycleTimer = null;
let isMicCapturing = false;

// Tab and History Elements
const tabLiveBtn = document.getElementById('tabLiveBtn');
const tabReportBtn = document.getElementById('tabReportBtn');
const tabHistoryBtn = document.getElementById('tabHistoryBtn');
const liveToolbar = document.getElementById('liveToolbar');
const liveWorkspace = document.getElementById('liveWorkspace');
const reportWorkspace = document.getElementById('reportWorkspace');
const historyWorkspace = document.getElementById('historyWorkspace');
const historyTableBody = document.getElementById('historyTableBody');
const modeSelectEl = document.getElementById('modeSelect');
const meetingUrlGroup = document.getElementById('meetingUrlGroup');
const sessionSettingsBtn = document.getElementById('sessionSettingsBtn');
const sessionSettingsPopover = document.getElementById('sessionSettingsPopover');
const userMenuWrap = document.getElementById('userMenuWrap');
const userMenuBtn = document.getElementById('userMenuBtn');
const userMenuDropdown = document.getElementById('userMenuDropdown');
const userMenuLabel = document.getElementById('userMenuLabel');

// Base URL: relative when served by Flask, localhost fallback only if opened via file://
const API_BASE = window.location.protocol === 'file:' ? 'http://localhost:5000' : '';

// Socket.IO connection (initialized after authentication)
let socket = null;

const statusDot = document.getElementById('statusDot');
const statusText = document.getElementById('statusText');
const startLiveBtn = document.getElementById('startLiveBtn');
const endBtn = document.getElementById('endBtn');
const uploadBtn = document.getElementById('uploadBtn');
const audioFileInput = document.getElementById('audioFileInput');
const progressContainer = document.getElementById('progressContainer');
const transcriptFeed = document.getElementById('transcriptFeed');
const transcriptPlaceholder = document.getElementById('transcriptPlaceholder');
const chartPlaceholder = document.getElementById('chartPlaceholder');
const topicsPlaceholder = document.getElementById('topicsPlaceholder');
const topicCloud = document.getElementById('topicCloud');
const reportPanel = document.getElementById('reportPanel');
const speakersTableContainer = document.getElementById('speakersTableContainer');
const suggestRolesBtn = document.getElementById('suggestRolesBtn');
const insightsFeed = document.getElementById('insightsFeed');
let lastActiveMeetingId = null;
let currentSpeakerRoles = {};

function escapeHtml(val) {
    return String(val == null ? '' : val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function formatTalkDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
}

function parseUtcTimestamp(ts) {
    if (!ts) return null;
    const s = String(ts).trim();
    const hasTz = /([zZ]|[+\-]\d{2}:?\d{2})$/.test(s);
    const d = new Date(hasTz ? s : s + 'Z');
    return isNaN(d.getTime()) ? null : d;
}

function renderEnrichedText(rawText, jargonTerms) {
    let safe = escapeHtml(rawText || '');
    if (Array.isArray(jargonTerms) && jargonTerms.length > 0) {
        jargonTerms.forEach(jt => {
            if (!jt || !jt.term) return;
            const safeTerm = escapeHtml(jt.term);
            const escapedRegex = safeTerm.replace(/[-\/\\^$*+?.()|[\]{}]/g, '\\$&');
            const regex = new RegExp(`\\b(${escapedRegex})\\b`, 'gi');
            const safeTooltip = escapeHtml(jt.plain_english || '');
            safe = safe.replace(regex, `<span class="jargon-highlight" tabindex="0" data-tooltip="${safeTooltip}" title="${safeTooltip}">$1</span>`);
        });
    }
    return safe;
}

const floatingJargonTooltip = document.getElementById('floatingJargonTooltip');
function showJargonTooltip(target) {
    if (!target || !floatingJargonTooltip) return;
    const text = target.getAttribute('data-tooltip');
    if (!text) return;
    floatingJargonTooltip.textContent = text;
    floatingJargonTooltip.style.display = 'block';
    const rect = target.getBoundingClientRect();
    const ttRect = floatingJargonTooltip.getBoundingClientRect();
    let left = rect.left + (rect.width / 2) - (ttRect.width / 2);
    left = Math.max(8, Math.min(left, window.innerWidth - ttRect.width - 8));
    let top = rect.top - ttRect.height - 8;
    if (top < 8) {
        top = Math.min(window.innerHeight - ttRect.height - 8, rect.bottom + 8);
    }
    floatingJargonTooltip.style.left = `${Math.round(left)}px`;
    floatingJargonTooltip.style.top = `${Math.round(top)}px`;
}
function hideJargonTooltip() {
    if (floatingJargonTooltip) {
        floatingJargonTooltip.style.display = 'none';
    }
}
document.addEventListener('mouseover', (e) => {
    const target = e.target.closest ? e.target.closest('.jargon-highlight') : null;
    if (target) showJargonTooltip(target);
});
document.addEventListener('mouseout', (e) => {
    const target = e.target.closest ? e.target.closest('.jargon-highlight') : null;
    if (target) hideJargonTooltip();
});
document.addEventListener('focusin', (e) => {
    const target = e.target.closest ? e.target.closest('.jargon-highlight') : null;
    if (target) showJargonTooltip(target);
});
document.addEventListener('focusout', (e) => {
    const target = e.target.closest ? e.target.closest('.jargon-highlight') : null;
    if (target) hideJargonTooltip();
});

const glossaryModal = document.getElementById('glossaryModal');
const openGlossaryBtn = document.getElementById('openGlossaryBtn');
const closeGlossaryModalBtn = document.getElementById('closeGlossaryModalBtn');
const glossaryIndustrySelect = document.getElementById('glossaryIndustrySelect');
const glossaryForm = document.getElementById('glossaryForm');
const glossaryEditId = document.getElementById('glossaryEditId');
const glossaryTermInput = document.getElementById('glossaryTermInput');
const glossaryFullFormInput = document.getElementById('glossaryFullFormInput');
const glossaryDefInput = document.getElementById('glossaryDefInput');
const glossarySaveBtn = document.getElementById('glossarySaveBtn');
const glossaryCancelEditBtn = document.getElementById('glossaryCancelEditBtn');
const glossaryStatusMsg = document.getElementById('glossaryStatusMsg');
const glossaryTableBody = document.getElementById('glossaryTableBody');

function resetGlossaryForm() {
    glossaryEditId.value = '';
    glossaryTermInput.value = '';
    glossaryFullFormInput.value = '';
    glossaryDefInput.value = '';
    glossarySaveBtn.textContent = 'Add Term';
    glossaryCancelEditBtn.style.display = 'none';
}

function setGlossaryStatus(msg, isError = false) {
    if (!msg) {
        glossaryStatusMsg.style.display = 'none';
        glossaryStatusMsg.textContent = '';
        return;
    }
    glossaryStatusMsg.textContent = msg;
    glossaryStatusMsg.style.color = isError ? 'var(--emo-negative)' : 'var(--emo-positive)';
    glossaryStatusMsg.style.display = 'block';
}

async function loadGlossaryEntries() {
    const industry = glossaryIndustrySelect.value;
    glossaryTableBody.innerHTML = `<tr><td colspan="5" class="modal-state-msg">Loading glossary...</td></tr>`;
    try {
        const res = await fetch(`${API_BASE}/api/glossary?industry=${encodeURIComponent(industry)}`, { credentials: 'include' });
        if (res.status === 401) {
            applyLoggedOutState();
            return;
        }
        const data = await res.json();
        if (!res.ok || !Array.isArray(data.terms)) {
            glossaryTableBody.innerHTML = `<tr><td colspan="5" class="modal-state-error">Failed to load glossary terms.</td></tr>`;
            return;
        }
        if (data.terms.length === 0) {
            glossaryTableBody.innerHTML = `<tr><td colspan="5" class="modal-state-msg">No terms defined for this vertical.</td></tr>`;
            return;
        }
        glossaryTableBody.innerHTML = '';
        data.terms.forEach((entry) => {
            const tr = document.createElement('tr');
            const badge = entry.is_custom
                ? `<span class="emo-badge emo-enthusiastic">${entry.overrides_default ? 'Override' : 'Custom'}</span>`
                : `<span class="emo-badge emo-neutral">Default</span>`;
            const actionsHtml = entry.is_custom
                ? `<button type="button" class="btn btn-secondary btn-sm glossary-edit-btn">Edit</button>
                   <button type="button" class="btn btn-danger btn-sm glossary-delete-btn">Delete</button>`
                : `<button type="button" class="btn btn-secondary btn-sm glossary-override-btn">Customize</button>`;
            tr.innerHTML = `
                <td class="cell-accent">${escapeHtml(entry.term)}</td>
                <td>${escapeHtml(entry.full_form)}</td>
                <td>${escapeHtml(entry.plain_english)}</td>
                <td>${badge}</td>
                <td class="cell-right">${actionsHtml}</td>`;
            if (entry.is_custom) {
                tr.querySelector('.glossary-edit-btn').addEventListener('click', () => {
                    glossaryEditId.value = String(entry.id);
                    glossaryTermInput.value = entry.term;
                    glossaryFullFormInput.value = entry.full_form;
                    glossaryDefInput.value = entry.plain_english;
                    glossarySaveBtn.textContent = 'Save Changes';
                    glossaryCancelEditBtn.style.display = 'inline-flex';
                    setGlossaryStatus('');
                });
                tr.querySelector('.glossary-delete-btn').addEventListener('click', async () => {
                    try {
                        const delRes = await fetch(`${API_BASE}/api/glossary/${entry.id}`, {
                            method: 'DELETE',
                            credentials: 'include'
                        });
                        if (delRes.ok) {
                            if (glossaryEditId.value === String(entry.id)) resetGlossaryForm();
                            setGlossaryStatus(`Deleted '${entry.term}'.`);
                            await loadGlossaryEntries();
                        }
                    } catch (err) {
                        setGlossaryStatus('Failed to delete term.', true);
                    }
                });
            } else {
                tr.querySelector('.glossary-override-btn').addEventListener('click', () => {
                    resetGlossaryForm();
                    glossaryTermInput.value = entry.term;
                    glossaryFullFormInput.value = entry.full_form;
                    glossaryDefInput.value = entry.plain_english;
                    setGlossaryStatus(`Editing a custom override for '${entry.term}'.`);
                });
            }
            glossaryTableBody.appendChild(tr);
        });
    } catch (err) {
        glossaryTableBody.innerHTML = `<tr><td colspan="5" class="modal-state-error">Could not reach server.</td></tr>`;
    }
}

openGlossaryBtn.addEventListener('click', () => {
    if (!currentUser) {
        authModal.classList.add('active');
        return;
    }
    const activeInd = (document.getElementById('industrySelect').value || 'manufacturing').replace(' ', '_');
    glossaryIndustrySelect.value = activeInd;
    resetGlossaryForm();
    setGlossaryStatus('');
    glossaryModal.classList.add('active');
    loadGlossaryEntries();
});
closeGlossaryModalBtn.addEventListener('click', () => {
    glossaryModal.classList.remove('active');
});
glossaryIndustrySelect.addEventListener('change', () => {
    resetGlossaryForm();
    setGlossaryStatus('');
    loadGlossaryEntries();
});
glossaryCancelEditBtn.addEventListener('click', () => {
    resetGlossaryForm();
    setGlossaryStatus('');
});
glossaryForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const editId = glossaryEditId.value.trim();
    const payload = {
        industry: glossaryIndustrySelect.value,
        term: glossaryTermInput.value.trim(),
        full_form: glossaryFullFormInput.value.trim() || glossaryTermInput.value.trim(),
        plain_english: glossaryDefInput.value.trim()
    };
    const url = editId ? `${API_BASE}/api/glossary/${editId}` : `${API_BASE}/api/glossary`;
    const method = editId ? 'PUT' : 'POST';
    try {
        const res = await fetch(url, {
            method,
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok || data.status === 'error') {
            setGlossaryStatus(data.message || 'Could not save term.', true);
            return;
        }
        resetGlossaryForm();
        setGlossaryStatus(editId ? `Updated '${payload.term}'.` : `Added '${payload.term}'.`);
        await loadGlossaryEntries();
    } catch (err) {
        setGlossaryStatus('Could not save term.', true);
    }
});
const authModal = document.getElementById('authModal');
const authForm = document.getElementById('authForm');
const authTabLogin = document.getElementById('authTabLogin');
const authTabRegister = document.getElementById('authTabRegister');
const authNameGroup = document.getElementById('authNameGroup');
const authNameInput = document.getElementById('authNameInput');
const authEmailInput = document.getElementById('authEmailInput');
const authPasswordInput = document.getElementById('authPasswordInput');
const authErrorMsg = document.getElementById('authErrorMsg');
const authSubmitBtn = document.getElementById('authSubmitBtn');
const authUserBadge = document.getElementById('authUserBadge');
const logoutBtn = document.getElementById('logoutBtn');
const openAuthBtn = document.getElementById('openAuthBtn');

function setAuthMode(mode) {
    authMode = mode;
    authErrorMsg.style.display = 'none';
    if (mode === 'register') {
        authTabRegister.classList.add('active');
        authTabLogin.classList.remove('active');
        authNameGroup.style.display = 'block';
        authSubmitBtn.textContent = 'Create Account';
    } else {
        authTabLogin.classList.add('active');
        authTabRegister.classList.remove('active');
        authNameGroup.style.display = 'none';
        authSubmitBtn.textContent = 'Sign In';
    }
}

authTabLogin.addEventListener('click', () => setAuthMode('login'));
authTabRegister.addEventListener('click', () => setAuthMode('register'));
openAuthBtn.addEventListener('click', () => {
    setAuthMode('login');
    authModal.classList.add('active');
});

function applyAuthenticatedUser(user) {
    currentUser = user;
    authModal.classList.remove('active');
    authUserBadge.textContent = user.email;
    if (userMenuLabel) userMenuLabel.textContent = user.name || user.email.split('@')[0];
    if (userMenuWrap) userMenuWrap.style.display = 'inline-flex';
    if (userMenuDropdown) userMenuDropdown.classList.remove('open');
    logoutBtn.style.display = 'inline-flex';
    openAuthBtn.style.display = 'none';
    const reportEmailEl = document.getElementById('reportEmail');
    if (reportEmailEl && !reportEmailEl.value) {
        reportEmailEl.value = user.email;
    }
    connectDashboardSocket();
    loadHistory();
}

function applyLoggedOutState() {
    currentUser = null;
    if (socket) {
        socket.disconnect();
    }
    resetLiveControls();
    resetDashboard();
    if (userMenuWrap) userMenuWrap.style.display = 'none';
    if (userMenuDropdown) userMenuDropdown.classList.remove('open');
    logoutBtn.style.display = 'none';
    openAuthBtn.style.display = 'inline-flex';
    document.getElementById('reportEmail').value = '';
    statusDot.className = 'status-dot';
    statusText.textContent = 'Sign In Required';
    historyTableBody.innerHTML = `<tr><td colspan="6" class="modal-state-msg">Sign in to view your meeting history.</td></tr>`;
    authModal.classList.add('active');
}

authForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    authErrorMsg.style.display = 'none';
    const endpoint = authMode === 'register' ? '/api/auth/register' : '/api/auth/login';
    const payload = {
        email: authEmailInput.value.trim(),
        password: authPasswordInput.value,
    };
    if (authMode === 'register') {
        payload.name = authNameInput.value.trim();
    }
    try {
        const res = await fetch(`${API_BASE}${endpoint}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (res.status === 401) {
            applyLoggedOutState();
            return;
        }
        if (!res.ok || data.status === 'error') {
            authErrorMsg.textContent = data.message || 'Authentication failed.';
            authErrorMsg.style.display = 'block';
            return;
        }
        authPasswordInput.value = '';
        applyAuthenticatedUser(data.user);
    } catch (err) {
        authErrorMsg.textContent = 'Could not reach server.';
        authErrorMsg.style.display = 'block';
    }
});

logoutBtn.addEventListener('click', async () => {
    try {
        await fetch(`${API_BASE}/api/auth/logout`, { method: 'POST', credentials: 'include' });
    } catch (e) {}
    applyLoggedOutState();
});

function connectDashboardSocket() {
    if (socket) {
        if (!socket.connected) socket.connect();
        return;
    }
    socket = io(API_BASE || undefined, { withCredentials: true });

    socket.on('connect', () => {
        console.log("Connected to VibeNote Socket Server!");
        statusDot.className = 'status-dot active';
        if (isLiveActive && currentSessionId) {
            socket.emit('join_room', { meeting_id: currentSessionId });
            socket.emit('join_session', { session_id: currentSessionId });
        } else {
            statusText.textContent = "Connected";
            syncActiveExtensionSession();
        }
    });

    socket.on('disconnect', () => {
        console.log("Disconnected from VibeNote Socket Server!");
        statusDot.className = 'status-dot';
        statusText.textContent = currentUser ? "Disconnected" : "Sign In Required";
    });

    socket.on('auth_error', (data) => {
        showToastNotification({ type: 'error', title: 'Authentication Error', message: data?.message || 'Unauthorized socket action.' });
    });

    socket.on('session_started', (data) => {
        if (data && data.mode === 'extension' && !isLiveActive && !currentSessionId) {
            console.log("Extension started a shared session:", data.session_id);
            attachToSharedSession(data);
        }
    });

    socket.on('session_ended', (data) => {
        if (data && currentSessionId && (data.session_id === currentSessionId || data.meeting_id === currentSessionId)) {
            console.log("Shared session ended:", currentSessionId);
            resetLiveControls();
        }
    });

    socket.on('transcript_line', (data) => {
        console.log("Received transcript line:", data);
        appendTranscriptBubble(data);
        appendInsightCard(data);
        updateTimelineChartData(data);
    });

    socket.on('speaker_stats_update', (data) => {
        if (data && Array.isArray(data.speaker_stats)) {
            if (data.speaker_roles) currentSpeakerRoles = data.speaker_roles;
            renderSpeakerStatsPanel(data.speaker_stats, data.meeting_id || currentSessionId || lastActiveMeetingId);
        }
    });

    socket.on('topics_update', (topics) => {
        console.log("Received topics update:", topics);
        renderTopicCloud(topics);
    });

    socket.on('final_report', (data) => {
        console.log("Received final report compilation:", data);
        renderFinalReport(data);
        progressContainer.style.display = 'none';
        if (isLiveActive) {
            resetLiveControls();
        }
    });

    socket.on('bot_notification', (data) => {
        showToastNotification(data);
        if (data && data.type === 'blocked') {
            statusText.textContent = 'Bot Blocked';
        }
    });

    socket.on('bot_error', (data) => {
        showToastNotification({ type: 'error', title: 'Meeting Bot Error', message: data.error || 'Bot failed.' });
        if (isLiveActive) {
            statusText.textContent = 'Bot Error';
        }
    });

    socket.on('upload_progress', (data) => {
        if (!data || !data.message) return;
        if (data.stage === 'diarization_warning') {
            showToastNotification({ type: 'lobby_timeout', title: 'Speaker Diarization Notice', message: data.message });
        } else if (data.stage === 'complete') {
            statusText.textContent = socket && socket.connected ? 'Connected' : 'Disconnected';
        } else {
            statusText.textContent = data.message;
        }
    });

    socket.on('processing_warning', (data) => {
        console.warn("Processing warning:", data);
        showWarningBanner(data.message || "Audio processing is behind.");
    });
}

async function attachToSharedSession(session) {
    if (!session || (!session.session_id && !session.meeting_id)) return;
    const sid = session.session_id || session.meeting_id;
    if (currentSessionId === sid && isLiveActive) return;

    resetDashboard();
    currentSessionId = sid;
    isLiveActive = true;
    socket.emit('join_room', { meeting_id: currentSessionId });
    socket.emit('join_session', { session_id: currentSessionId });

    statusDot.className = 'status-dot active';
    statusText.textContent = `Live (${session.platform || 'Chrome Extension'})`;
    startLiveBtn.style.display = 'none';
    uploadBtn.style.display = 'none';
    endBtn.style.display = 'inline-flex';

    // Backfill any lines already transcribed before dashboard joined
    try {
        const stateRes = await fetch(`${API_BASE}/api/state/${currentSessionId}`);
        if (stateRes.ok) {
            const stateData = await stateRes.json();
            if (Array.isArray(stateData.transcript) && stateData.transcript.length > 0) {
                stateData.transcript.forEach(line => {
                    appendTranscriptBubble(line);
                    appendInsightCard(line);
                    updateTimelineChartData(line);
                });
            }
            if (Array.isArray(stateData.topics) && stateData.topics.length > 0) {
                renderTopicCloud(stateData.topics);
            }
        }
    } catch (err) {
        console.warn("Could not backfill active session state:", err);
    }
}

async function syncActiveExtensionSession() {
    if (isLiveActive || currentSessionId) return;
    try {
        const res = await fetch(`${API_BASE}/api/sessions/active`);
        if (!res.ok) return;
        const data = await res.json();
        if (data.extension_session) {
            console.log("Attaching dashboard to active extension session:", data.extension_session.session_id);
            await attachToSharedSession(data.extension_session);
        }
    } catch (err) {
        console.warn("Failed to query active sessions:", err);
    }
}

function resetLiveControls() {
    stopMicCapture();
    endBtn.disabled = false;
    endBtn.style.display = 'none';
    endBtn.innerHTML = `<i class="fa-solid fa-circle-stop"></i> End Meeting`;
    startLiveBtn.style.display = 'inline-flex';
    uploadBtn.style.display = 'inline-flex';

    statusDot.className = socket && socket.connected ? 'status-dot active' : 'status-dot';
    statusText.textContent = socket && socket.connected ? "Connected" : (currentUser ? "Disconnected" : "Sign In Required");
    isLiveActive = false;
    currentSessionId = null;
}

function showToastNotification(data) {
    let container = document.getElementById('toast-container');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toast-container';
        container.style.cssText = 'position:fixed;top:20px;right:20px;z-index:9999;display:flex;flex-direction:column;gap:10px;max-width:380px;';
        document.body.appendChild(container);
    }
    const toast = document.createElement('div');
    toast.className = 'toast-item';
    if (data.type === 'error' || data.type === 'bot_abandoned') toast.classList.add('toast-error');
    else if (data.type === 'lobby_timeout') toast.classList.add('toast-warning');
    else if (data.type === 'admitted') toast.classList.add('toast-success');
    const title = escapeHtml(data.title || 'VibeNote');
    const msg = escapeHtml(data.message || '');
    toast.innerHTML = `<strong class="toast-title">${title}</strong><span>${msg}</span>`;
    container.appendChild(toast);
    setTimeout(() => toast.remove(), 8000);
}

function showWarningBanner(message) {
    let banner = document.getElementById('processingWarningBanner');
    if (!banner) {
        banner = document.createElement('div');
        banner.id = 'processingWarningBanner';
        banner.className = 'warning-banner';
        document.body.appendChild(banner);
    }
    banner.textContent = message;
    banner.style.display = 'block';
    clearTimeout(banner._hideTimer);
    banner._hideTimer = setTimeout(() => {
        banner.style.display = 'none';
    }, 6000);
}

function startMicCaptureCycle() {
    if (!isMicCapturing || !micStream || !currentSessionId) return;
    const recorder = new MediaRecorder(micStream, { mimeType: 'audio/webm' });
    const chunks = [];
    micRecorder = recorder;

    recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
            chunks.push(event.data);
        }
    };

    recorder.onstop = () => {
        if (chunks.length > 0 && currentSessionId && socket && socket.connected) {
            const blob = new Blob(chunks, { type: 'audio/webm' });
            if (blob.size > 0) {
                const reader = new FileReader();
                reader.onloadend = () => {
                    const base64Audio = (reader.result || '').split(',')[1];
                    if (base64Audio && currentSessionId) {
                        socket.emit('audio_chunk', {
                            session_id: currentSessionId,
                            chunk: base64Audio,
                            speaker: 'You'
                        });
                    }
                };
                reader.readAsDataURL(blob);
            }
        }
        if (!isMicCapturing && micStream) {
            micStream.getTracks().forEach(t => t.stop());
            micStream = null;
        }
    };

    recorder.start();
    micCycleTimer = setTimeout(() => {
        if (recorder.state !== 'inactive') {
            recorder.stop();
        }
        if (isMicCapturing) {
            startMicCaptureCycle();
        }
    }, 5000);
}

function stopMicCapture() {
    isMicCapturing = false;
    if (micCycleTimer) {
        clearTimeout(micCycleTimer);
        micCycleTimer = null;
    }
    if (micRecorder && micRecorder.state !== 'inactive') {
        micRecorder.stop();
    } else if (micStream) {
        micStream.getTracks().forEach(t => t.stop());
        micStream = null;
    }
}

// Button Click Handlers

// Start Live Capture (extension, mic, or bot mode)
startLiveBtn.addEventListener('click', async () => {
    const industry = document.getElementById('industrySelect').value;
    const mode = document.getElementById('modeSelect').value;
    const meetingUrl = document.getElementById('meetingUrl').value || window.location.href;
    const reportEmail = document.getElementById('reportEmail').value || null;
    
    // Create active meeting session on backend
    try {
        const res = await fetch(`${API_BASE}/api/join`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: meetingUrl, industry: industry, email: reportEmail, mode: mode })
        });
        const data = await res.json();
        if (res.status === 401) {
            applyLoggedOutState();
            return;
        }
        if (!res.ok || data.status === 'error') {
            showToastNotification({ type: 'error', title: 'Session Error', message: data.message || 'Failed to start session' });
            return;
        }
        
        if (data.meeting_id) {
            resetDashboard();
            currentSessionId = data.meeting_id;
            socket.emit('join_room', { meeting_id: currentSessionId });
            socket.emit('join_session', { session_id: currentSessionId });
            console.log("Session Joined:", currentSessionId, "mode:", mode);
            
            isLiveActive = true;
            statusDot.className = 'status-dot active';
            statusText.textContent = `Live (${data.platform})`;
            
            startLiveBtn.style.display = 'none';
            uploadBtn.style.display = 'none';
            endBtn.style.display = 'inline-flex';
            
            if (mode === 'mic') {
                if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
                    showToastNotification({ type: 'error', title: 'Microphone Unavailable', message: 'Microphone capture is not supported in this browser context.' });
                    endBtn.click();
                    return;
                }
                try {
                    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
                    isMicCapturing = true;
                    startMicCaptureCycle();
                } catch (micErr) {
                    console.error("Microphone access denied:", micErr);
                    const errMsg = micErr && (micErr.name === 'NotAllowedError' || micErr.name === 'PermissionDeniedError')
                        ? 'Microphone permission was denied. Please allow microphone access in your browser settings and try again.'
                        : micErr && micErr.name === 'NotFoundError'
                            ? 'No microphone device was found on this system.'
                            : `Could not access microphone: ${micErr.message || micErr}`;
                    showToastNotification({ type: 'error', title: 'Microphone Error', message: errMsg });
                    statusText.textContent = 'Microphone Denied';
                    // End the empty backend session cleanly without showing a fake report
                    const sidToClose = currentSessionId;
                    resetLiveControls();
                    if (sidToClose) {
                        fetch(`${API_BASE}/api/end`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ session_id: sidToClose })
                        }).catch(() => {});
                    }
                }
            } else if (mode === 'extension') {
                // Show modal instruction for Chrome extension
                document.getElementById('instructionModal').classList.add('active');
            }
        }
    } catch (err) {
        console.error("Failed to start session on backend:", err);
        showToastNotification({ type: 'error', title: 'Connection Error', message: 'Failed to connect to backend server.' });
    }
});

// Close Instructions Modal
document.getElementById('closeModalBtn').addEventListener('click', () => {
    document.getElementById('instructionModal').classList.remove('active');
});

// End Meeting Action
endBtn.addEventListener('click', async () => {
    if (!currentSessionId) return;
    
    stopMicCapture();
    endBtn.disabled = true;
    endBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Finalizing...`;
    
    try {
        const res = await fetch(`${API_BASE}/api/end`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: currentSessionId })
        });
        const data = await res.json();
        
        renderFinalReport(data);
    } catch (err) {
        console.error("Failed to end session:", err);
    } finally {
        resetLiveControls();
    }
});

// Upload Trigger
uploadBtn.addEventListener('click', () => {
    audioFileInput.click();
});

audioFileInput.addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const industry = document.getElementById('industrySelect').value;
    const reportEmail = document.getElementById('reportEmail').value.trim();
    const formData = new FormData();
    formData.append('file', file);
    formData.append('industry', industry);
    if (reportEmail) {
        formData.append('email', reportEmail);
    }

    // Clean UI
    resetDashboard();
    progressContainer.style.display = 'block';

    try {
        const res = await fetch(`${API_BASE}/api/upload`, {
            method: 'POST',
            body: formData
        });
        const data = await res.json();
        
        if (data.session_id) {
            currentSessionId = data.session_id;
            socket.emit('join_room', { meeting_id: currentSessionId });
            socket.emit('join_session', { session_id: currentSessionId });
            console.log("Joined socket room for file upload processing:", currentSessionId);
        }
    } catch (err) {
        console.error("Error uploading file:", err);
        progressContainer.style.display = 'none';
    }
});

// UI Modifiers & Helpers

function resetDashboard() {
    transcriptFeed.innerHTML = `
        <div class="empty-placeholder" id="transcriptPlaceholder">
            <i class="fa-solid fa-ear-listen"></i>
            <span>Awaiting incoming audio stream or uploaded recording...</span>
        </div>`;
    topicCloud.innerHTML = '';
    insightsFeed.innerHTML = `
        <div class="empty-placeholder" id="insightsPlaceholder">
            <i class="fa-solid fa-wand-magic-sparkles"></i>
            <span>Line-by-line insights will appear here...</span>
        </div>`;
    speakersTableContainer.innerHTML = `
        <div class="empty-placeholder" id="speakersPlaceholder">
            <i class="fa-solid fa-user-group"></i>
            <span>Speaker stats and roles will appear once dialogue begins...</span>
        </div>`;
    suggestRolesBtn.style.display = 'none';
    currentSpeakerRoles = {};
    reportPanel.style.display = 'none';
    const reportContainer = document.getElementById('reportStructuredContainer');
    if (reportContainer) {
        reportContainer.innerHTML = `
            <div class="empty-placeholder" id="reportEmptyPlaceholder">
                <i class="fa-solid fa-file-signature"></i>
                <span>End a meeting or upload a recording to view the executive report.</span>
            </div>`;
    }
    
    // Reset state
    speakerData = {};
    timestamps = [];
    linesCount = 0;
    
    if (timelineChart) {
        timelineChart.destroy();
        timelineChart = null;
    }
    
    chartPlaceholder.style.display = 'flex';
    topicsPlaceholder.style.display = 'flex';
    topicCloud.appendChild(topicsPlaceholder);
}

// Add line to transcript feed (Prepended at top)
function appendTranscriptBubble(line) {
    const ph = document.getElementById('transcriptPlaceholder');
    if (ph) ph.remove();

    const bubble = document.createElement('div');
    bubble.className = 'transcript-bubble';
    const emotion = line.emotion || 'Neutral';
    const emoClass = String(emotion).toLowerCase().replace(/[^a-z0-9_-]/g, '');
    bubble.style.borderLeftColor = getEmotionColor(emotion);

    let jargonTerms = line.jargon_terms;
    if (typeof jargonTerms === 'string') {
        try { jargonTerms = JSON.parse(jargonTerms); } catch (e) { jargonTerms = []; }
    }
    const enrichedText = renderEnrichedText(line.text || '', jargonTerms);
    const roleLabel = line.role || currentSpeakerRoles[line.speaker] || '';
    const roleBadge = roleLabel
        ? ` <span class="role-badge">${escapeHtml(roleLabel)}</span>`
        : '';

    bubble.innerHTML = `
        <div class="bubble-meta">
            <div>
                <span class="speaker-name">${escapeHtml(line.speaker || 'Speaker')}</span>${roleBadge}
                <span class="emo-badge emo-${emoClass}">${escapeHtml(emotion)}</span>
            </div>
            <span class="bubble-timestamp">${escapeHtml(line.timestamp || '')}</span>
        </div>
        <div class="bubble-text">${enrichedText}</div>
    `;

    // Prepend new dialogue cards at the top
    transcriptFeed.insertBefore(bubble, transcriptFeed.firstChild);
}

function appendInsightCard(line) {
    if (!line || !line.insight || !String(line.insight).trim()) return;
    const ph = document.getElementById('insightsPlaceholder');
    if (ph) ph.remove();

    const card = document.createElement('div');
    card.className = 'transcript-bubble';
    const emotion = line.emotion || 'Neutral';
    const emoClass = String(emotion).toLowerCase().replace(/[^a-z0-9_-]/g, '');
    card.style.borderLeftColor = getEmotionColor(emotion);
    card.innerHTML = `
        <div class="bubble-meta">
            <div>
                <span class="speaker-name">${escapeHtml(line.speaker || 'Speaker')}</span>
                <span class="emo-badge emo-${emoClass}">${escapeHtml(emotion)}</span>
            </div>
            <span class="bubble-timestamp">${escapeHtml(line.timestamp || '')}</span>
        </div>
        <div class="bubble-text insight-text">${escapeHtml(line.insight)}</div>
    `;
    insightsFeed.insertBefore(card, insightsFeed.firstChild);
}

function renderSpeakerStatsPanel(stats, meetingId) {
    if (meetingId) lastActiveMeetingId = meetingId;
    const activeMid = meetingId || currentSessionId || lastActiveMeetingId;

    if (!Array.isArray(stats) || stats.length === 0) {
        speakersTableContainer.innerHTML = `
            <div class="empty-placeholder" id="speakersPlaceholder">
                <i class="fa-solid fa-user-group"></i>
                <span>Speaker stats and roles will appear once dialogue begins...</span>
            </div>`;
        suggestRolesBtn.style.display = 'none';
        return;
    }

    if (activeMid) {
        suggestRolesBtn.style.display = 'inline-flex';
    }

    const rowsHtml = stats.map((s) => {
        const speakerName = s.speaker || 'Speaker';
        const currentRole = s.role || currentSpeakerRoles[speakerName] || '';
        if (currentRole) currentSpeakerRoles[speakerName] = currentRole;
        const suggested = s.suggested_role ? ` (Suggested: ${escapeHtml(s.suggested_role)})` : '';
        const domEmo = s.dominant_emotion || 'Neutral';
        const emoClass = String(domEmo).toLowerCase().replace(/[^a-z0-9_-]/g, '');
        const trendSummary = Array.isArray(s.emotion_trend) && s.emotion_trend.length > 0
            ? escapeHtml(s.emotion_trend.slice(-4).join(' -> '))
            : escapeHtml(domEmo);

        const sharePct = Math.max(0, Math.min(100, Number(s.share_pct || 0)));

        return `
            <div class="speaker-row">
                <div class="speaker-row-top">
                    <span class="speaker-row-name" title="${escapeHtml(speakerName)}">${escapeHtml(speakerName)}</span>
                    <select class="select select-sm speaker-role-select" data-speaker="${escapeHtml(speakerName)}" aria-label="Role for ${escapeHtml(speakerName)}">
                        <option value="">Unassigned${suggested}</option>
                        <option value="Sales" ${currentRole === 'Sales' ? 'selected' : ''}>Sales</option>
                        <option value="Client" ${currentRole === 'Client' ? 'selected' : ''}>Client</option>
                        <option value="Other" ${currentRole === 'Other' ? 'selected' : ''}>Other</option>
                    </select>
                </div>
                <div class="speaker-share-track">
                    <div class="speaker-share-fill" style="width: ${sharePct.toFixed(1)}%;"></div>
                </div>
                <div class="speaker-row-meta">
                    <span>${escapeHtml(formatTalkDuration(s.talk_time_sec))} · ${Number(s.line_count || 0)} lines · ${sharePct.toFixed(1)}%</span>
                    <span class="emo-badge emo-${emoClass}">${escapeHtml(domEmo)}</span>
                </div>
            </div>`;
    }).join('');

    speakersTableContainer.innerHTML = rowsHtml;

    speakersTableContainer.querySelectorAll('.speaker-role-select').forEach((sel) => {
        sel.addEventListener('change', async () => {
            const targetMid = currentSessionId || lastActiveMeetingId;
            if (!targetMid) return;
            const updatedRoles = {};
            speakersTableContainer.querySelectorAll('.speaker-role-select').forEach((el) => {
                if (el.value) updatedRoles[el.dataset.speaker] = el.value;
            });
            currentSpeakerRoles = updatedRoles;
            try {
                const res = await fetch(`${API_BASE}/api/meeting/${encodeURIComponent(targetMid)}/roles`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'include',
                    body: JSON.stringify({ roles: updatedRoles })
                });
                if (res.ok) {
                    const payload = await res.json();
                    if (payload.speaker_roles) currentSpeakerRoles = payload.speaker_roles;
                    if (Array.isArray(payload.speaker_stats)) {
                        renderSpeakerStatsPanel(payload.speaker_stats, targetMid);
                    }
                }
            } catch (err) {
                console.warn('Failed to save speaker roles:', err);
            }
        });
    });
}

suggestRolesBtn.addEventListener('click', async () => {
    const targetMid = currentSessionId || lastActiveMeetingId;
    if (!targetMid) return;
    suggestRolesBtn.disabled = true;
    suggestRolesBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Suggesting...`;
    try {
        const res = await fetch(`${API_BASE}/api/meeting/${encodeURIComponent(targetMid)}/roles/suggest`, {
            method: 'POST',
            credentials: 'include'
        });
        const payload = await res.json();
        if (!res.ok) {
            showToastNotification({ type: 'error', title: 'Role Suggestion Failed', message: payload.message || 'Could not suggest speaker roles.' });
        } else {
            if (payload.speaker_roles) currentSpeakerRoles = payload.speaker_roles;
            if (Array.isArray(payload.speaker_stats)) {
                renderSpeakerStatsPanel(payload.speaker_stats, targetMid);
            }
            if (!payload.suggested_roles || Object.keys(payload.suggested_roles).length === 0) {
                showToastNotification({ type: 'lobby_timeout', title: 'No Suggestions Returned', message: 'LLM role suggestion is unavailable or returned no roles. You can select roles manually.' });
            }
        }
    } catch (err) {
        showToastNotification({ type: 'error', title: 'Role Suggestion Error', message: 'Could not reach server.' });
    } finally {
        suggestRolesBtn.disabled = false;
        suggestRolesBtn.innerHTML = `<i class="fa-solid fa-wand-magic-sparkles"></i> Suggest Roles`;
    }
});

// Map emotion strings to color codes
function getEmotionColor(emotion) {
    switch(emotion) {
        case 'Positive': return '#10b981';
        case 'Negative': return '#ef4444';
        case 'Hesitant': return '#f59e0b';
        case 'Confused': return '#8b5cf6';
        case 'Enthusiastic': return '#3b82f6';
        default: return '#6b7280';
    }
}

// Map emotion strings to numerical scores for chart mapping
function getEmotionScore(emotion) {
    switch(emotion) {
        case 'Enthusiastic': return 1.0;
        case 'Positive': return 0.7;
        case 'Neutral': return 0.0;
        case 'Hesitant': return -0.3;
        case 'Confused': return -0.6;
        case 'Negative': return -1.0;
        default: return 0.0;
    }
}

// Render real-time timeline line chart using Chart.js
function updateTimelineChartData(line) {
    // Hide chart placeholder
    if (chartPlaceholder) {
        chartPlaceholder.style.display = 'none';
    }

    const speaker = line.speaker;
    const score = getEmotionScore(line.emotion);
    linesCount++;

    // Create timestamp array
    timestamps.push(line.timestamp || `${linesCount}`);

    // Initialize timeline chart if not existing
    if (!timelineChart) {
        const ctx = document.getElementById('emotionTimelineChart').getContext('2d');
        timelineChart = new Chart(ctx, {
            type: 'line',
            data: {
                labels: timestamps,
                datasets: []
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: {
                    y: {
                        min: -1.2,
                        max: 1.2,
                        grid: { color: 'rgba(255, 255, 255, 0.05)' },
                        ticks: { color: '#9ca3af' }
                    },
                    x: {
                        grid: { display: false },
                        ticks: { color: '#9ca3af', maxRotation: 0, maxTicksLimit: 8 }
                    }
                },
                plugins: {
                    legend: {
                        position: 'top',
                        labels: { color: '#f3f4f6', boxWidth: 10, font: { size: 12 } }
                    }
                }
            }
        });
    }

    // Register speaker dataset if new
    if (!speakerData[speaker]) {
        const color = getRandomColor();
        speakerData[speaker] = Array(timestamps.length - 1).fill(null); // align with current length
        
        timelineChart.data.datasets.push({
            label: speaker,
            data: speakerData[speaker],
            borderColor: color,
            backgroundColor: color + '22',
            borderWidth: 2,
            pointRadius: 2,
            tension: 0.35,
            fill: false,
            spanGaps: true
        });
    }

    // Insert score to targets
    for (let dataset of timelineChart.data.datasets) {
        if (dataset.label === speaker) {
            dataset.data.push(score);
        } else {
            // Fill gaps for other speakers to maintain timeline alignments
            dataset.data.push(null);
        }
    }

    timelineChart.data.labels = timestamps;
    timelineChart.update();
}

// Generate dynamic chart color schemes
function getRandomColor() {
    const colors = ['#8b5cf6', '#06b6d4', '#10b981', '#fbbf24', '#f43f5e', '#3b82f6'];
    const idx = Object.keys(speakerData).length % colors.length;
    return colors[idx];
}

// Render topic cloud
function renderTopicCloud(topics) {
    if (topicsPlaceholder) {
        topicsPlaceholder.remove();
    }

    // Flush old cloud
    topicCloud.innerHTML = '';

    topics.forEach((topic, idx) => {
        const tag = document.createElement('span');
        tag.className = 'topic-tag';
        
        // If it's a string, format it
        const text = typeof topic === 'object' ? topic.text : topic;
        const value = typeof topic === 'object' ? topic.value : (100 - idx * 8);

        tag.textContent = text;
        // Scale tag sizing based on priority value
        const fontSize = 12 + (value / 100) * 10;
        tag.style.fontSize = `${fontSize}px`;
        
        // Assign glowing border spectrum
        const hue = 190 + (idx * 25) % 90;
        tag.style.borderColor = `hsla(${hue}, 80%, 50%, 0.3)`;

        topicCloud.appendChild(tag);
    });
}

function parseJsonField(val, fallback) {
    if (val == null) return fallback;
    if (typeof val === 'string') {
        const trimmed = val.trim();
        if (!trimmed) return fallback;
        if ((trimmed.startsWith('[') && trimmed.endsWith(']')) || (trimmed.startsWith('{') && trimmed.endsWith('}'))) {
            try {
                return JSON.parse(trimmed);
            } catch (e) {
                return fallback;
            }
        }
        return fallback;
    }
    return val;
}

// Render structured JSON report identically across Live View and History Modal
function buildStructuredReportHtml(rawData, options = {}) {
    const data = rawData || {};
    const reportObj = (data.report && typeof data.report === 'object') ? data.report : {};
    const summaryText = data.summary || data.summary_text || reportObj.summary || '';
    const warningHtml = data.diarization_warning
        ? `<div class="diarization-warning"><strong>Speaker Diarization Unavailable:</strong> ${escapeHtml(data.diarization_warning)}</div>`
        : '';

    const summaryIdAttr = options.summaryId ? ` id="${escapeHtml(options.summaryId)}"` : '';
    const decisionsIdAttr = options.decisionsId ? ` id="${escapeHtml(options.decisionsId)}"` : '';
    const actionsBodyIdAttr = options.actionsBodyId ? ` id="${escapeHtml(options.actionsBodyId)}"` : '';

    if (data.status === 'no_speech' || (!summaryText && (!data.transcript || data.transcript.length === 0))) {
        const msg = data.message || 'No speech detected.';
        return `
            <div class="report-grid">
                <div class="summary-content"${summaryIdAttr}>
                    <h3>Executive Summary</h3>
                    ${warningHtml}
                    <p class="text-muted-note">${escapeHtml(msg)}</p>
                </div>
                <div>
                    <div class="decisions-box"${decisionsIdAttr}>
                        <h3>Decisions Recorded</h3>
                        <p class="text-muted-note">No decisions recorded.</p>
                    </div>
                    <div class="panel-title"><i class="fa-solid fa-list-check"></i> Delegated Action Items</div>
                    <div class="actions-table-wrapper">
                        <table>
                            <thead>
                                <tr><th>Owner</th><th>Task Description</th><th>Deadline</th></tr>
                            </thead>
                            <tbody${actionsBodyIdAttr}>
                                <tr><td colspan="3" class="cell-center cell-muted">No action items recorded.</td></tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>`;
    }

    const overallSentiment = data.overall_sentiment || reportObj.overall_sentiment || 'Neutral';
    const sentimentClass = String(overallSentiment).toLowerCase().replace(/[^a-z0-9_-]/g, '') || 'neutral';

    const rawTopics = data.key_topics !== undefined ? data.key_topics : (reportObj.key_topics !== undefined ? reportObj.key_topics : data.topics);
    let topics = parseJsonField(rawTopics, Array.isArray(rawTopics) ? rawTopics : []);
    if (!Array.isArray(topics)) topics = [];

    const rawDecisions = data.decisions !== undefined ? data.decisions : reportObj.decisions;
    let decisions = parseJsonField(rawDecisions, Array.isArray(rawDecisions) ? rawDecisions : []);
    if (!Array.isArray(decisions)) {
        decisions = typeof rawDecisions === 'string' && rawDecisions.trim() ? [rawDecisions.trim()] : [];
    }

    const rawActions = data.action_items !== undefined ? data.action_items : reportObj.action_items;
    let actions = parseJsonField(rawActions, Array.isArray(rawActions) ? rawActions : []);
    if (!Array.isArray(actions)) actions = [];

    const rawEmotional = data.emotional_insights !== undefined ? data.emotional_insights : reportObj.emotional_insights;
    let emotionalInsights = parseJsonField(rawEmotional, rawEmotional);

    const rawStats = data.speaker_stats !== undefined ? data.speaker_stats : reportObj.speaker_stats;
    let speakerStats = parseJsonField(rawStats, Array.isArray(rawStats) ? rawStats : []);
    if (!Array.isArray(speakerStats)) speakerStats = [];

    const topicsHtml = topics.length > 0
        ? topics.map((t) => {
            const label = typeof t === 'object' ? (t.text || t.topic || '') : t;
            return `<span class="topic-tag">${escapeHtml(label)}</span>`;
        }).join('')
        : `<span class="text-muted-note">No key topics extracted.</span>`;

    const decisionsHtml = decisions.length > 0
        ? `<ul>${decisions.map((d) => `<li>${escapeHtml(d)}</li>`).join('')}</ul>`
        : `<ul><li class="cell-muted">No strategic decisions recorded.</li></ul>`;

    let emotionalHtml = `<p class="text-muted-note">No emotional insights generated.</p>`;
    if (Array.isArray(emotionalInsights) && emotionalInsights.length > 0) {
        emotionalHtml = `<ul class="report-list">${emotionalInsights.map((e) => `<li>${escapeHtml(e)}</li>`).join('')}</ul>`;
    } else if (typeof emotionalInsights === 'string' && emotionalInsights.trim()) {
        emotionalHtml = `<p class="report-body-text">${escapeHtml(emotionalInsights).replace(/\n/g, '<br>')}</p>`;
    }

    const actionsRowsHtml = actions.length > 0
        ? actions.map((act) => {
            const owner = act && typeof act === 'object' ? (act.owner || 'Unassigned') : 'Unassigned';
            const task = act && typeof act === 'object' ? (act.task || '') : String(act || '');
            const deadline = act && typeof act === 'object' ? (act.deadline || 'TBD') : 'TBD';
            return `
                <tr>
                    <td class="cell-accent">${escapeHtml(owner)}</td>
                    <td>${escapeHtml(task)}</td>
                    <td class="cell-deadline">${escapeHtml(deadline)}</td>
                </tr>`;
        }).join('')
        : `<tr><td colspan="3" class="cell-center cell-muted">No action items assigned.</td></tr>`;

    const speakerRowsHtml = speakerStats.length > 0
        ? `<div class="panel-title report-section-block"><i class="fa-solid fa-users"></i> Speaker Breakdown</div>
           <div class="actions-table-wrapper">
               <table>
                   <thead>
                       <tr>
                           <th>Speaker</th>
                           <th>Role</th>
                           <th>Talk Time</th>
                           <th>Lines</th>
                           <th>Share</th>
                           <th>Emotion Trend</th>
                       </tr>
                   </thead>
                   <tbody>
                       ${speakerStats.map((s) => `
                           <tr>
                               <td class="cell-strong">${escapeHtml(s.speaker || 'Speaker')}</td>
                               <td>${escapeHtml(s.role || 'Unassigned')}</td>
                               <td>${escapeHtml(formatTalkDuration(s.talk_time_sec))}</td>
                               <td>${Number(s.line_count || 0)}</td>
                               <td>${Number(s.share_pct || 0).toFixed(1)}%</td>
                               <td>${escapeHtml(s.dominant_emotion || 'Neutral')}</td>
                           </tr>`).join('')}
                   </tbody>
               </table>
           </div>`
        : '';

    return `
        <div class="report-shell">
            <div class="report-top-band">
                <div class="report-top-row">
                    <h3 class="panel-subtitle" style="margin:0;">Overall Sentiment &amp; Key Topics</h3>
                    <span class="emo-badge emo-${sentimentClass}">Overall: ${escapeHtml(overallSentiment)}</span>
                </div>
                ${warningHtml}
                <div class="topic-tags-wrap">${topicsHtml}</div>
            </div>

            <div class="report-columns">
                <div class="report-col-scroll">
                    <div class="summary-content"${summaryIdAttr}>
                        <h3>Executive Summary</h3>
                        <div class="report-body-text">${escapeHtml(summaryText || 'No summary generated.').replace(/\n/g, '<br>')}</div>
                    </div>
                    <div class="summary-content">
                        <h3>Emotional Insights</h3>
                        ${emotionalHtml}
                    </div>
                </div>

                <div class="report-col-scroll">
                    <div class="decisions-box"${decisionsIdAttr}>
                        <h3>Decisions Recorded</h3>
                        ${decisionsHtml}
                    </div>

                    <div class="panel-title"><i class="fa-solid fa-list-check"></i> Delegated Action Items</div>
                    <div class="actions-table-wrapper">
                        <table class="data-table">
                            <thead>
                                <tr>
                                    <th>Owner</th>
                                    <th>Task Description</th>
                                    <th>Deadline</th>
                                </tr>
                            </thead>
                            <tbody${actionsBodyIdAttr}>
                                ${actionsRowsHtml}
                            </tbody>
                        </table>
                    </div>
                    ${speakerRowsHtml}
                </div>
            </div>
        </div>`;
}

// Render post-meeting summary report
function renderFinalReport(data) {
    reportPanel.style.display = 'block';
    const reportContainer = document.getElementById('reportStructuredContainer');
    if (data && (data.meeting_id || data.session_id)) {
        lastActiveMeetingId = data.meeting_id || data.session_id;
    }
    if (data && data.speaker_roles) {
        currentSpeakerRoles = data.speaker_roles;
    }

    reportContainer.innerHTML = buildStructuredReportHtml(data, {
        summaryId: 'reportSummary',
        decisionsId: 'reportDecisions',
        actionsBodyId: 'actionsTableBody'
    });
    switchTab('report');

    if (Array.isArray(data?.speaker_stats)) {
        renderSpeakerStatsPanel(data.speaker_stats, data.meeting_id || data.session_id || lastActiveMeetingId);
    }

    // Load complete transcript, insights, chart data, and word clouds from structured report
    if (data && Array.isArray(data.transcript) && data.transcript.length > 0) {
        transcriptFeed.innerHTML = '';
        insightsFeed.innerHTML = '';
        let hasInsights = false;
        data.transcript.forEach(bubble => {
            appendTranscriptBubble(bubble);
            if (bubble.insight && String(bubble.insight).trim()) {
                appendInsightCard(bubble);
                hasInsights = true;
            }
        });
        if (!hasInsights) {
            insightsFeed.innerHTML = `
                <div class="empty-placeholder" id="insightsPlaceholder">
                    <i class="fa-solid fa-wand-magic-sparkles"></i>
                    <span>Line-by-line insights will appear here...</span>
                </div>`;
        }
    }

    const reportTopics = (data && data.topics && data.topics.length > 0)
        ? data.topics
        : (data && Array.isArray(data.key_topics) ? data.key_topics : []);
    if (reportTopics.length > 0) {
        renderTopicCloud(reportTopics);
    }

    // Re-render timeline chart with static report coordinates
    if (data && Array.isArray(data.transcript) && data.transcript.length > 0) {
        speakerData = {};
        timestamps = [];
        linesCount = 0;
        if (timelineChart) {
            timelineChart.destroy();
            timelineChart = null;
        }
        data.transcript.forEach(bubble => updateTimelineChartData(bubble));
    }

    // Smooth scroll to summary report
    reportPanel.scrollIntoView({ behavior: 'smooth' });
}

// Tab Switching: Live, Report, History + Header Popovers & Bot URL visibility
function switchTab(tabName) {
    tabLiveBtn.classList.toggle('active', tabName === 'live');
    if (tabReportBtn) tabReportBtn.classList.toggle('active', tabName === 'report');
    tabHistoryBtn.classList.toggle('active', tabName === 'history');

    if (liveToolbar) liveToolbar.style.display = tabName === 'live' ? 'flex' : 'none';
    liveWorkspace.style.display = tabName === 'live' ? 'grid' : 'none';
    if (reportWorkspace) reportWorkspace.style.display = tabName === 'report' ? 'block' : 'none';
    historyWorkspace.style.display = tabName === 'history' ? 'block' : 'none';

    if (tabName === 'history') {
        loadHistory();
    }
}

tabLiveBtn.addEventListener('click', () => switchTab('live'));
if (tabReportBtn) tabReportBtn.addEventListener('click', () => switchTab('report'));
tabHistoryBtn.addEventListener('click', () => switchTab('history'));

// Compact (<1300px) analytics tab switcher (Speakers / Topics / Insights)
const compactAnalyticsTabs = document.getElementById('compactAnalyticsTabs');
if (compactAnalyticsTabs) {
    const compactPanelIds = ['speakersPanel', 'topicsPanel', 'insightsPanel'];
    compactAnalyticsTabs.querySelectorAll('[data-compact-panel]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const targetId = btn.getAttribute('data-compact-panel');
            compactAnalyticsTabs.querySelectorAll('[data-compact-panel]').forEach((b) => b.classList.toggle('active', b === btn));
            compactPanelIds.forEach((pid) => {
                const el = document.getElementById(pid);
                if (el) el.classList.toggle('is-compact-active', pid === targetId);
            });
        });
    });
}

// Keep Chart.js synced with panel resizes
const chartBoxEl = document.getElementById('chartBox');
if (chartBoxEl && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => {
        if (timelineChart) timelineChart.resize();
    }).observe(chartBoxEl);
}

function syncMeetingUrlVisibility() {
    if (!meetingUrlGroup || !modeSelectEl) return;
    meetingUrlGroup.style.display = modeSelectEl.value === 'bot' ? 'inline-flex' : 'none';
}
if (modeSelectEl) {
    modeSelectEl.addEventListener('change', syncMeetingUrlVisibility);
    syncMeetingUrlVisibility();
}

if (sessionSettingsBtn && sessionSettingsPopover) {
    sessionSettingsBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = sessionSettingsPopover.classList.toggle('open');
        sessionSettingsBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    });
}

if (userMenuBtn && userMenuDropdown) {
    userMenuBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = userMenuDropdown.classList.toggle('open');
        userMenuBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    });
}

document.addEventListener('click', (e) => {
    if (sessionSettingsPopover && sessionSettingsBtn && !sessionSettingsPopover.contains(e.target) && e.target !== sessionSettingsBtn) {
        sessionSettingsPopover.classList.remove('open');
        sessionSettingsBtn.setAttribute('aria-expanded', 'false');
    }
    if (userMenuDropdown && userMenuBtn && !userMenuDropdown.contains(e.target) && e.target !== userMenuBtn) {
        userMenuDropdown.classList.remove('open');
        userMenuBtn.setAttribute('aria-expanded', 'false');
    }
});

document.addEventListener('keydown', (e) => {
    const activeModal = document.querySelector('.modal-overlay.active');
    if (e.key === 'Escape') {
        if (sessionSettingsPopover) sessionSettingsPopover.classList.remove('open');
        if (userMenuDropdown) userMenuDropdown.classList.remove('open');
        if (activeModal && (activeModal.id !== 'authModal' || currentUser)) {
            activeModal.classList.remove('active');
            if (window._lastDialogTrigger && typeof window._lastDialogTrigger.focus === 'function') {
                window._lastDialogTrigger.focus();
                window._lastDialogTrigger = null;
            }
        }
        return;
    }
    if (e.key === 'Tab' && activeModal) {
        const focusables = Array.from(activeModal.querySelectorAll('button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'))
            .filter(el => el.offsetParent !== null);
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
            e.preventDefault();
            last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
            e.preventDefault();
            first.focus();
        }
    }
});

// Track trigger element whenever a dialog opens
document.addEventListener('click', (e) => {
    const opener = e.target.closest ? e.target.closest('#openGlossaryBtn, #openAuthBtn, .history-summary-btn, .history-transcript-btn') : null;
    if (opener) {
        window._lastDialogTrigger = opener;
    }
});

let allHistoryMeetings = [];
const historySearchInput = document.getElementById('historySearchInput');
const historyIndustryFilter = document.getElementById('historyIndustryFilter');
const historySentimentFilter = document.getElementById('historySentimentFilter');

function renderHistoryRows() {
    const q = (historySearchInput ? historySearchInput.value : '').trim().toLowerCase();
    const indFilter = (historyIndustryFilter ? historyIndustryFilter.value : '').trim().toLowerCase();
    const sentFilter = (historySentimentFilter ? historySentimentFilter.value : '').trim().toLowerCase();

    const filtered = allHistoryMeetings.filter(m => {
        const ind = (m.industry || '').toLowerCase();
        const sent = (m.overall_sentiment || '').toLowerCase();
        const plat = (m.platform || '').toLowerCase();
        const mid = (m.meeting_id || '').toLowerCase();
        if (indFilter && ind !== indFilter) return false;
        if (sentFilter && !sent.includes(sentFilter)) return false;
        if (q && !ind.includes(q) && !sent.includes(q) && !plat.includes(q) && !mid.includes(q)) return false;
        return true;
    });

    if (filtered.length === 0) {
        historyTableBody.innerHTML = `
            <tr>
                <td colspan="6" class="modal-state-msg">${allHistoryMeetings.length === 0 ? 'No archived meetings found.' : 'No meetings match the current filters.'}</td>
            </tr>
        `;
        return;
    }

    historyTableBody.innerHTML = '';
    filtered.forEach(m => {
        const tr = document.createElement('tr');
        const parsedCreated = parseUtcTimestamp(m.created_at);
        const dateStr = parsedCreated ? parsedCreated.toLocaleString() : 'N/A';
        const duration = formatDuration(m.created_at, m.ended_at);
        const sentiment = m.overall_sentiment || 'N/A';

        let sentimentClass = 'emo-neutral';
        if (sentiment.toLowerCase().includes('positive') || sentiment.toLowerCase().includes('enthusiastic')) {
            sentimentClass = 'emo-positive';
        } else if (sentiment.toLowerCase().includes('negative')) {
            sentimentClass = 'emo-negative';
        } else if (sentiment.toLowerCase().includes('hesitant')) {
            sentimentClass = 'emo-hesitant';
        } else if (sentiment.toLowerCase().includes('confused')) {
            sentimentClass = 'emo-confused';
        }

        const safeMid = escapeHtml(m.meeting_id || '');
        tr.innerHTML = `
            <td>${escapeHtml(dateStr)}</td>
            <td><i class="fa-solid fa-circle-nodes"></i> ${escapeHtml(m.platform || 'Unknown')}</td>
            <td class="cell-capitalize">${escapeHtml(m.industry || 'Manufacturing')}</td>
            <td>${escapeHtml(duration)}</td>
            <td><span class="emo-badge ${sentimentClass}">${escapeHtml(sentiment)}</span></td>
            <td class="cell-center">
                <button class="btn btn-secondary btn-sm history-summary-btn" data-meeting-id="${safeMid}"><i class="fa-solid fa-file-invoice"></i> View Summary</button>
                <button class="btn btn-secondary btn-sm history-transcript-btn" data-meeting-id="${safeMid}"><i class="fa-solid fa-comment-dots"></i> View Transcript</button>
            </td>
        `;
        tr.querySelector('.history-summary-btn').addEventListener('click', () => showHistoryDetail(m.meeting_id, 'summary'));
        tr.querySelector('.history-transcript-btn').addEventListener('click', () => showHistoryDetail(m.meeting_id, 'transcript'));
        historyTableBody.appendChild(tr);
    });
}

if (historySearchInput) historySearchInput.addEventListener('input', renderHistoryRows);
if (historyIndustryFilter) historyIndustryFilter.addEventListener('change', renderHistoryRows);
if (historySentimentFilter) historySentimentFilter.addEventListener('change', renderHistoryRows);

// Load archived meetings from database
async function loadHistory() {
    historyTableBody.innerHTML = `
        <tr>
            <td colspan="6" class="modal-state-msg">
                <i class="fa-solid fa-spinner fa-spin" style="font-size: 24px; margin-bottom: 10px; display: block;"></i>
                Loading archived meetings...
            </td>
        </tr>
    `;
    try {
        const res = await fetch(`${API_BASE}/api/history`);
        const meetings = await res.json();
        allHistoryMeetings = Array.isArray(meetings) ? meetings : [];
        renderHistoryRows();
    } catch (err) {
        console.error("Failed to load history:", err);
        historyTableBody.innerHTML = `
            <tr>
                <td colspan="6" class="modal-state-error">Failed to load archival history.</td>
            </tr>
        `;
    }
}

function formatDuration(startStr, endStr) {
    if (!startStr) return "N/A";
    if (!endStr) return "Active / In-progress";
    const start = parseUtcTimestamp(startStr);
    const end = parseUtcTimestamp(endStr);
    if (!start || !end) return "N/A";
    const diffMs = end - start;
    if (isNaN(diffMs) || diffMs < 0) return "N/A";
    const totalSecs = Math.floor(diffMs / 1000);
    const mins = Math.floor(totalSecs / 60);
    const secs = totalSecs % 60;
    return `${mins}m ${secs}s`;
}

// Show details in historical view modal
async function showHistoryDetail(meetingId, activeTab) {
    const modal = document.getElementById('historyDetailModal');
    const summaryTabBtn = document.getElementById('modalTabSummaryBtn');
    const transcriptTabBtn = document.getElementById('modalTabTranscriptBtn');
    const summaryContent = document.getElementById('modalSummaryContent');
    const transcriptContent = document.getElementById('modalTranscriptContent');
    
    modal.classList.add('active');
    
    summaryContent.innerHTML = '<p class="modal-state-msg"><i class="fa-solid fa-spinner fa-spin"></i> Loading summary...</p>';
    transcriptContent.innerHTML = '<p class="modal-state-msg"><i class="fa-solid fa-spinner fa-spin"></i> Loading transcript...</p>';
    
    if (activeTab === 'summary') {
        summaryTabBtn.classList.add('active');
        transcriptTabBtn.classList.remove('active');
        summaryContent.style.display = 'block';
        transcriptContent.style.display = 'none';
    } else {
        transcriptTabBtn.classList.add('active');
        summaryTabBtn.classList.remove('active');
        transcriptContent.style.display = 'block';
        summaryContent.style.display = 'none';
    }

    try {
        const [summaryRes, transcriptRes] = await Promise.all([
            fetch(`${API_BASE}/api/meeting/${encodeURIComponent(meetingId)}/summary`, { credentials: 'include' }),
            fetch(`${API_BASE}/api/meeting/${encodeURIComponent(meetingId)}/transcript`, { credentials: 'include' })
        ]);
        
        const summaryData = await summaryRes.json();
        const transcriptData = await transcriptRes.json();
        
        // Format and show summary using the same structured renderer
        if (summaryData && (summaryData.summary || summaryData.summary_text)) {
            summaryContent.innerHTML = buildStructuredReportHtml(summaryData);
        } else {
            summaryContent.innerHTML = '<p class="modal-state-msg">No summary report available for this meeting.</p>';
        }

        // Format and show transcript
        if (Array.isArray(transcriptData) && transcriptData.length > 0) {
            transcriptContent.innerHTML = '';
            transcriptData.forEach(line => {
                const bubble = document.createElement('div');
                bubble.className = 'transcript-bubble';
                const emotion = line.emotion || 'Neutral';
                const emoClass = String(emotion).toLowerCase().replace(/[^a-z0-9_-]/g, '');
                bubble.style.borderLeftColor = getEmotionColor(emotion);

                const terms = parseJsonField(line.jargon_terms, Array.isArray(line.jargon_terms) ? line.jargon_terms : []);
                const enrichedText = renderEnrichedText(line.text || '', terms);
                const insightHtml = line.insight
                    ? `<div class="line-insight-note"><strong>Insight:</strong> ${escapeHtml(line.insight)}</div>`
                    : '';

                bubble.innerHTML = `
                    <div class="bubble-meta">
                        <div>
                            <span class="speaker-name">${escapeHtml(line.speaker || 'Speaker')}</span>
                            <span class="emo-badge emo-${emoClass}">${escapeHtml(emotion)}</span>
                        </div>
                        <span class="bubble-timestamp">${escapeHtml(line.timestamp || '')}</span>
                    </div>
                    <div class="bubble-text">${enrichedText}</div>
                    ${insightHtml}
                `;
                transcriptContent.appendChild(bubble);
            });
        } else {
            transcriptContent.innerHTML = '<p class="modal-state-msg">No transcript data recorded for this meeting.</p>';
        }
        
    } catch (err) {
        console.error("Failed to load meeting details:", err);
        summaryContent.innerHTML = '<p class="modal-state-error">Error loading details.</p>';
        transcriptContent.innerHTML = '<p class="modal-state-error">Error loading details.</p>';
    }
}

// Close details modal
document.getElementById('closeHistoryDetailModalBtn').addEventListener('click', () => {
    document.getElementById('historyDetailModal').classList.remove('active');
});

// Details Modal tab toggles
document.getElementById('modalTabSummaryBtn').addEventListener('click', () => {
    document.getElementById('modalTabSummaryBtn').classList.add('active');
    document.getElementById('modalTabTranscriptBtn').classList.remove('active');
    document.getElementById('modalSummaryContent').style.display = 'block';
    document.getElementById('modalTranscriptContent').style.display = 'none';
});

document.getElementById('modalTabTranscriptBtn').addEventListener('click', () => {
    document.getElementById('modalTabTranscriptBtn').classList.add('active');
    document.getElementById('modalTabSummaryBtn').classList.remove('active');
    document.getElementById('modalTranscriptContent').style.display = 'block';
    document.getElementById('modalSummaryContent').style.display = 'none';
});

// Expose function globally for onclick event handlers
window.showHistoryDetail = showHistoryDetail;

// Trigger initial auth check on startup
async function checkAuthAndInit() {
    try {
        const res = await fetch(`${API_BASE}/api/auth/me`, { credentials: 'include' });
        if (res.ok) {
            const data = await res.json();
            if (data.authenticated && data.user) {
                applyAuthenticatedUser(data.user);
                return;
            }
        }
    } catch (e) {
        console.warn("Auth check failed:", e);
    }
    applyLoggedOutState();
}

checkAuthAndInit();

// Expose formatDuration globally
window.formatDuration = formatDuration;
window.loadHistory = loadHistory;
