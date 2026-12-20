import os
import re
import random
import sys
import time
import asyncio
import logging
import sqlite3
import datetime
from pathlib import Path

from aiohttp import web
from twitchio.ext import commands, routines
from openai import AsyncOpenAI

BASE_DIR = Path(__file__).resolve().parent


def _load_env():
    seen = set()
    for path in (BASE_DIR / ".env", BASE_DIR.parent / ".env", Path.cwd() / ".env"):
        resolved = path.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        with open(resolved, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                    value = value[1:-1]
                if key:
                    os.environ.setdefault(key, value)


def _parse_csv_env(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


_load_env()

_db_env = os.getenv("DB_PATH", "bot_data.db")
DB_PATH = _db_env if os.path.isabs(_db_env) else str(BASE_DIR / _db_env)
SYSTEM_LOG_PATH = str(BASE_DIR / "system.log")
CHAT_LOG_PATH = str(BASE_DIR / "chat.log")
API_LOG_PATH = str(BASE_DIR / "api.log")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(SYSTEM_LOG_PATH, mode="a", encoding="utf-8"),
    ],
)

chat_logger = logging.getLogger("chat")
chat_logger.setLevel(logging.INFO)
chat_logger.propagate = False
chat_file_handler = logging.FileHandler(CHAT_LOG_PATH, mode="a", encoding="utf-8")
chat_file_handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s"))
chat_stdout_handler = logging.StreamHandler(sys.stdout)
chat_stdout_handler.setFormatter(logging.Formatter("[%(asctime)s] CHAT: %(message)s"))
chat_logger.addHandler(chat_file_handler)
chat_logger.addHandler(chat_stdout_handler)

api_logger = logging.getLogger("httpx")
api_logger.setLevel(logging.INFO)
api_logger.propagate = False
api_handler = logging.FileHandler(API_LOG_PATH, mode="a", encoding="utf-8")
api_handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
api_logger.addHandler(api_handler)

httpcore_logger = logging.getLogger("httpcore")
httpcore_logger.propagate = False
httpcore_logger.addHandler(api_handler)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            username TEXT DEFAULT 'Unknown',
            prompt TEXT,
            response TEXT,
            model TEXT,
            temperature REAL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        conn.close()
        return row[0] if row is not None else default
    except Exception:
        return default


def set_setting(key: str, value: str):
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
        conn.commit()
        conn.close()
    except Exception as e:
        logging.error(f"Failed to save setting {key}: {e}")


def log_interaction_to_db(username: str, prompt: str, response: str, model: str, temperature: float):
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        timestamp = datetime.datetime.now().isoformat()
        cursor.execute(
            "INSERT INTO interactions (timestamp, username, prompt, response, model, temperature) VALUES (?, ?, ?, ?, ?, ?)",
            (timestamp, username, prompt, response, model, temperature),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logging.error(f"Failed to log interaction to DB: {e}")


init_db()

TWITCH_TOKEN = os.getenv("TWITCH_TOKEN", "")
TWITCH_CHANNEL = os.getenv("TWITCH_CHANNEL", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "twitchbot")
BOT_NAME = os.getenv("BOT_NAME", "Twitch Bot")
CONTROLLED_USER = os.getenv("CONTROLLED_USER", "")
BOT_IGNORE_LIST = {u.lower() for u in _parse_csv_env("BOT_IGNORE_LIST", "nightbot,streamelements")}

API_KEYS = _parse_csv_env("GROQ_API_KEYS")
current_key_idx = 0
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
LOCAL_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")

VAAYA_API_KEYS = _parse_csv_env("VAAYA_API_KEYS")
current_vaaya_key_idx = 0
VAAYA_BASE_URL = os.getenv("VAAYA_BASE_URL", "https://vaaya.ai/api/llm/v1")
VAAYA_MODEL = os.getenv("VAAYA_MODEL", "vaaya/free")

DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "127.0.0.1")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "28419"))
INITIAL_INTERACTION_OFFSET = int(os.getenv("INITIAL_INTERACTION_OFFSET", "0"))

client = AsyncOpenAI(
    base_url=GROQ_BASE_URL,
    api_key=API_KEYS[current_key_idx],
) if API_KEYS else None

vaaya_client = AsyncOpenAI(
    base_url=VAAYA_BASE_URL,
    api_key=VAAYA_API_KEYS[current_vaaya_key_idx],
) if VAAYA_API_KEYS else None


