document.addEventListener('DOMContentLoaded', async () => {
    const startBtn = document.getElementById('startBtn');
    const stopBtn = document.getElementById('stopBtn');
    const statusDot = document.getElementById('statusDot');
    const statusText = document.getElementById('statusText');
    const serverUrlInput = document.getElementById('serverUrl');
    const industrySelect = document.getElementById('industry');
    const tabUrlEl = document.getElementById('tabUrl');
    const dashboardLink = document.getElementById('dashboardLink');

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
    chrome.storage.local.get(['isCapturing', 'serverUrl', 'industry', 'statusText'], (res) => {
        if (res.serverUrl) {
            serverUrlInput.value = res.serverUrl;
            if (dashboardLink) dashboardLink.href = res.serverUrl;
        }
        if (res.industry) industrySelect.value = res.industry;

        if (res.isCapturing) {
            setUIState('Live');
        } else {
            setUIState(res.statusText || 'Stopped');
        }
    });

    // Keep popup UI synced when capture is stopped from the dashboard
    chrome.storage.onChanged.addListener((changes, areaName) => {
        if (areaName !== 'local') return;
        if (changes.isCapturing) {
            setUIState(changes.isCapturing.newValue ? 'Live' : 'Stopped');
        }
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
