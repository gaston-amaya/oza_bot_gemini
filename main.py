import os
import re
import json
import random
import sys
import time
import asyncio
import logging

from twitchio.ext import commands
import google.generativeai as genai

# ==============================
# LOGGING SETUP
# ==============================
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),  # show logs live in console
        logging.FileHandler("bot.log", mode="a", encoding="utf-8")  # save to file
    ]
)

# ==============================
# CONFIGURATION
# ==============================
TWITCH_TOKEN = "REDACTED_TWITCH_TOKEN"
TWITCH_CHANNEL = "your_channel"
GEMINI_API_KEY = "REDACTED_GEMINI_API_KEY"
CONTROLLED_USER = "your_admin_user"

# ==============================
# INIT GEMINI
# ==============================
genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-2.5-flash")

# ==============================
# MESSAGE FILTERS
# ==============================
def should_ignore_message(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) == 1:
        return True
    if re.fullmatch(r"[^\w]+", stripped):
        return True
    if re.fullmatch(r"[wｗ]+", stripped, re.IGNORECASE):
        return True
    return False


def strip_emotes(text: str) -> str:
    return re.sub(r"\b[a-z]+[A-Z][a-zA-Z]*\b", "", text).strip()


def is_japanese(text: str) -> bool:
    return any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9faf" for ch in text)


def is_bot_tagged(text: str) -> bool:
    return "@twitch_bot" in text.lower()

# ==============================
# TRANSLATION
# ==============================
def translate_text(text: str) -> str | None:
    cleaned = strip_emotes(text)
    if not cleaned:
        return None

    if is_japanese(cleaned):
        prompt = f'Output ONLY the English translation of the following Japanese text:\n{cleaned}'
    else:
        prompt = f'Output ONLY the Casual Japanese translation of the following text:\n{cleaned}'

    try:
        response = model.generate_content([prompt])
        if response and response.text:
            return response.text.strip()
    except Exception as e:
        logging.error(f"⚠️ Translation error: {e}")
    return None

def generate_aggressive_response(message_content: str, username: str) -> str:
    """
    Generate an aggressive Japanese response using Gemini AI.
    """
    # Remove the @twitch_bot mention from the message for context
    clean_message = re.sub(r'@twitch_bot', '', message_content, flags=re.IGNORECASE).strip()
    
    prompt = f"""You are Twitch Bot, a sassy and aggressive Japanese Twitch chat bot who gets annoyed when tagged. Someone just tagged you and said: "{clean_message}"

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

    try:
        response = model.generate_content([prompt])
        if response and response.text:
            ai_response = response.text.strip().replace('"', "").replace("'", "").strip()
            return f"{ai_response} @{username}"
    except Exception as e:
        logging.error(f"⚠️ Error generating aggressive response: {e}")

    fallback_responses = [
        "うるせぇな！",
        "何だとコラ？",
        "めんどくせぇ...",
        "いちいちタグ付けすんなよ"
    ]
    return f"{random.choice(fallback_responses)} @{username}"

# ==============================
# TWITCH BOT CLASS
# ==============================
class Bot(commands.Bot):
    def __init__(self):
        super().__init__(
            token=TWITCH_TOKEN,
            prefix="!",
            initial_channels=[TWITCH_CHANNEL],
        )
        self.enabled = True

    async def event_ready(self):
        logging.info(f"✅ Logged in as {self.nick}, listening on #{TWITCH_CHANNEL}")
        channel = self.get_channel(TWITCH_CHANNEL)
        if channel:
            await channel.send("Twitch Bot V3 powered by Gemini AI is online!")

    def has_permission(self, message):
        """
        Determines if the user can issue control commands.
        """
        return (
            message.author.name.lower() == CONTROLLED_USER.lower()
            or message.author.is_mod
            or message.author.is_broadcaster
        )

    async def event_message(self, message):
        if message.echo or not message.content:
            return
        logging.info(f"<{message.author.name}> {message.content}")
        content = message.content.strip()

        # --- Commands ---
        if content.lower() == "!damare" and self.has_permission(message):
            self.enabled = False
            await message.channel.send("(￣ヘ￣)")
            return

        if content.lower() == "!bot" and self.has_permission(message):
            self.enabled = True
            await message.channel.send("Twitch Bot V3 powered by Gemini AI is online!")
            return
        # ------------------

        if not self.enabled:
            return

        # Check if bot is tagged - priority over normal translation
        if is_bot_tagged(content):
            try:
                aggressive_response = generate_aggressive_response(content, message.author.name)
                await message.channel.send(aggressive_response)
                return
            except Exception as e:
                logging.error(f"⚠️ Aggressive response error: {e}")
                return

        # Normal translation logic
        if should_ignore_message(content):
            return

        try:
            translated = translate_text(content)
            if translated:
                # Only show translation + user
                formatted = f"{translated} [{message.author.name}]"
                await message.channel.send(formatted)
        except Exception as e:
            logging.error(f"⚠️ Translation send error: {e}")

# ==============================
# STARTUP
# ==============================
if __name__ == "__main__":
    while True:
        try:
            logging.info("🚀 Starting Twitch Bot...")
            Bot().run()
        except Exception as e:
            logging.error(f"Bot crashed with error: {e}")
            logging.info("Reconnecting in 10 seconds...")
            time.sleep(10)
        else:
            logging.info("Bot exited cleanly. Restarting in 10 seconds...")
            time.sleep(10)