def switch_api_key():
    global current_key_idx, client
    if len(API_KEYS) > 1:
        current_key_idx = (current_key_idx + 1) % len(API_KEYS)
        client = AsyncOpenAI(
            base_url=GROQ_BASE_URL,
            api_key=API_KEYS[current_key_idx],
        )
        logging.info(f"🔄 Switched to API Key {current_key_idx + 1} of {len(API_KEYS)}")


def switch_vaaya_api_key():
    global current_vaaya_key_idx, vaaya_client
    if len(VAAYA_API_KEYS) > 1:
        current_vaaya_key_idx = (current_vaaya_key_idx + 1) % len(VAAYA_API_KEYS)
        vaaya_client = AsyncOpenAI(
            base_url=VAAYA_BASE_URL,
            api_key=VAAYA_API_KEYS[current_vaaya_key_idx],
        )
        logging.info(f"🔄 Switched to Vaaya API Key {current_vaaya_key_idx + 1} of {len(VAAYA_API_KEYS)}")


# Rotate through Groq keys, then fall back to Vaaya
async def call_llm(messages, model=LOCAL_MODEL, temperature=0.7, username="Unknown"):
    global current_key_idx, current_vaaya_key_idx

    user_msgs = [m.get("content", "") for m in messages if m.get("role") == "user"]
    prompt_text = user_msgs[-1] if user_msgs else "Unknown Input"

    failover_terms = (
        "429", "quota", "rate limit", "rate_limit", "insufficient",
        "balance", "401", "402", "403", "unauthorized", "503", "overloaded",
    )

    if client:
        for _ in range(len(API_KEYS)):
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                )
                response_text = (response.choices[0].message.content or "").strip()
                if not response_text:
                    raise ValueError("Empty response from Groq")

                log_interaction_to_db(username, prompt_text, response_text, model, temperature)
                return response_text
            except Exception as e:
                error_str = str(e).lower()
                if any(term in error_str for term in failover_terms):
                    logging.warning(f"⚠️ API key {current_key_idx + 1} issue ({e}). Failing over to next key...")
                    switch_api_key()
                else:
                    logging.error(f"⚠️ Groq LLM API Error: {e}")
                    break

    if VAAYA_API_KEYS and vaaya_client:
        logging.warning(f"🔄 Groq unavailable. Falling back to Vaaya ({VAAYA_MODEL})...")
        for _ in range(len(VAAYA_API_KEYS)):
            try:
                response = await vaaya_client.chat.completions.create(
                    model=VAAYA_MODEL,
                    messages=messages,
                    temperature=temperature,
                )
                response_text = (response.choices[0].message.content or "").strip()
                if not response_text:
                    raise ValueError("Empty response from Vaaya")

                log_interaction_to_db(username, prompt_text, response_text, VAAYA_MODEL, temperature)
                return response_text
            except Exception as e:
                error_str = str(e).lower()
                if any(term in error_str for term in failover_terms):
                    logging.warning(f"⚠️ Vaaya API key {current_vaaya_key_idx + 1} issue ({e}). Failing over to next key...")
                    switch_vaaya_api_key()
                else:
                    logging.error(f"❌ Vaaya fallback error: {e}")
                    break

    logging.error("❌ All API keys and fallback providers failed or exhausted.")
    return None


def strip_twitch_emotes(content: str, tags: dict) -> str:
    if not tags or "emotes" not in tags or not tags["emotes"]:
        return content

    emote_str = tags["emotes"]
    positions = []

    try:
        for emote in emote_str.split("/"):
            parts = emote.split(":")
            if len(parts) == 2:
                for pos in parts[1].split(","):
                    start, end = pos.split("-")
                    positions.append((int(start), int(end)))
    except Exception as e:
        logging.error(f"Error parsing emotes: {e}")
        return content

    positions.sort(key=lambda x: x[0], reverse=True)

    result = content
    for start, end in positions:
        result = result[:start] + result[end + 1:]

    return " ".join(result.split())


KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u31F0-\u31FF\uFF65-\uFF9F]")
KANJI_RE = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF]")
FOREIGN_ALPHA_RE = re.compile(
    r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F\u0600-\u06FF\u0E00-\u0E7F]"
)
FOREIGN_WORDS_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\uAC00-\uD7AF]{2,}")
# Chinese/Cantonese chars not used in Japanese Shinjitai Kanji-only chat
CN_CHARS_RE = re.compile(
    r"[这那哪什吗呢吧啊哦哈啦呀咱们得着过给让把被从对跟但虽已欢谢游戏厉帅爱听说话问题买卖开关进你他她它谁怎样为还没很看啲嘅係唔冇咗咩靚佢嗎們這會說關點]"
)
CN_WORDS = (
    "加油", "你好", "牛逼", "支持", "主播", "大家", "可以", "非常",
    "喜欢", "早上好", "晚上好", "真好", "太棒", "厉害", "可惜", "痛失",
)


def should_ignore_message(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) > 200:
        return True
    if len(stripped) == 1:
        return True
    if re.fullmatch(r"[\d\W_８９０１２３４５６７]+", stripped):
        return True
    if re.fullmatch(r"[wｗ]+", stripped, re.IGNORECASE):
        return True
    return False


def is_japanese_message(text: str) -> bool:
    cleaned = re.sub(r"@\w+", "", text).strip()
    if should_ignore_message(cleaned):
        return True

    kana_count = len(KANA_RE.findall(cleaned))
    kanji_count = len(KANJI_RE.findall(cleaned))
    foreign_count = len(FOREIGN_ALPHA_RE.findall(cleaned))

    if kana_count > 0:
        jp_total = kana_count + kanji_count
        foreign_words = len(FOREIGN_WORDS_RE.findall(cleaned))
        if foreign_count > jp_total * 3 and foreign_words >= 3:
            return False
        return True

    if kanji_count > 0:
        if foreign_count > kanji_count * 2:
            return False
        if any(w in cleaned for w in CN_WORDS) or CN_CHARS_RE.search(cleaned):
            return False
        if kanji_count >= 9:
            return False
        return True

    return False


async def generate_learning_content(text_input: str, username: str) -> str | None:
    prompt = f"""
    Analyze the following input text: "{text_input}"

    Your Goal: Help a Japanese speaker learn English.

    Instructions:
    1. If the input is Japanese (e.g., "今日は"), translate it to English first. That translation is the "Target English".
    2. If the input is English (e.g., "Hello"), that input is the "Target English".

    Output the result in this STRICT single-line format:
    [英語: [Target English]] - [意味: [Japanese Translation]] - [発音: [Katakana pronunciation of the Target English]]
    """
    return await call_llm([{"role": "user", "content": prompt}], temperature=0.3, username=username)


def contains_link(text: str) -> bool:
    url_pattern = re.compile(r"https?://\S+|www\.\S+")
    return bool(url_pattern.search(text))


def is_bot_tagged(text: str) -> bool:
    return bool(BOT_USERNAME) and f"@{BOT_USERNAME.lower()}" in text.lower()


async def translate_text(text: str, username: str, foreign_only: bool = False) -> str | None:
    if foreign_only:
        system_prompt = """You are an expert Twitch chat translator.
Rule 1: Translate the user's message into natural, casual Japanese internet slang suitable for Twitch/Discord.
Rule 2: If the user's text is ALREADY Japanese (including romaji Japanese like 'konnichiwa', 'ohayou', 'yada', 'omae'), output ONLY: [SKIP]
Rule 3: Do NOT translate or include any leftover Twitch emotes, BTTV emotes, or usernames.
Rule 4: Output ONLY the Japanese translation (or [SKIP]). Never explain, never add notes."""
    else:
        system_prompt = """
You are an expert Twitch chat translator. 

Rule 1: If the user's text is in Japanese -> Translate it to English.
Rule 2: If the user's text is in Korean, English, Spanish, or ANY language other than Japanese -> Translate it to Japanese.
Rule 3: Use natural, casual internet slang suitable for Twitch/Discord.
Rule 4: Do NOT translate or include any leftover Twitch emotes, BTTV emotes, or usernames in the translation.
Rule 5: Output ONLY the translation. Never explain, never add notes.
"""

    result = await call_llm([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": text},
    ], temperature=0, username=username)
    if result and "[SKIP]" in result.upper():
        return None
    return result


