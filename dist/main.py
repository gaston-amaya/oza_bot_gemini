import os
import re
import json
import random
import sys
import time
import asyncio
import logging


from twitchio.ext import commands, routines
import google.generativeai as genai

# ==============================
# LOGGING SETUP
# ==============================
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", mode="a", encoding="utf-8")
    ]
)

# ==============================
# CONFIGURATION
# ==============================
TWITCH_TOKEN = "REDACTED_TWITCH_TOKEN"
TWITCH_CHANNEL = "your_channel"
GEMINI_API_KEY = "REDACTED_GEMINI_API_KEY"
CONTROLLED_USER = "your_admin_user"

BOT_IGNORE_LIST = {
    "nightbot",
    "streamelements",
    "ignored_bot",
}

LATEST_VIDEO_URL = "https://youtu.be/EXAMPLE"

# ==============================
# INIT GEMINI
# ==============================
genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-2.5-flash")

# ==============================
# HELPER FUNCTIONS
# ==============================
def strip_emotes(text: str) -> str:
    emote_pattern = r"\b([a-z]+[A-Z][a-zA-Z]*|[A-Z][a-z]+[A-Z][a-zA-Z]*)\b"
    return re.sub(emote_pattern, "", text).strip()

def should_ignore_message(text: str) -> bool:
    stripped_of_emotes = strip_emotes(text)
    if not stripped_of_emotes:
        return True
    stripped = stripped_of_emotes
    if len(stripped) > 200:
        return True
    if len(stripped) == 1:
        return True
    if re.fullmatch(r"[^\w]+", stripped):
        return True
    if re.fullmatch(r"[wｗ]+", stripped, re.IGNORECASE):
        return True
    return False

def generate_learning_content(text_input: str) -> str | None:
    """
    入力が日本語なら英語に翻訳し、英語ならその意味を教える。
    出力のラベル（英語、意味、発音）も日本語にする。
    """
    prompt = f"""
    Analyze the following input text: "{text_input}"

    Your Goal: Help a Japanese speaker learn English.

    Instructions:
    1. If the input is Japanese (e.g., "今日は"), translate it to English first. That translation is the "Target English".
    2. If the input is English (e.g., "Hello"), that input is the "Target English".

    Output the result in this STRICT single-line format:
    [英語: [Target English]] - [意味: [Japanese Translation]] - [発音: [Katakana pronunciation of the Target English]]
    """

    try:
        response = model.generate_content([prompt])
        if response and response.text:
            return response.text.strip()
    except Exception as e:
        logging.error(f"⚠️ Learning content generation error: {e}")
    return None

def contains_link(text: str) -> bool:
    url_pattern = re.compile(r'https?://\S+|www\.\S+')
    return bool(url_pattern.search(text))

def is_bot_tagged(text: str) -> bool:
    return "@twitch_bot" in text.lower()

def translate_text(text: str) -> str | None:
    cleaned = strip_emotes(text)
    if not cleaned:
        return None

    prompt = f"""
    You are a professional translator. Follow these rules strictly:
    1. If the text is in Japanese, translate it to **English**.
    2. If the text is in ANY other language (English, Spanish, etc.), translate it to **Casual Japanese**.
    
    Output ONLY the translation. Do not include explanations or the source language name.
    
    Text to translate:
    {cleaned}
    """

    try:
        response = model.generate_content([prompt])
        if response and response.text:
            return response.text.strip()
    except Exception as e:
        logging.error(f"⚠️ Translation error: {e}")
    
    return None

