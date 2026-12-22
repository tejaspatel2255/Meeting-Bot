const statusMsg = document.getElementById('statusMsg');
const grantBtn = document.getElementById('grantBtn');

async function requestMic() {
    statusMsg.className = 'status';
    statusMsg.textContent = 'Waiting for microphone permission prompt...';
    try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
        stream.getTracks().forEach(track => track.stop());
        await chrome.storage.local.set({ micPermissionGranted: true });
        statusMsg.className = 'status ok';
        statusMsg.textContent = 'Microphone access granted! Return to your meeting tab and click "Start Capturing" in VibeNote.';
        grantBtn.textContent = 'Microphone Ready';
        grantBtn.disabled = true;
    } catch (err) {
        await chrome.storage.local.set({ micPermissionGranted: false });
        statusMsg.className = 'status err';
        statusMsg.textContent = `Microphone permission denied or unavailable: ${err.message || err.name}`;
    }
}

grantBtn.addEventListener('click', requestMic);
document.addEventListener('DOMContentLoaded', requestMic);