async def generate_aggressive_response(message_content: str, username: str) -> str:
    clean_message = re.sub(re.escape(f"@{BOT_USERNAME}"), "", message_content, flags=re.IGNORECASE).strip()
    prompt = f"""You are {BOT_USERNAME} Bot, a sassy and aggressive Japanese Twitch chat bot who gets annoyed when tagged. Someone just tagged you and said: "{clean_message}"

Your personality:
- You're fed up with being bothered
- You use rough, casual Japanese (like だ/である調 or ため口)
- You're sarcastic and confrontational but not extremely vulgar
- You sometimes use mild Japanese internet slang
- You're like an annoyed anime character

Respond in Japanese with an aggressive/annoyed tone. Be creative and contextual to what they said.
Examples of the tone you should use:
- "うるせぇな！" (Shut up!)
- "何だとコラ？" (What did you say?!)
- "いちいちタグ付けすんなよ" (Stop tagging me all the time)
- "めんどくせぇな..." (So annoying...)
- "文句あんのか？" (Got a problem?)

Keep your response under 60 characters and respond ONLY in Japanese. Don't explain anything, just give the aggressive response:"""

    ai_response = await call_llm([{"role": "user", "content": prompt}], temperature=0.8, username=username)
    if ai_response:
        clean_ai_response = ai_response.replace('"', "").replace("'", "").strip()
        return f"{clean_ai_response} @{username}"

    fallback_responses = ["うるせぇな！", "何だとコラ？", "めんどくせぇ...", "いちいちタグ付けすんなよ"]
    return f"{random.choice(fallback_responses)} @{username}"


async def answer_question(question: str, username: str) -> str | None:
    prompt = f"""
    You are a helpful and concise assistant for a Twitch chat.
    A user asked the following question: "{question}"
    
    Rules for your response:
    1. Answer ONLY in Japanese.
    2. Keep the answer very short (under 100 characters) so it fits well in Twitch chat.
    3. Keep the tone friendly and easy to understand.
    4. Format your response as a single continuous line.
    """

    ai_text = await call_llm([{"role": "user", "content": prompt}], temperature=0.7, username=username)
    if ai_text:
        return ai_text.replace("\n", " ").replace("\r", " ")
    return None


