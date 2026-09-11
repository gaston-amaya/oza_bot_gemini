import os
import re
import json
import random
import sys
import time
import asyncio
import logging
import langid

from twitchio.ext import commands, routines
from openai import AsyncOpenAI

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
CONTROLLED_USER = "your_admin_user"

BOT_IGNORE_LIST = {
    "nightbot",
    "streamelements",
    "ignored_bot",
}

LATEST_VIDEO_URL = "https://youtu.be/EXAMPLE"

# ==============================
# INIT LOCAL LLM (LLaMA via Ollama/LM Studio)
# ==============================
client = AsyncOpenAI(
    base_url="https://ollama.com/v1", 
    api_key="REDACTED_API_KEY"
)
LOCAL_MODEL = "gemma4:31b"
# api_key_sk_acc=REDACTED_API_KEY
# api_key_dev_acc=REDACTED_API_KEY
# api_key_345_acc=REDACTED_API_KEY
# ==============================
# HELPER FUNCTIONS
# ==============================
def is_japanese(text: str) -> bool:
    # Test comment
    # 1. The Kana Check (Instant & 100% Accurate for most Japanese)
    if re.search(r'[\u3040-\u309F\u30A0-\u30FF]', text):
        return True
        
    # 2. The Pure-Kanji Twitch Dictionary 
    pure_kanji_words = [
        "今日", "明日", "昨日", "了解", "最高", "最低", 
        "草", "神", "天才", "本当", "嘘", "配信", 
        "無理", "完璧", "感謝", "復活", "終了", "初見",
        "意味", "正解", "大草原", "爆笑", "笑", "日本語", 
        "草草"
    ]
    if any(word in text for word in pure_kanji_words):
        return True

    # 3. The Chinese Grammar Filter (Fixes the "難攻不落" issue)
    chinese_grammar_markers = ["我", "你", "他", "她", "们", "是", "了", "吗", "呢", "这", "那", "谁", "很", "和", "说"]
    
    is_pure_kanji = bool(re.fullmatch(r'[\u4E00-\u9FFF\s]+', text))
    
    if is_pure_kanji:
        if any(marker in text for marker in chinese_grammar_markers):
            return False
        return True
        
    # 4. The langid Fallback
    lang, confidence = langid.classify(text)
    return lang == 'ja'
    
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

