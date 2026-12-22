// VibeNote Service Worker (Manifest V3)

let ws = null;
let activeSessionId = null;
let selectedIndustry = "manufacturing";
let currentSpeaker = "Speaker 1";
let serverUrl = "http://localhost:5000";
let authToken = null;
let activeTabId = null;
let shouldStayConnected = false;
let reconnectAttempts = 0;
let reconnectTimer = null;

const KEEPALIVE_ALARM = "vibenote-keepalive";

// Restore active state if MV3 service worker wakes from suspension
async function restoreStateFromStorage() {
    const res = await chrome.storage.local.get([
        'isCapturing',
        'activeSessionId',
        'serverUrl',
        'industry',
        'currentSpeaker',
        'authToken'
    ]);
    if (res.authToken) {
        authToken = res.authToken;
    }
    if (res.isCapturing && res.activeSessionId) {
        activeSessionId = res.activeSessionId;
        serverUrl = res.serverUrl || serverUrl;
        selectedIndustry = res.industry || selectedIndustry;
        currentSpeaker = res.currentSpeaker || currentSpeaker;
        shouldStayConnected = true;
    }
}

function authHeaders(extra = {}) {
    const headers = { ...extra };
    if (authToken) {
        headers['Authorization'] = `Bearer ${authToken}`;
    }
    return headers;
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
    if (alarm.name !== KEEPALIVE_ALARM) return;
    await restoreStateFromStorage();
    if (shouldStayConnected && activeSessionId) {
        if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
            console.log("[KeepAlive] Reconnecting WebSocket for active session:", activeSessionId);
            connectWebSocket(serverUrl);
        }
    } else {
        chrome.alarms.clear(KEEPALIVE_ALARM);
    }
});

