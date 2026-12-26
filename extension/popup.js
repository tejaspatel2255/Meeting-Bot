document.addEventListener('DOMContentLoaded', async () => {
    const startBtn = document.getElementById('startBtn');
    const stopBtn = document.getElementById('stopBtn');
    const statusDot = document.getElementById('statusDot');
    const statusText = document.getElementById('statusText');
    const serverUrlInput = document.getElementById('serverUrl');
    const industrySelect = document.getElementById('industry');
    const tabUrlEl = document.getElementById('tabUrl');
    const dashboardLink = document.getElementById('dashboardLink');
    const authLoggedOutBox = document.getElementById('authLoggedOutBox');
    const authLoggedInBox = document.getElementById('authLoggedInBox');
    const extEmailInput = document.getElementById('extEmail');
    const extPasswordInput = document.getElementById('extPassword');
    const extAuthError = document.getElementById('extAuthError');
    const extLoginBtn = document.getElementById('extLoginBtn');
    const extLogoutBtn = document.getElementById('extLogoutBtn');
    const extUserEmailEl = document.getElementById('extUserEmail');

    const signedInControls = document.getElementById('signedInControls');
    if (serverUrlInput && dashboardLink) {
        serverUrlInput.addEventListener('input', () => {
            const val = serverUrlInput.value.trim().replace(/\/+$/, '');
            if (val) dashboardLink.href = val;
        });
    }

    function renderAuthState(authToken, authEmail) {
        if (authToken && authEmail) {
            authLoggedOutBox.style.display = 'none';
            authLoggedInBox.style.display = 'flex';
            if (signedInControls) signedInControls.style.display = 'block';
            extUserEmailEl.textContent = authEmail;
            startBtn.disabled = false;
        } else {
            authLoggedOutBox.style.display = 'block';
            authLoggedInBox.style.display = 'none';
            if (signedInControls) signedInControls.style.display = 'none';
            extUserEmailEl.textContent = '';
            startBtn.disabled = true;
        }
    }

    // 1. Query active tab to show URL
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
        if (tabs && tabs.length > 0) {
            const currentTab = tabs[0];
            if (tabUrlEl) {
                tabUrlEl.textContent = currentTab.url.substring(0, 45) + (currentTab.url.length > 45 ? '...' : '');
            }
        }
    });

    // 2. Restore previous settings and state
    chrome.storage.local.get(['isCapturing', 'serverUrl', 'industry', 'statusText', 'authToken', 'authEmail'], (res) => {
        if (res.serverUrl) {
            serverUrlInput.value = res.serverUrl;
            if (dashboardLink) dashboardLink.href = res.serverUrl;
        }
        if (res.industry) industrySelect.value = res.industry;
        renderAuthState(res.authToken, res.authEmail);

        if (res.isCapturing) {
            setUIState('Live');
        } else {
            setUIState(res.statusText || 'Stopped');
        }
    });

    // Keep popup UI synced when capture or auth changes
    chrome.storage.onChanged.addListener((changes, areaName) => {
        if (areaName !== 'local') return;
        if (changes.isCapturing) {
            setUIState(changes.isCapturing.newValue ? 'Live' : 'Stopped');
        }
        if (changes.authToken || changes.authEmail) {
            chrome.storage.local.get(['authToken', 'authEmail'], (res) => {
                renderAuthState(res.authToken, res.authEmail);
            });
        }
    });

    extLoginBtn.addEventListener('click', async () => {
        extAuthError.style.display = 'none';
        const serverUrl = serverUrlInput.value.trim().replace(/\/+$/, '');
        const email = extEmailInput.value.trim();
        const password = extPasswordInput.value;
        if (!email || !password) {
            extAuthError.textContent = 'Email and password are required.';
            extAuthError.style.display = 'block';
            return;
        }

        try {
            const res = await fetch(`${serverUrl}/api/auth/extension-token`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, password, label: 'chrome-extension' })
            });
            const data = await res.json();
            // Never persist password in storage
            extPasswordInput.value = '';
            if (!res.ok || data.status === 'error' || !data.token) {
                extAuthError.textContent = data.message || 'Sign in failed.';
                extAuthError.style.display = 'block';
                return;
            }
            await chrome.storage.local.set({ serverUrl, authToken: data.token, authEmail: data.user.email });
            renderAuthState(data.token, data.user.email);
        } catch (err) {
            extPasswordInput.value = '';
            extAuthError.textContent = `Connection failed: ${err.message}`;
            extAuthError.style.display = 'block';
        }
    });

    extLogoutBtn.addEventListener('click', async () => {
        const serverUrl = serverUrlInput.value.trim().replace(/\/+$/, '');
        const res = await chrome.storage.local.get(['authToken', 'isCapturing']);
        if (res.isCapturing) {
            chrome.runtime.sendMessage({ action: "STOP_CAPTURE" });
        }
        if (res.authToken && serverUrl) {
            try {
                await fetch(`${serverUrl}/api/auth/revoke-token`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Authorization': `Bearer ${res.authToken}`
                    },
                    body: JSON.stringify({ token: res.authToken })
                });
            } catch (e) {}
        }
        await chrome.storage.local.remove(['authToken', 'authEmail']);
        renderAuthState(null, null);
    });

    async function ensureMicrophonePermission() {
        try {
            if (navigator.permissions && navigator.permissions.query) {
                const perm = await navigator.permissions.query({ name: 'microphone' });
                if (perm.state === 'granted') {
                    return true;
                }
            }
        } catch (e) {
            // Fall through to visible permission page check
        }
        const storage = await chrome.storage.local.get(['micPermissionGranted']);
        if (storage.micPermissionGranted) {
            return true;
        }
        // Offscreen documents cannot show permission prompts; open visible extension page first
        chrome.tabs.create({ url: chrome.runtime.getURL('permission.html') });
        return false;
    }

    // 3. Listen for clicks
    startBtn.addEventListener('click', async () => {
        const serverUrl = serverUrlInput.value.trim();
        const industry = industrySelect.value;

        // Save preferences
        chrome.storage.local.set({ serverUrl, industry });
        if (dashboardLink && serverUrl) dashboardLink.href = serverUrl;

        const hasMicPerm = await ensureMicrophonePermission();
        if (!hasMicPerm) {
            setUIState('Stopped');
            return;
        }

        setUIState('Connecting');

        // Send start message to background
        chrome.runtime.sendMessage({
            action: "START_CAPTURE",
            serverUrl: serverUrl,
            industry: industry
        }, (response) => {
            if (response && response.status === 'started') {
                setUIState('Live');
            } else {
                setUIState('Stopped');
                alert(response?.error || "Failed to start capture. Make sure you are on a live meeting page and have approved tab capture permissions.");
            }
        });
    });

    stopBtn.addEventListener('click', () => {
        setUIState('Stopped');
        chrome.runtime.sendMessage({ action: "STOP_CAPTURE" });
    });

    // 4. Update UI Status Function
    function setUIState(status) {
        chrome.storage.local.set({ statusText: status, isCapturing: (status === 'Live') });
        statusText.textContent = status;

        if (status === 'Live') {
            startBtn.style.display = 'none';
            stopBtn.style.display = 'block';
            statusDot.className = 'status-dot active';
            statusDot.style.background = '#10b981'; // green
        } else if (status === 'Connecting') {
            startBtn.style.display = 'none';
            stopBtn.style.display = 'block';
            statusDot.className = 'status-dot';
            statusDot.style.background = '#fbbf24'; // amber
        } else {
            startBtn.style.display = 'block';
            stopBtn.style.display = 'none';
            statusDot.className = 'status-dot';
            statusDot.style.background = '#ef4444'; // red
        }
    }
});
