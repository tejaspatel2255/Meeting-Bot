import threading
import os
from bot.xvfb_manager import start_xvfb, is_xvfb_running
from bot.meet_bot import GoogleMeetBot
from bot.zoom_bot import ZoomBot
from bot.teams_bot import TeamsBot

# Active bots dictionary: keyed by meeting_id -> bot instance
active_bots = {}
_bot_threads = {}
_bot_lock = threading.Lock()


def _prune_finished_bots():
    """Removes bots whose threads have already exited."""
    finished = [
        mid for mid, t in _bot_threads.items()
        if not t.is_alive()
    ]
    for mid in finished:
        _bot_threads.pop(mid, None)
        active_bots.pop(mid, None)


def launch_bot(url: str, meeting_id: str, industry: str, socketio_instance, audio_processor=None) -> str:
    """
    Detects meeting platform from the URL, enforces at most one active bot at a time,
    initializes Xvfb if on Linux and missing DISPLAY, and starts the bot on its own thread.
    """
    url_lower = url.lower()

    # 1. Determine platform and select bot class
    if "meet.google" in url_lower or "google.com" in url_lower:
        bot_class = GoogleMeetBot
        platform = "Google Meet"
    elif "zoom.us" in url_lower or "zoom" in url_lower:
        bot_class = ZoomBot
        platform = "Zoom"
    elif "teams.microsoft" in url_lower or "teams.live" in url_lower or "teams" in url_lower:
        bot_class = TeamsBot
        platform = "Microsoft Teams"
    else:
        print(f"[Bot Launcher] Platform not supported for URL: {url}. Fallback to GoogleMeetBot.", flush=True)
        bot_class = GoogleMeetBot
        platform = "Google Meet"

    with _bot_lock:
        _prune_finished_bots()
        if active_bots:
            raise RuntimeError("Another meeting bot is already active. Stop it before launching a new one.")

        print(f"[Bot Launcher] Launching bot for {platform} | URL: {url} | Meeting ID: {meeting_id}", flush=True)

        # 2. Check and start Xvfb if running in headless Linux environment
        if os.name != 'nt' and "DISPLAY" not in os.environ:
            start_xvfb()

        # 3. Instantiate bot and start on its own dedicated thread
        bot = bot_class(url, meeting_id, industry, socketio_instance, audio_processor=audio_processor)
        thread = threading.Thread(target=bot.start, daemon=True, name=f"bot-{meeting_id}")
        active_bots[meeting_id] = bot
        _bot_threads[meeting_id] = thread
        thread.start()

    return platform


def stop_bot(meeting_id: str):
    """Signals the bot thread to stop and waits briefly for it to leave and close Playwright."""
    with _bot_lock:
        bot = active_bots.get(meeting_id)
        thread = _bot_threads.get(meeting_id)

    if not bot:
        print(f"[Bot Launcher] No active bot found to stop for meeting: {meeting_id}", flush=True)
        return

    print(f"[Bot Launcher] Signaling bot stop for meeting: {meeting_id}", flush=True)
    bot.stop()
    if thread and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=8.0)

    with _bot_lock:
        if not thread or not thread.is_alive():
            active_bots.pop(meeting_id, None)
            _bot_threads.pop(meeting_id, None)

def get_bot_status_info(meeting_id: str) -> dict:
    """Returns status data for a given bot session."""
    global active_bots
    if meeting_id in active_bots:
        bot = active_bots[meeting_id]
        # Determine platform name
        if isinstance(bot, GoogleMeetBot):
            platform = "Google Meet"
        elif isinstance(bot, ZoomBot):
            platform = "Zoom"
        elif isinstance(bot, TeamsBot):
            platform = "Microsoft Teams"
        else:
            platform = "Unknown"
            
        return {
            "status": bot.status,
            "platform": platform,
            "meeting_id": meeting_id,
            "logs": bot.logs,
            "error": bot.error_msg
        }
    return {
        "status": "stopped",
        "platform": "None",
        "meeting_id": meeting_id,
        "logs": ["No active bot session"],
        "error": None
    }