async def generate_learning_content(text_input: str) -> str | None:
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
        response = await client.chat.completions.create(
            model=LOCAL_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3 
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        logging.error(f"⚠️ Learning content generation error: {e}")
    return None

def contains_link(text: str) -> bool:
    url_pattern = re.compile(r'https?://\S+|www\.\S+')
    return bool(url_pattern.search(text))

def is_bot_tagged(text: str) -> bool:
    return "@your_bot_username" in text.lower()

async def translate_text(text: str) -> str | None:
    cleaned = strip_emotes(text)
    if not cleaned:
        return None

    # Python (via langid) decides the language, NOT the local LLM
    if is_japanese(cleaned):
        system_prompt = (
           """
You are an expert Japanese → English translator specializing in:

- Japanese internet slang
- Twitch chat
- Discord
- Twitter/X
- TikTok comments
- VTubers
- Anime and gaming communities
- Dead by Daylight terminology

Rules:
- Translate into natural, casual English.
- Translate naturally, not literally.
- Interpret internet slang before interpreting grammar.
- Preserve the original tone (joking, sarcastic, excited, etc.).
- Preserve repeated expressions like www when appropriate (e.g. "lol", "lmao").
- If a phrase has multiple meanings, choose the interpretation most likely in an online conversation.
- Never explain.
- Never add notes.
- Output ONLY the English translation.
"""
        )
    else:
        system_prompt = (
            """
You are an expert translator translating any language into Japanese.

You specialize in:
- Japanese internet slang
- Twitch chat
- Discord
- Twitter/X
- TikTok comments
- VTubers
- Anime and gaming communities
- Dead by Daylight terminology

Rules:
- Assume the text is an informal online conversation unless it clearly appears to be formal writing.
- Translate into natural, casual Japanese.
- Use wording that a native Japanese speaker would naturally type online.
- Use common Japanese internet slang when appropriate.
- Preserve the original tone (joking, sarcastic, excited, etc.).
- Never explain.
- Never add notes.
- Output ONLY the Japanese translation.
"""
        )

    try:
        response = await client.chat.completions.create(
            model=LOCAL_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": cleaned}
            ],
            temperature=0
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        logging.error(f"⚠️ Translation error: {e}")
    
    return None

async def generate_aggressive_response(message_content: str, username: str) -> str:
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
        response = await client.chat.completions.create(
            model=LOCAL_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.8 
        )
        ai_response = response.choices[0].message.content.strip().replace('"', "").replace("'", "").strip()
        return f"{ai_response} @{username}"
    except Exception as e:
        logging.error(f"⚠️ Error generating aggressive response: {e}")

    fallback_responses = ["うるせぇな！", "何だとコラ？", "めんどくせぇ...", "いちいちタグ付けすんなよ"]
    return f"{random.choice(fallback_responses)} @{username}"

async def answer_question(question: str) -> str | None:
    prompt = f"""
    You are a helpful and concise assistant for a Twitch chat.
    A user asked the following question: "{question}"
    
    Rules for your response:
    1. Answer ONLY in Japanese.
    2. Keep the answer very short (under 100 characters) so it fits well in Twitch chat.
    3. Keep the tone friendly and easy to understand.
    4. Format your response as a single continuous line.
    """
    try:
        response = await client.chat.completions.create(
            model=LOCAL_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7 
        )
        ai_text = response.choices[0].message.content.strip()
        clean_text = ai_text.replace('\n', ' ').replace('\r', ' ')
        return clean_text
    except Exception as e:
        logging.error(f"⚠️ Question answering error: {e}")
    return None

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
        self.promo_toggle = True

    async def event_ready(self):
        logging.info(f"✅ Logged in as {self.nick}, listening on #{TWITCH_CHANNEL}")
        channel = self.get_channel(TWITCH_CHANNEL)
        if channel:
            await channel.send("")
            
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
            
        # Commands are checked immediately so they never queue up
        await self.handle_commands(message)
            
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
            # Run aggressive response in the background
            asyncio.create_task(self.process_background_aggressive(content, message))
            return

        if contains_link(content):
            return
            
        if not content.startswith('!') and not content.startswith('?'):
            if should_ignore_message(content):
                return
            # Run translation in the background
            asyncio.create_task(self.process_background_translation(content, message))

    # ==============================
    # ASYNC BACKGROUND WORKERS
    # ==============================
    async def process_background_translation(self, content, message):
        try:
            translated = await translate_text(content)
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

    # ==============================
    # COMMANDS
    # ==============================
    @commands.command(name='links')
    async def links_command(self, ctx):
        await self.post_promotion_message(ctx.channel)

    async def post_promotion_message(self, channel):
        if self.promo_toggle:
            message = (
                "小沢くいんの最新情報はこちら！👑 "
                "フォローとチャンネル登録をお願いします！ "
                f"YouTube: https://www.youtube.com/@YourChannel | "
                f"TikTok: https://www.tiktok.com/@YourChannel | "
                f"X: https://x.com/YourChannel"
            )
        else:
            message = (
                "【購入品紹介】大人になってからのたまごっち沼がヤバい👇"
                f"{LATEST_VIDEO_URL}"
            )

        await channel.send(message)
        
        self.promo_toggle = not self.promo_toggle
        self.message_count_since_last_promo = 0
        self.last_promo_time = time.time()
        logging.info(f"✅ Posted promotion message (General: {not self.promo_toggle})")

    @routines.routine(minutes=15)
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
        
        learning_material = await generate_learning_content(text_to_learn)
        if learning_material:
            await ctx.send(learning_material)
        else:
            await ctx.send(f"@{ctx.author.name} 教材の生成に失敗した。")
            
    @commands.command(name='q')
    async def question_command(self, ctx: commands.Context):
        if not self.enabled:
            return
            
        command_prefix = f'{ctx.prefix}{ctx.command.name}'
        question = ctx.message.content[len(command_prefix):].strip()
        
        if not question:
            await ctx.send(f"@{ctx.author.name} !q [質問]")
            return
            
        logging.info(f"Triggered !q with text: '{question}'")
        
        answer = await answer_question(question)
        if answer:
            logging.info(f"Bot answering: '{answer}'") 
            await ctx.send(f"@{ctx.author.name} {answer}")
        else:
            await ctx.send(f"@{ctx.author.name} エラーが発生しました。")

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