// Listen for messages from popup, content scripts, and offscreen document
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    console.log("Background received message:", message.action || message.type);

    if (message.action === "START_CAPTURE") {
        selectedIndustry = message.industry || "manufacturing";
        serverUrl = (message.serverUrl || "http://localhost:5000").replace(/\/+$/, '');

        chrome.tabs.query({ active: true, currentWindow: true }, async (tabs) => {
            if (!tabs || tabs.length === 0) {
                sendResponse({ status: "error", error: "No active tab found" });
                return;
            }

            const stored = await chrome.storage.local.get(['authToken']);
            authToken = stored.authToken || null;
            if (!authToken) {
                sendResponse({ status: "error", error: "Please sign in inside the VibeNote extension first." });
                return;
            }

            const currentTab = tabs[0];
            activeTabId = currentTab.id;

            try {
                // 1. Attach to existing active extension-mode session if one exists, otherwise create one
                let resolvedSessionId = null;
                try {
                    const activeRes = await fetch(`${serverUrl}/api/sessions/active`, {
                        headers: authHeaders()
                    });
                    if (activeRes.status === 401) {
                        await chrome.storage.local.remove(['authToken', 'authEmail']);
                        sendResponse({ status: "error", error: "Extension session expired or revoked. Please sign in again." });
                        return;
                    }
                    if (activeRes.ok) {
                        const activeData = await activeRes.json();
                        if (activeData && activeData.extension_session) {
                            resolvedSessionId = activeData.extension_session.session_id || activeData.extension_session.meeting_id;
                            console.log("Attached to existing active extension session:", resolvedSessionId);
                        }
                    }
                } catch (lookupErr) {
                    console.warn("Active session lookup failed, falling back to /api/join:", lookupErr);
                }

                if (!resolvedSessionId) {
                    const joinResponse = await fetch(`${serverUrl}/api/join`, {
                        method: 'POST',
                        headers: authHeaders({ 'Content-Type': 'application/json' }),
                        body: JSON.stringify({ url: currentTab.url, industry: selectedIndustry, mode: "extension" })
                    });

                    const joinData = await joinResponse.json();
                    if (joinResponse.status === 401) {
                        await chrome.storage.local.remove(['authToken', 'authEmail']);
                        sendResponse({ status: "error", error: "Extension session expired or revoked. Please sign in again." });
                        return;
                    }
                    if (!joinResponse.ok || joinData.status === 'error') {
                        sendResponse({ status: "error", error: joinData.message || "Failed to join backend session" });
                        return;
                    }
                    resolvedSessionId = joinData.session_id || joinData.meeting_id;
                    console.log("Created new backend session:", resolvedSessionId);
                }

                activeSessionId = resolvedSessionId;
                shouldStayConnected = true;

                // 2. Obtain tab audio stream ID
                chrome.tabCapture.getMediaStreamId({ targetTabId: activeTabId }, async (streamId) => {
                    if (!streamId) {
                        console.error("Failed to get media stream ID");
                        shouldStayConnected = false;
                        activeSessionId = null;
                        sendResponse({ status: "error", error: "Tab capture permissions denied" });
                        return;
                    }

                    await chrome.storage.local.set({
                        isCapturing: true,
                        statusText: 'Live',
                        activeSessionId,
                        serverUrl,
                        industry: selectedIndustry,
                        currentSpeaker
                    });

                    chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.4 });
                    connectWebSocket(serverUrl);
                    await startOffscreenDocument(streamId);

                    sendResponse({ status: "started", sessionId: activeSessionId });
                });

            } catch (err) {
                console.error("Error starting session:", err);
                shouldStayConnected = false;
                activeSessionId = null;
                sendResponse({ status: "error", error: err.message });
            }
        });
        return true; // Keep message channel open for async response
    }

    else if (message.action === "STOP_CAPTURE") {
        stopCapture({ skipApiEnd: false }).then(() => {
            sendResponse({ status: "stopped" });
        });
        return true;
    }

    else if (message.action === "keepalive") {
        if (shouldStayConnected && activeSessionId && (!ws || ws.readyState === WebSocket.CLOSED)) {
            connectWebSocket(serverUrl);
        }
    }

    else if (message.action === "mic_warning") {
        console.warn("Offscreen mic warning:", message.error);
    }

    else if (message.action === "audio_chunk") {
        restoreStateFromStorage().then(() => {
            if (ws && ws.readyState === WebSocket.OPEN && activeSessionId) {
                const payload = {
                    session_id: activeSessionId,
                    audio: message.chunk,
                    chunk: message.chunk,
                    speaker: currentSpeaker,
                    industry: selectedIndustry
                };
                ws.send(`42["audio_chunk", ${JSON.stringify(payload)}]`);
                console.log("Streamed mixed audio chunk to WebSocket");
            }
        });
    }

    else if (message.action === "SPEAKER_CHANGE") {
        currentSpeaker = message.speaker || "Speaker 1";
        chrome.storage.local.set({ currentSpeaker });
        console.log("Speaker changed to:", currentSpeaker);
    }

    // Relay events to the dashboard page if it is open (for page bridge compatibility)
    else if (message.type && message.type.startsWith("VIBENOTE_")) {
        findDashboardTab((tabId) => {
            if (tabId) {
                chrome.tabs.sendMessage(tabId, message);
            }
        });
    }
});

function rejoinActiveRoom() {
    if (ws && ws.readyState === WebSocket.OPEN && activeSessionId) {
        ws.send(`42["join_room", {"meeting_id": "${activeSessionId}"}]`);
        ws.send(`42["join_session", {"session_id": "${activeSessionId}"}]`);
        console.log("Joined socket session room:", activeSessionId);
    }
}

function scheduleReconnect() {
    if (!shouldStayConnected || !activeSessionId || reconnectTimer) return;
    const delayMs = Math.min(10000, 1000 * Math.pow(2, reconnectAttempts));
    reconnectAttempts += 1;
    console.log(`Scheduling WebSocket reconnect in ${delayMs}ms (attempt ${reconnectAttempts})...`);
    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        if (shouldStayConnected && activeSessionId) {
            connectWebSocket(serverUrl);
        }
    }, delayMs);
}

