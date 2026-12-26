import os
import sys
from dotenv import load_dotenv

# Resolve absolute paths to support execution from any directory
backend_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(backend_dir)
sys.path.append(backend_dir)

# Load .env file from backend/ (or project root fallback)
backend_env_path = os.path.join(backend_dir, '.env')
root_env_path = os.path.join(root_dir, '.env')
if os.path.exists(backend_env_path):
    print(f"Loading environment from: {backend_env_path}")
    load_dotenv(dotenv_path=backend_env_path)
elif os.path.exists(root_env_path):
    print(f"Loading environment from: {root_env_path}")
    load_dotenv(dotenv_path=root_env_path)
else:
    print("Warning: No backend/.env file found. Using system environment variables.")
    load_dotenv()

from config import Config
from app import app, socketio
from transcriber import load_models_at_startup
import emotion_analyzer
import gemini_client
import knowledge_base

def run_checklist():
    print("\n" + "="*50)
    print("VIBENOTE SERVER STARTUP CHECKLIST")
    print("="*50)
    
    # 1. API Keys validation
    gemini_key = os.getenv("GEMINI_API_KEY") or Config.GEMINI_API_KEY
    groq_key = os.getenv("GROQ_API_KEY") or Config.GROQ_API_KEY
    hf_token = os.getenv("HF_TOKEN") or Config.HF_TOKEN
    
    if gemini_key:
        print("  [OK] Gemini API Key: Configured")
    else:
        print("  [!] Gemini API Key: MISSING (Fallback options will be limited)")
        
    if groq_key:
        print("  [OK] Groq API Key: Configured (Primary LLM ready)")
    else:
        print("  [!] Groq API Key: MISSING (VibeNote will default to Gemini for analysis)")
        
    if hf_token:
        print("  [OK] Hugging Face Token: Configured (Diarization pipeline ready)")
    else:
        print("  [!] Hugging Face Token: MISSING (Diarization model authorization might fail)")

    # 2. Industry Knowledge Base
    if len(knowledge_base.JARGON_DB) >= 3:
        print("  [OK] Industry Jargon Database: Loaded (Manufacturing, Construction, Financial Services)")
    else:
        print("  [!] Industry Jargon Database: Verification failed")

    # 3. Port & Debug Configurations
    print(f"  [OK] Host Binding: 0.0.0.0:{Config.PORT}")
    print(f"  [OK] Debug Mode: {Config.DEBUG}")
    print("="*50 + "\n")

if __name__ == "__main__":
    # Auto-initialize Xvfb on container startup if Linux
    if os.name != 'nt':
        try:
            print("Auto-starting Xvfb on container startup...", flush=True)
            from bot.xvfb_manager import start_xvfb
            start_xvfb()
        except Exception as e:
            print(f"Warning: Failed to auto-start Xvfb on boot: {e}", flush=True)

    run_checklist()
    print("Preloading CPU speech and emotion models...")
    load_models_at_startup()
    emotion_analyzer.load_emotion_models_at_startup()
    print("Starting Flask-SocketIO application (threading)...")
    socketio.run(app, host='0.0.0.0', port=Config.PORT, debug=Config.DEBUG, allow_unsafe_werkzeug=True)
