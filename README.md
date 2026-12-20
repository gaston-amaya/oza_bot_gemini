# Twitch Chat Translation Bot

A Twitch bot that translates chat messages between Japanese and other languages, handles a few chat commands, and serves a small local status dashboard.

![Twitch chat translation example](assets/chat-example.png)

## What it does

- Translates chat messages (JP ↔ other languages), with a foreign-only mode (`!save` / `!foreign`) that filters Japanese locally so it skips unnecessary API calls.
- Strips Twitch emotes before translating and ignores links, short spam, and other bots.
- Chat commands: `!e <text>` (English study line with katakana pronunciation), `!q <question>` (short Japanese reply), plus replies when `@`tagged.
- Mod/owner controls: `!off`, `!bot`, `!save`/`!foreign`, `!all`.
- Rotates across multiple Groq API keys with automatic fallback to Vaaya.
- Local web dashboard at `http://127.0.0.1:28419`.

## Response database & skipping API calls

Every prompt and API response is logged to a local SQLite database (`bot_data.db`). The goal is to keep collecting real chat messages and replies until there is enough data in the database to answer common/repeated messages directly from stored responses and skip external API calls altogether.

## Setup & run

1. Install dependencies:
   ```bash
   pip install twitchio==2.8.0 aiohttp openai
   ```
2. Copy `.env.example` to `.env` and fill in your Twitch token, channel, bot username, and API keys.
3. Run the bot:
   ```bash
   python dist/main.py
   ```
