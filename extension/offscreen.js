// VibeNote Offscreen Document Script
// Handles WebRTC stream capture and 5-second complete WebM recording cycles.

let mediaRecorder = null;
let audioStream = null;
let audioContext = null;
let cycleTimer = null;
let isCapturing = false;
const CHUNK_INTERVAL_MS = 5000;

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
    if (!isCapturing || !audioStream) return;

    const recorder = new MediaRecorder(audioStream, { mimeType: 'audio/webm' });
    const chunks = [];
    mediaRecorder = recorder;

    recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
            chunks.push(event.data);
        }
    };

    recorder.onstop = () => {
        sendCompleteWebmBlob(chunks);
        if (!isCapturing && audioStream) {
            audioStream.getTracks().forEach(track => track.stop());
            audioStream = null;
            if (audioContext) {
                audioContext.close().catch(() => {});
                audioContext = null;
            }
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
        }).then((stream) => {
            audioStream = stream;
            isCapturing = true;

            // Maintain loopback so user can still hear their tab audio
            try {
                audioContext = new (window.AudioContext || window.webkitAudioContext)();
                const source = audioContext.createMediaStreamSource(stream);
                source.connect(audioContext.destination);
            } catch (err) {
                console.error("Audio Context Loopback failed:", err);
            }

            startRecordingCycle();
            console.log("MediaRecorder 5-second WebM cycle started on tab stream.");
        }).catch((err) => {
            console.error("navigator.mediaDevices.getUserMedia failed in offscreen:", err);
        });
    }

    else if (message.action === 'stop_capture') {
        isCapturing = false;
        if (cycleTimer) {
            clearTimeout(cycleTimer);
            cycleTimer = null;
        }
        if (mediaRecorder && mediaRecorder.state !== 'inactive') {
            mediaRecorder.stop();
        } else {
            if (audioStream) {
                audioStream.getTracks().forEach(track => track.stop());
                audioStream = null;
            }
            if (audioContext) {
                audioContext.close().catch(() => {});
                audioContext = null;
            }
        }
        console.log("MediaRecorder and streams stopped.");
    }
});
