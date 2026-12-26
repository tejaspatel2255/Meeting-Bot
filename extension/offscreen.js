// VibeNote Offscreen Document Script
// Mixes meeting tab audio + microphone via Web Audio and records 5-second complete WebM cycles.

let mediaRecorder = null;
let tabStream = null;
let micStream = null;
let recordingStream = null;
let audioContext = null;
let cycleTimer = null;
let keepaliveTimer = null;
let isCapturing = false;
const CHUNK_INTERVAL_MS = 5000;

function cleanupMediaResources() {
    if (cycleTimer) {
        clearTimeout(cycleTimer);
        cycleTimer = null;
    }
    if (keepaliveTimer) {
        clearInterval(keepaliveTimer);
        keepaliveTimer = null;
    }
    if (tabStream) {
        tabStream.getTracks().forEach(track => track.stop());
        tabStream = null;
    }
    if (micStream) {
        micStream.getTracks().forEach(track => track.stop());
        micStream = null;
    }
    if (recordingStream) {
        recordingStream.getTracks().forEach(track => track.stop());
        recordingStream = null;
    }
    if (audioContext) {
        audioContext.close().catch(() => {});
        audioContext = null;
    }
}

function sendCompleteWebmBlob(chunks) {
    if (!chunks || chunks.length === 0) return;
    const blob = new Blob(chunks, { type: 'audio/webm' });
    if (blob.size === 0) return;

    const reader = new FileReader();
    reader.onloadend = () => {
        const result = reader.result || '';
        const base64Audio = result.split(',')[1];
        if (base64Audio) {
            chrome.runtime.sendMessage({
                action: "audio_chunk",
                chunk: base64Audio
            });
        }
    };
    reader.readAsDataURL(blob);
}

function startRecordingCycle() {
    if (!isCapturing || !recordingStream) return;

    const recorder = new MediaRecorder(recordingStream, { mimeType: 'audio/webm' });
    const chunks = [];
    mediaRecorder = recorder;

    recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
            chunks.push(event.data);
        }
    };

    recorder.onstop = () => {
        sendCompleteWebmBlob(chunks);
        if (!isCapturing) {
            cleanupMediaResources();
        }
    };

    recorder.start();

    cycleTimer = setTimeout(() => {
        if (recorder.state !== 'inactive') {
            recorder.stop();
        }
        if (isCapturing) {
            startRecordingCycle();
        }
    }, CHUNK_INTERVAL_MS);
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    console.log("Offscreen received action:", message.action);

    if (message.action === 'start_capture') {
        const streamId = message.streamId;

        navigator.mediaDevices.getUserMedia({
            audio: {
                mandatory: {
                    chromeMediaSource: 'tabCapture',
                    chromeMediaSourceId: streamId
                }
            },
            video: false
        }).then(async (capturedTabStream) => {
            tabStream = capturedTabStream;

            // Capture user's microphone (permission must have been granted from visible extension page)
            try {
                micStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
            } catch (micErr) {
                micStream = null;
                console.warn("Microphone capture unavailable in offscreen; capturing tab audio only:", micErr);
                chrome.runtime.sendMessage({
                    action: "mic_warning",
                    error: micErr && micErr.message ? micErr.message : String(micErr)
                });
            }

            isCapturing = true;
            audioContext = new (window.AudioContext || window.webkitAudioContext)();
            if (audioContext.state === 'suspended') {
                await audioContext.resume();
            }
            const mixedDestination = audioContext.createMediaStreamDestination();

            // Tab audio: keep audible to user AND record into mixed stream
            if (tabStream && tabStream.getAudioTracks().length > 0) {
                const tabSource = audioContext.createMediaStreamSource(tabStream);
                tabSource.connect(audioContext.destination);
                tabSource.connect(mixedDestination);
            }

            // Mic audio: record into mixed stream ONLY (never play my mic back to me)
            if (micStream && micStream.getAudioTracks().length > 0) {
                const micSource = audioContext.createMediaStreamSource(micStream);
                micSource.connect(mixedDestination);
            }

            recordingStream = mixedDestination.stream;
            startRecordingCycle();

            // Periodic heartbeat keeps MV3 service worker awake during long meetings
            keepaliveTimer = setInterval(() => {
                if (isCapturing) {
                    chrome.runtime.sendMessage({ action: "keepalive" }).catch(() => {});
                }
            }, 20000);

            console.log("MediaRecorder 5-second WebM cycle started (tab + mic mixed).");
        }).catch((err) => {
            console.error("navigator.mediaDevices.getUserMedia failed in offscreen:", err);
            cleanupMediaResources();
        });
    }

    else if (message.action === 'stop_capture') {
        isCapturing = false;
        if (cycleTimer) {
            clearTimeout(cycleTimer);
            cycleTimer = null;
        }
        if (keepaliveTimer) {
            clearInterval(keepaliveTimer);
            keepaliveTimer = null;
        }
        if (mediaRecorder && mediaRecorder.state !== 'inactive') {
            mediaRecorder.stop();
        } else {
            cleanupMediaResources();
        }
        console.log("MediaRecorder and streams stopped.");
    }
});