class Bot(commands.Bot):
    def __init__(self):
        super().__init__(
            token=TWITCH_TOKEN,
            prefix="!",
            initial_channels=[TWITCH_CHANNEL],
        )
        self.enabled = True
        self.foreign_only = get_setting("foreign_only", "0") == "1"
        self.skipped_jp_count = int(get_setting("skipped_jp_count", "0") or "0")

        self.last_data_received = time.time()

        self.app = web.Application()
        self.app.router.add_get("/", self.web_dashboard)
        self.app.router.add_post("/toggle-mode", self.toggle_mode_handler)
        self.runner = None

    def set_foreign_only(self, enabled: bool):
        self.foreign_only = enabled
        set_setting("foreign_only", "1" if enabled else "0")
        set_setting("skipped_jp_count", str(self.skipped_jp_count))
        mode_name = "FOREIGN-ONLY (Token Saver)" if enabled else "ALL LANGUAGES"
        logging.info(f"🌐 Translation mode set to: {mode_name}")

    async def toggle_mode_handler(self, request):
        self.set_foreign_only(not self.foreign_only)
        raise web.HTTPSeeOther("/")

    async def event_ready(self):
        logging.info(f"✅ Logged in as {self.nick}, listening on #{TWITCH_CHANNEL}")
        channel = self.get_channel(TWITCH_CHANNEL)
        if channel:
            await channel.send("")

        try:
            self.watchdog.start()
        except Exception as e:
            logging.error(f"Failed to start routines: {e}")

        if not self.runner:
            self.runner = web.AppRunner(self.app)
            await self.runner.setup()
            site = web.TCPSite(self.runner, DASHBOARD_HOST, DASHBOARD_PORT)
            await site.start()
            logging.info(f"🌐 Web dashboard started on http://{DASHBOARD_HOST}:{DASHBOARD_PORT}")

    async def web_dashboard(self, request):
        interactions_html = ""
        total_interactions = INITIAL_INTERACTION_OFFSET
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()

            cursor.execute("SELECT COUNT(*) FROM interactions")
            count_result = cursor.fetchone()
            if count_result:
                total_interactions += count_result[0]

            cursor.execute("SELECT timestamp, username, prompt, response FROM interactions ORDER BY id DESC LIMIT 15")
            rows = cursor.fetchall()
            for r in rows:
                time_str = r[0].split("T")[1][:8] if "T" in r[0] else r[0]
                username = r[1]
                prompt = r[2]
                response = r[3]
                interactions_html += f"""
                <div class="bg-panelbg border border-gray-800 rounded-lg p-4 hover:border-twitch transition-colors mb-4">
                    <div class="flex justify-between items-center text-xs text-twitch font-mono mb-3">
                        <span><i class="fa-regular fa-clock"></i> {time_str}</span>
                        <span class="text-gray-400 bg-gray-800/50 px-2 py-1 rounded"><i class="fa-solid fa-user text-[10px] mr-1"></i>{username}</span>
                    </div>
                    <div class="mb-4">
                        <span class="text-[10px] text-gray-500 uppercase tracking-widest block mb-1">Input Prompt</span>
                        <p class="text-gray-300 text-sm font-medium">{prompt}</p>
                    </div>
                    <div class="bg-[#0e0e10] rounded p-3 border-l-2 border-twitch">
                        <span class="text-[10px] text-gray-500 uppercase tracking-widest block mb-1">Response</span>
                        <p class="text-white text-sm">{response}</p>
                    </div>
                </div>
                """
            conn.close()
        except Exception as e:
            interactions_html = f"<div class='text-red-400'>Error loading DB: {e}</div>"

        errors_html = ""
        try:
            with open(SYSTEM_LOG_PATH, "r", encoding="utf-8") as f:
                lines = f.readlines()
                errors = [line for line in lines if "ERROR:" in line or "WARNING:" in line]
                for err in errors[-10:]:
                    errors_html += f"<div class='text-xs font-mono text-red-400 mb-2 border-b border-gray-800/50 pb-2'>{err.strip()}</div>"
        except Exception:
            errors_html = "<div class='text-red-500'>Could not read system log.</div>"

        status_text = "System Online" if self.enabled else "System Offline"
        indicator = (
            '<span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-green-400 opacity-75"></span><span class="relative inline-flex rounded-full h-3 w-3 bg-green-500"></span>'
            if self.enabled
            else '<span class="relative inline-flex rounded-full h-3 w-3 bg-red-500"></span>'
        )
        mode_badge = (
            '<span class="px-3 py-1 rounded-lg text-xs font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"><i class="fa-solid fa-leaf mr-1"></i>Token Saver: Foreign → JP</span>'
            if self.foreign_only
            else '<span class="px-3 py-1 rounded-lg text-xs font-bold bg-twitch/20 text-purple-300 border border-twitch/40"><i class="fa-solid fa-globe mr-1"></i>All Languages (JP ↔ Foreign)</span>'
        )
        toggle_btn_label = "Switch to All Languages" if self.foreign_only else "Enable Foreign-Only (Save Tokens)"
        toggle_btn_cls = (
            "bg-gray-800 hover:bg-gray-700 text-gray-200 border border-gray-600"
            if self.foreign_only
            else "bg-emerald-600 hover:bg-emerald-500 text-white shadow-[0_0_15px_rgba(16,185,129,0.3)]"
        )

        html = f"""
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>{BOT_NAME}</title>
            <script src="https://cdn.tailwindcss.com"></script>
            <link href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/css/all.min.css" rel="stylesheet">
            <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
            <script>
                tailwind.config = {{
                    theme: {{
                        extend: {{
                            fontFamily: {{ sans: ['Inter', 'sans-serif'] }},
                            colors: {{ twitch: '#9146FF', darkbg: '#0e0e10', panelbg: '#18181b' }}
                        }}
                    }}
                }}
            </script>
            <style>
                body {{ background: linear-gradient(135deg, #0e0e10 0%, #1a0b2e 100%); color: #efeff1; min-height: 100vh; margin: 0; }}
                .glass-panel {{ background: rgba(24, 24, 27, 0.7); backdrop-filter: blur(12px); border: 1px solid rgba(255, 255, 255, 0.05); }}
                .custom-scrollbar::-webkit-scrollbar {{ width: 6px; }}
                .custom-scrollbar::-webkit-scrollbar-track {{ background: transparent; }}
                .custom-scrollbar::-webkit-scrollbar-thumb {{ background: #3f3f46; border-radius: 4px; }}
                .custom-scrollbar::-webkit-scrollbar-thumb:hover {{ background: #9146FF; }}
            </style>
            <meta http-equiv="refresh" content="10">
        </head>
        <body class="p-6 md:p-12">
            <div class="max-w-6xl mx-auto">
                <header class="flex flex-col md:flex-row items-start md:items-center justify-between mb-8 pb-6 border-b border-gray-800 gap-4">
                    <div class="flex items-center gap-5">
                        <div class="w-16 h-16 rounded-2xl bg-twitch flex items-center justify-center shadow-[0_0_20px_rgba(145,70,255,0.4)]">
                            <i class="fa-solid fa-robot text-3xl text-white"></i>
                        </div>
                        <div>
                            <h1 class="text-3xl font-extrabold tracking-tight">{BOT_NAME.upper()}</h1>
                            <p class="text-gray-400 text-sm mt-1">Twitch Chat Translation & Commands</p>
                        </div>
                    </div>
                    <div class="flex flex-wrap items-center gap-3">
                        {mode_badge}
                        <div class="glass-panel px-6 py-3 rounded-xl flex items-center gap-3 border-gray-700/50">
                            <div class="relative flex h-3 w-3 flex-shrink-0 items-center justify-center">
                              {indicator}
                            </div>
                            <span class="font-semibold text-sm tracking-wide uppercase text-gray-200">{status_text}</span>
                        </div>
                    </div>
                </header>

                <div class="grid grid-cols-1 lg:grid-cols-3 gap-8">
                    <div class="lg:col-span-1 flex flex-col gap-8">
                        <div class="glass-panel p-6 rounded-2xl shadow-2xl">
                            <h2 class="text-lg font-bold mb-5 text-gray-200 flex items-center gap-3"><i class="fa-solid fa-chart-line text-twitch"></i> Live Telemetry</h2>
                            <div class="bg-darkbg rounded-xl p-4 border border-gray-800/80 mb-4">
                                <p class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Total Logged Responses</p>
                                <p class="text-4xl font-extrabold text-twitch">{total_interactions:,}</p>
                            </div>
                            <div class="bg-darkbg rounded-xl p-4 border border-gray-800/80 mb-4">
                                <p class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">API Calls Saved (JP Skipped)</p>
                                <p class="text-3xl font-extrabold text-emerald-400">{self.skipped_jp_count:,}</p>
                            </div>
                            <form method="POST" action="/toggle-mode">
                                <button type="submit" class="w-full py-2.5 px-4 rounded-xl text-xs font-bold uppercase tracking-wider transition-all cursor-pointer {toggle_btn_cls}">
                                    <i class="fa-solid fa-bolt mr-1"></i> {toggle_btn_label}
                                </button>
                            </form>
                        </div>

                        <div class="glass-panel p-6 rounded-2xl shadow-2xl flex-1 flex flex-col">
                            <h2 class="text-lg font-bold mb-5 text-gray-200 flex items-center gap-3"><i class="fa-solid fa-triangle-exclamation text-red-500"></i> System Alerts</h2>
                            <div class="bg-darkbg rounded-xl p-5 border border-gray-800/80 flex-1 overflow-y-auto custom-scrollbar min-h-[250px]">
                                {errors_html if errors_html else '<div class="h-full flex items-center justify-center text-gray-600 text-sm italic"><p>No recent alerts. System stable.</p></div>'}
                            </div>
                        </div>
                    </div>

                    <div class="lg:col-span-2">
                        <div class="glass-panel p-6 rounded-2xl shadow-2xl h-full flex flex-col">
                            <h2 class="text-lg font-bold mb-5 text-gray-200 flex items-center gap-3"><i class="fa-solid fa-network-wired text-blue-400"></i> Recent Activity</h2>
                            <div class="flex-1 overflow-y-auto custom-scrollbar pr-2 h-[600px]">
                                {interactions_html if interactions_html else '<div class="h-full flex items-center justify-center text-gray-600 text-sm italic"><p>No recent activity found.</p></div>'}
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        return web.Response(text=html, content_type="text/html")

    async def event_raw_data(self, data):
        self.last_data_received = time.time()

    def has_permission(self, message):
        return (
            (bool(CONTROLLED_USER) and message.author.name.lower() == CONTROLLED_USER.lower())
            or message.author.is_mod
            or message.author.is_broadcaster
        )

    async def event_message(self, message):
        if message.echo or not message.content:
            return

        if message.author.name.lower() == self.nick.lower():
            return

        chat_logger.info(f"<{message.author.name}> {message.content}")

        if message.author.name.lower() in BOT_IGNORE_LIST:
            return

        clean_content = strip_twitch_emotes(message.content, message.tags)
        await self.handle_commands(message)

        content = message.content.strip()

        if content.lower() == "!off" and self.has_permission(message):
            self.enabled = False
            logging.info("[DEBUG] Control: Bot Disabled (!off)")
            await message.channel.send("(￣ヘ￣)")
            return

        if content.lower() == "!bot" and self.has_permission(message):
            self.enabled = True
            logging.info("[DEBUG] Control: Bot Enabled (!bot)")
            await message.channel.send("")
            return

        if content.lower() in ("!save", "!foreign") and self.has_permission(message):
            self.set_foreign_only(True)
            await message.channel.send("(・ω・)b [省エネON: 外国語のみ翻訳]")
            return

        if content.lower() == "!all" and self.has_permission(message):
            self.set_foreign_only(False)
            await message.channel.send("(・ω・)b [通常モード: 全言語翻訳]")
            return

        if not self.enabled:
            return

        if is_bot_tagged(content):
            asyncio.create_task(self.process_background_aggressive(content, message))
            return

        if contains_link(content):
            return

        if not content.startswith("!") and not content.startswith("?"):
            if should_ignore_message(clean_content):
                return
            if self.foreign_only and is_japanese_message(clean_content):
                self.skipped_jp_count += 1
                if self.skipped_jp_count % 10 == 0:
                    set_setting("skipped_jp_count", str(self.skipped_jp_count))
                return
            asyncio.create_task(self.process_background_translation(clean_content, message))

    async def event_command_error(self, context: commands.Context, error: Exception):
        if isinstance(error, commands.CommandNotFound):
            return
        logging.error(f"Command error: {error}")

    async def process_background_translation(self, clean_content, message):
        try:
            translated = await translate_text(clean_content, message.author.name, foreign_only=self.foreign_only)
            if translated:
                formatted = f"{translated} [{message.author.name}]"
                await message.channel.send(formatted)
        except Exception as e:
            logging.error(f"Background translation handling error: {e}")

    async def process_background_aggressive(self, content, message):
        try:
            aggressive_response = await generate_aggressive_response(content, message.author.name)
            await message.channel.send(aggressive_response)
        except Exception as e:
            logging.error(f"Background aggressive handling error: {e}")

    @routines.routine(minutes=5)
    async def watchdog(self):
        # Force reconnect if no IRC data arrives for 15 minutes
        if time.time() - self.last_data_received > 900:
            logging.error("🔴 Watchdog timeout: No data from Twitch for 15 minutes. Forcing reconnect...")
            self.loop.stop()

    @commands.command(name="e")
    async def learn_english_command(self, ctx: commands.Context):
        if not self.enabled:
            return
        command_prefix = f"{ctx.prefix}{ctx.command.name}"
        text_to_learn = ctx.message.content[len(command_prefix):].strip()
        if not text_to_learn:
            await ctx.send(f"@{ctx.author.name} !e [学習したい英語]")
            return
        logging.info(f"Triggered !e with text: '{text_to_learn}'")

        learning_material = await generate_learning_content(text_to_learn, ctx.author.name)
        if learning_material:
            await ctx.send(learning_material)
        else:
            await ctx.send(f"@{ctx.author.name} 教材の生成に失敗した。")

    @commands.command(name="q")
    async def question_command(self, ctx: commands.Context):
        if not self.enabled:
            return

        command_prefix = f"{ctx.prefix}{ctx.command.name}"
        question = ctx.message.content[len(command_prefix):].strip()

        if not question:
            await ctx.send(f"@{ctx.author.name} !q [質問]")
            return

        logging.info(f"Triggered !q with text: '{question}'")

        answer = await answer_question(question, ctx.author.name)
        if answer:
            logging.info(f"Bot answering: '{answer}'")
            await ctx.send(f"@{ctx.author.name} {answer}")
        else:
            await ctx.send(f"@{ctx.author.name} エラーが発生しました。")


if __name__ == "__main__":
    if not TWITCH_TOKEN or not TWITCH_CHANNEL:
        logging.error("Missing TWITCH_TOKEN or TWITCH_CHANNEL in .env")
        sys.exit(1)

    while True:
        try:
            logging.info(f"🚀 Starting {BOT_NAME}...")
            Bot().run()
        except Exception as e:
            logging.error(f"Bot crashed with error: {e}")
            logging.info("Reconnecting in 10 seconds...")
            time.sleep(10)
        else:
            logging.info("Bot exited cleanly. Restarting in 10 seconds...")
            time.sleep(10)