// WebSocket Socket.IO handshake/connection manager (supports http/ws and https/wss)
function connectWebSocket(url) {
    try {
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
        if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
            return;
        }

        const parsedUrl = new URL(url);
        const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
        const basePath = parsedUrl.pathname.replace(/\/+$/, '');
        const tokenQuery = authToken ? `&token=${encodeURIComponent(authToken)}` : '';
        const wsUrl = `${wsProtocol}//${parsedUrl.host}${basePath}/socket.io/?EIO=4&transport=websocket${tokenQuery}`;

        console.log("Connecting WebSocket to:", wsUrl);
        ws = new WebSocket(wsUrl);

        ws.onopen = () => {
            console.log("WebSocket connection established.");
            reconnectAttempts = 0;
        };

        ws.onmessage = (event) => {
            const data = event.data;
            if (data === '2') {
                // Engine.IO ping -> reply with pong so server never disconnects
                ws.send('3');
                return;
            }
            if (data.startsWith('0')) {
                // Engine.IO open packet -> send Socket.IO connect packet (40)
                ws.send('40');
            } else if (data.startsWith('40')) {
                // Socket.IO connected -> join/rejoin the active session room
                rejoinActiveRoom();
            } else if (data.startsWith('42')) {
                try {
                    const [eventName, payload] = JSON.parse(data.slice(2));
                    if (
                        (eventName === 'session_ended' || eventName === 'final_report') &&
                        payload &&
                        (!activeSessionId || payload.session_id === activeSessionId || payload.meeting_id === activeSessionId)
                    ) {
                        console.log(`Received ${eventName} from server; stopping extension capture.`);
                        stopCapture({ skipApiEnd: true });
                    }
                } catch (parseErr) {
                    // Ignore non-JSON Socket.IO frames
                }
            }
        };

        ws.onerror = (err) => {
            console.error("WebSocket error:", err);
        };

        ws.onclose = () => {
            console.log("WebSocket connection closed.");
            ws = null;
            if (shouldStayConnected && activeSessionId) {
                scheduleReconnect();
            }
        };
    } catch (e) {
        console.error("Failed to setup WebSocket:", e);
        if (shouldStayConnected && activeSessionId) {
            scheduleReconnect();
        }
    }
}

// Start Offscreen Document in Manifest V3
async function startOffscreenDocument(streamId) {
    const hasDocument = await chrome.offscreen.hasDocument();
    if (hasDocument) {
        await chrome.offscreen.closeDocument();
    }

    console.log("Creating offscreen document...");
    await chrome.offscreen.createDocument({
        url: 'offscreen.html',
        reasons: ['USER_MEDIA'],
        justification: 'Capturing and mixing meeting tab audio and microphone to stream to transcription API'
    });

    // Give document a brief moment to load then send start capture message
    setTimeout(() => {
        chrome.runtime.sendMessage({
            action: "start_capture",
            streamId: streamId
        });
    }, 250);
}

// Stop all capture resources
async function stopCapture(options = {}) {
    const { skipApiEnd = false } = options;
    console.log("Stopping capture session...");

    shouldStayConnected = false;
    if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
    }
    chrome.alarms.clear(KEEPALIVE_ALARM);

    const sessionToEnd = activeSessionId;
    activeSessionId = null;
    currentSpeaker = "Speaker 1";

    await chrome.storage.local.set({
        isCapturing: false,
        statusText: 'Stopped',
        activeSessionId: null
    });

    // Close offscreen document (which stops the MediaRecorder and streams)
    const hasDoc = await chrome.offscreen.hasDocument();
    if (hasDoc) {
        try {
            chrome.runtime.sendMessage({ action: "stop_capture" });
        } catch (e) {}
        await chrome.offscreen.closeDocument();
    }

    // Close backend session unless already ended by the server/dashboard
    if (!skipApiEnd && sessionToEnd && serverUrl) {
        try {
            await fetch(`${serverUrl}/api/end`, {
                method: 'POST',
                headers: authHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ session_id: sessionToEnd })
            });
            console.log("Backend session closed successfully.");
        } catch (e) {
            console.error("Failed to close backend session:", e);
        }
    }

    // Close WebSocket
    if (ws) {
        ws.close();
        ws = null;
    }
}

// Helper: search for dashboard page tab
function findDashboardTab(callback) {
    chrome.tabs.query({}, (tabs) => {
        const dashboardTab = tabs.find(t =>
            (t.url && (t.url.includes("localhost") || t.url.includes("127.0.0.1"))) ||
            (t.title && t.title.toLowerCase().includes("vibenote"))
        );
        if (dashboardTab) {
            callback(dashboardTab.id);
        } else {
            callback(null);
        }
    });
}