def generate_aggressive_response(message_content: str, username: str) -> str:
    clean_message = re.sub(r'@your_bot_username', '', message_content, flags=re.IGNORECASE).strip()
    prompt = f"""You are your_bot_username Bot, a sassy and aggressive Japanese Twitch chat bot who gets annoyed when tagged. Someone just tagged you and said: "{clean_message}"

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

    fallback_responses = ["うるせぇな！", "何だとコラ？", "めんどくせぇ...", "いちいちタグ付けすんなよ"]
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
        
        self.message_count_since_last_promo = 0
        self.promo_interval_minutes = 2
        self.last_promo_time = time.time() - (self.promo_interval_minutes * 60)
        # ADDED: This keeps track of which message to send (True = General, False = Video)
        self.promo_toggle = True

    async def event_ready(self):
        logging.info(f"✅ Logged in as {self.nick}, listening on #{TWITCH_CHANNEL}")
        channel = self.get_channel(TWITCH_CHANNEL)
        if channel:
            await channel.send("")
            
        # Start the routine loop
        try:
            self.promo_loop.start()
        except Exception as e:
            logging.error(f"Failed to start promo loop: {e}")

    def has_permission(self, message):
        return (
            message.author.name.lower() == CONTROLLED_USER.lower()
            or message.author.is_mod
            or message.author.is_broadcaster
        )

    async def event_message(self, message):
        if message.echo or not message.content:
            return
            
        if message.author.name.lower() == self.nick.lower():
            return
            
        logging.info(f"<{message.author.name}> {message.content}")
        
        if message.author.name.lower() in BOT_IGNORE_LIST:
            return
            
        if not message.content.startswith('!') and not should_ignore_message(message.content):
            self.message_count_since_last_promo += 1

        content = message.content.strip()

        if content.lower() == "!off" and self.has_permission(message):
            self.enabled = False
            logging.info("[DEBUG] Control: Bot Disabled (!damare)")
            await message.channel.send("(￣ヘ￣)")
            return

        if content.lower() == "!bot" and self.has_permission(message):
            self.enabled = True
            logging.info("[DEBUG] Control: Bot Enabled (!bot)")
            await message.channel.send("")
            return

        if not self.enabled:
            return

        if is_bot_tagged(content):
            try:
                aggressive_response = generate_aggressive_response(content, message.author.name)
                await message.channel.send(aggressive_response)
                return
            except Exception as e:
                logging.error(f"Aggressive response error: {e}")
                return

        if contains_link(content):
            return
            
        if not content.startswith('!') and not content.startswith('?'):
            if should_ignore_message(content):
                return
            try:
                translated = translate_text(content)
                if translated:
                    formatted = f"{translated} [{message.author.name}]"
                    await message.channel.send(formatted)
            except Exception as e:
                logging.error(f"Translation send error: {e}")

        await self.handle_commands(message)
        
    @commands.command(name='links')
    async def links_command(self, ctx):
        await self.post_promotion_message(ctx.channel)

    async def post_promotion_message(self, channel):
        # CHECK: Which message should we send?
        if self.promo_toggle:
            # --- Message A: General Socials ---
            message = (
                "小沢くいんの最新情報はこちら！👑 "
                "フォローとチャンネル登録をお願いします！ "
                f"YouTube: https://www.youtube.com/@YourChannel | "
                f"TikTok: https://www.tiktok.com/@YourChannel | "
                f"X: https://x.com/YourChannel"
            )
        else:
            # --- Message B: Specific Latest Video ---
            message = (
                "16万円で絵を買いました👇"
                f"{LATEST_VIDEO_URL}"
            )

        await channel.send(message)
        
        # LOGIC: Flip the toggle for the next time (True becomes False, False becomes True)
        self.promo_toggle = not self.promo_toggle
        
        # RESET counters
        self.message_count_since_last_promo = 0
        self.last_promo_time = time.time()
        logging.info(f"✅ Posted promotion message (General: {not self.promo_toggle})")

    # CHANGED: Use routines.routine instead of commands.loop
    @routines.routine(minutes=20)
    async def promo_loop(self):
        if not self.enabled:
            return

        channel = self.get_channel(TWITCH_CHANNEL)
        if not channel:
            return

        time_elapsed = time.time() - self.last_promo_time
        required_time = self.promo_interval_minutes * 60
        required_chats = 15

        if time_elapsed >= required_time and self.message_count_since_last_promo >= required_chats:
            await self.post_promotion_message(channel)

    @commands.command(name='e')
    async def learn_english_command(self, ctx: commands.Context):
        if not self.enabled:
            return
        command_prefix = f'{ctx.prefix}{ctx.command.name}'
        text_to_learn = ctx.message.content[len(command_prefix):].strip()
        if not text_to_learn:
            await ctx.send(f"@{ctx.author.name} !e [学習したい英語]")
            return
        logging.info(f"Triggered !e with text: '{text_to_learn}'")
        learning_material = generate_learning_content(text_to_learn)
        if learning_material:
            await ctx.send(learning_material)
        else:
            await ctx.send(f"@{ctx.author.name} 教材の生成に失敗した。")

# ==============================
# STARTUP
# ==============================
if __name__ == "__main__":
    while True:
        try:
            logging.info("🚀 Starting your_bot_username Bot...")
            Bot().run()
        except Exception as e:
            logging.error(f"Bot crashed with error: {e}")
            logging.info("Reconnecting in 10 seconds...")
            time.sleep(10)
        else:
            logging.info("Bot exited cleanly. Restarting in 10 seconds...")
            time.sleep(10)