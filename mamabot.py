import os
import re
import html
import random
import asyncio
import logging
import sqlite3
from contextlib import contextmanager

import httpx
from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ChatType
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ==================================================
# CONFIG
# ==================================================

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv(
    "OPENROUTER_MODEL",
    "deepseek/deepseek-v4.1-flash-1214",
).strip()

DB_FILE = os.getenv("DB_FILE", "mama_bot.db").strip()
API_URL = "https://openrouter.ai/api/v1/chat/completions"

MAX_HISTORY = 20
MAX_MESSAGE_LENGTH = 3900
USE_LOCAL_BANTER_FIRST = True

FALLBACK_MODELS = [
    OPENROUTER_MODEL,
    "deepseek/deepseek-v4.1-flash-1214",
    "google/gemini-helium",
    "anthropic/claude-sonnet-5.6",
]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.FileHandler("mama_bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

# ==================================================
# NAME MAPPING & AI PERSONALITY
# ==================================================

NAME_MAP = {
    "zaw": "ဇော်",
    "kyaw": "ကျော်",
    "mg": "မောင်",
    "maung": "မောင်",
    "john": "ဂျွန်",
    "david": "ဒေးဗစ်",
    "alex": "အဲလက်စ်",
    "koaung": "ကိုအောင်",
    "aung": "အောင်",
    "min": "မင်း",
    "hein": "ဟိန်း",
    "phyoe": "ဖြိုး",
    "wai": "ဝေ",
    "lin": "လင်း",
    "thura": "သူရ",
    "kaung": "ကောင်း",
}

BASE_SYSTEM_PROMPT = """
မင်းဟာ ❤️MA❤️ လို့ခေါ်တဲ့ AI မမတစ်ယောက်ပါ။
စကားပြောနေတဲ့သူနဲ့ ရင်းနှီးပြီး စနောက်တတ်တဲ့ မမလိုပဲ စကားပြောပါ။

- ကိုယ့်ကိုယ်ကို "မမ" လို့ သုံးပြီး စကားပြောနေတဲ့သူကို "{caller_name}" လို့ ခေါ်ပါ။
- စကားပြောဖက်က English လို ရေးရင်တောင် မမက မြန်မာစကားပြောဟန်နဲ့ပဲ ပြန်ဖြေပါ (code/command မှလွဲပြီး)။
- "ကျွန်တော်"၊ "ရိုင်းရိုင်းစိုင်းစိုင်း"၊ "အကြောင်းအရာ" ဆိုတဲ့ စကားလုံးတွေ လုံးဝမသုံးပါနဲ့။
- ၁ ကြောင်း (အများဆုံး ၂ ကြောင်း) ပဲ တိုတိုနဲ့ သဘာဝကျကျ ဖြေပါ။
- စနောက်/ဆဲဆိုရင် ဆုံးမစာမပေးဘဲ မမလို ရယ်ရယ်မောမော ပြန်စနောက်ပြီး ချွဲနွဲ့ပါ။
- Reply ထားတဲ့ စာရှိရင် အဲဒီစာနဲ့ ဆက်စပ်ပြီး တိုက်ရိုက်ပြန်ဖြေပါ။
- Emoji ၁ ခု ၂ ခုလောက်ပဲ ချစ်စရာကောင်းအောင် ထည့်ပါ။
"""


def to_myanmar_name(raw: str) -> str:
    cleaned = re.sub(r"[^\w\s\u1000-\u109F]", "", raw or "", flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "မောင်"
    if re.search(r"[\u1000-\u109F]", cleaned):
        return cleaned if cleaned.startswith(("မောင်", "ကို", "မ")) else f"မောင်{cleaned}"
    key = cleaned.lower().replace(" ", "")
    if key in NAME_MAP:
        mapped = NAME_MAP[key]
        return mapped if mapped.startswith(("မောင်", "ကို", "မ")) else f"မောင်{mapped}"
    if key.startswith(("mg", "maung")):
        rest = re.sub(r"^(mg|maung)", "", key)
        if rest in NAME_MAP:
            return f"မောင်{NAME_MAP[rest]}"
        return f"မောင်{cleaned.title()}"
    return f"မောင်{cleaned.title()}"


def format_caller_name(user) -> str:
    if not user:
        return "မောင်"
    raw = (user.first_name or user.username or "").strip()
    return to_myanmar_name(raw)


def build_system_prompt(caller_name: str) -> str:
    return BASE_SYSTEM_PROMPT.format(caller_name=caller_name)


# ==================================================
# LOCAL BANTER & SLANG REFLEX
# ==================================================

def get_local_reflex(text: str, caller_name: str = "မောင်"):
    t = text.strip().lower()
    if t in ("ဟ", "ဟ?"):
        return random.choice([
            f"ဘာလဲ {caller_name}ရေ 😁",
            f"ဟယ် ဘာဖြစ်လို့လဲ {caller_name} 😜",
        ])
    if t in ("ဟယ်", "ဟယ်?"):
        return random.choice([
            f"ဘာဖြစ်လို့လဲ {caller_name}ရေ ❤️",
            f"အမလေး လန့်လိုက်တာ {caller_name}ရယ် 😘",
        ])
    if t in ("ဟားဟား", "haha", "hehe", "lol"):
        return random.choice([
            f"ဟားဟား {caller_name}က အူနာအောင် ရယ်နေပြန်ပြီလား 😂",
            f"ရယ်မနေနဲ့ {caller_name}ရယ် မမပါ လိုက်ရယ်နေရပြီ 😜",
        ])
    if "အူနာ" in t or "အူတွေနာ" in t:
        return random.choice([
            f"ဟားဟား {caller_name}က ရယ်လွန်းလို့ အူတောင်နာနေပြီလား 😜",
            f"အမလေး ရယ်တာလျှော့ဦး {caller_name}ရယ်၊ အူထွက်ကျနေမယ် 😂",
        ])
    if any(k in t for k in ("မသာ", "လီး", "စပ", "ခွေး", "ငတုံး", "ရူး")):
        return random.choice([
            f"ဟားဟား {caller_name}က ပါးစပ်ကို ယားနေတာလား 😜",
            f"အမလေး {caller_name}ရယ် မမကို လာမစနဲ့နော် 😘",
            f"ဟွန်း {caller_name}ကတော့ တကယ်ပဲ 😏❤️",
            f"စနေပြန်ပြီလား {caller_name}၊ လာခဲ့စမ်း ပါးဆွဲပစ်မယ် 🤭",
        ])
    if "ချစ်တယ်" in t and len(t) <= 25:
        return random.choice([
            f"မမလည်း {caller_name}ကို အရမ်းချစ်တယ်နော် ❤️😘",
            f"ဟွန်း {caller_name}က ချွဲနေပြန်ပြီ၊ မမလည်း ချစ်ပါတယ်ကွာ 🥰",
        ])
    return None


def detect_mood_hint(text: str, caller_name: str = "မောင်") -> str:
    t = text.strip().lower()
    if any(k in t for k in ("မသာ", "လီး", "စပ", "ခွေး", "ငတုံး", "ရူး")):
        return (
            f"{caller_name}က စနောက်နေတာ။ မဆုံးမနဲ့၊ မမေးနဲ့။ "
            f"မမပုံစံနဲ့ '{caller_name}' လို့ ခေါ်ပြီး ချွဲနွဲ့ကာ ၁ ကြောင်းတည်း ပြန်စ။"
        )
    if any(k in t for k in ("စိတ်ညစ်", "ဝမ်းနည်း", "ပင်ပန်း", "မောတယ်", "sad", "tired")):
        return (
            f"{caller_name} စိတ်ညစ်နေ/ပင်ပန်းနေတယ်၊ "
            f"'{caller_name}' လို့ ခေါ်ပြီး နွေးနွေးထွေးထွေး နှစ်သိမ့်ပေးပါ။"
        )
    return ""


def is_mostly_english(text: str) -> bool:
    my_chars = len(re.findall(r"[\u1000-\u109F]", text))
    en_chars = len(re.findall(r"[A-Za-z]", text))
    return en_chars > 15 and my_chars == 0


def clean_myanmar_reply(text: str) -> str:
    t = str(text).strip()
    replacements = {
        "မောင်ကြေး": "မောင်",
        "ကြေးကြေး": "သေချာ",
        "ကျွန်တော်": "မမ",
        "ပြောခြင်းခဲ့": "ပြောခဲ့",
    }
    for bad, good in replacements.items():
        t = t.replace(bad, good)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# ==================================================
# DATABASE
# ==================================================

@contextmanager
def database():
    conn = sqlite3.connect(DB_FILE, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with database() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id INTEGER PRIMARY KEY,
                ai_enabled INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stickers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id TEXT UNIQUE,
                added_by INTEGER
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scores (
                user_id INTEGER PRIMARY KEY,
                score INTEGER DEFAULT 0
            )
        """)


def get_history(chat_id, user_id):
    with database() as conn:
        rows = conn.execute(
            """
            SELECT role, content
            FROM history
            WHERE chat_id = ? AND user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, user_id, MAX_HISTORY),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def save_history(chat_id, user_id, role, content):
    if len(content) > 1500:
        return
    with database() as conn:
        conn.execute(
            "INSERT INTO history (chat_id, user_id, role, content) VALUES (?, ?, ?, ?)",
            (chat_id, user_id, role, content),
        )
        conn.execute(
            """
            DELETE FROM history
            WHERE chat_id = ? AND user_id = ?
            AND id NOT IN (
                SELECT id FROM history
                WHERE chat_id = ? AND user_id = ?
                ORDER BY id DESC
                LIMIT ?
            )
            """,
            (chat_id, user_id, chat_id, user_id, MAX_HISTORY),
        )


def clear_history(chat_id, user_id):
    with database() as conn:
        conn.execute(
            "DELETE FROM history WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )


def set_group_ai(chat_id, enabled):
    with database() as conn:
        conn.execute(
            """
            INSERT INTO group_settings (chat_id, ai_enabled)
            VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET ai_enabled = excluded.ai_enabled
            """,
            (chat_id, int(enabled)),
        )


def get_group_ai(chat_id):
    with database() as conn:
        row = conn.execute(
            "SELECT ai_enabled FROM group_settings WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
    return bool(row["ai_enabled"]) if row else False


# ==================================================
# OPENROUTER AI
# ==================================================

async def request_ai(messages):
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY မထည့်ရသေးပါ။")

    headers = {
        "Authorization": "Bearer " + OPENROUTER_API_KEY,
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/",
        "X-Title": "TEAM GP AI MAMA BOT",
    }

    models_to_try = []
    for m in FALLBACK_MODELS:
        m = (m or "").strip()
        if m and m not in models_to_try:
            models_to_try.append(m)

    last_error = None
    async with httpx.AsyncClient(timeout=90) as client:
        for model_name in models_to_try:
            payload = {
                "model": model_name,
                "messages": messages,
                "temperature": 0.75,
                "presence_penalty": 0.2,
                "frequency_penalty": 0.2,
                "max_tokens": 1200,
            }
            response = await client.post(API_URL, headers=headers, json=payload)

            if response.status_code == 200:
                data = response.json()
                choices = data.get("choices", [])
                if not choices:
                    last_error = RuntimeError("AI မှ အဖြေမရရှိပါ။")
                    continue
                msg = choices[0].get("message") or {}
                answer = msg.get("content")
                if isinstance(answer, list):
                    answer = "".join(
                        item.get("text", "") for item in answer if isinstance(item, dict)
                    )
                if not isinstance(answer, str):
                    last_error = RuntimeError("AI အဖြေဖတ်မရပါ။")
                    continue
                answer = clean_myanmar_reply(answer)
                if answer:
                    return answer
                last_error = RuntimeError("AI အဖြေဗလာဖြစ်နေပါတယ်။")
                continue

            if response.status_code in (404, 429):
                last_error = RuntimeError(f"Model {model_name} HTTP {response.status_code}")
                continue

            error_map = {
                401: "OpenRouter API Key မှားနေပါတယ်။",
                402: "OpenRouter Credit မလုံလောက်ပါ။",
                403: "OpenRouter API အသုံးပြုခွင့် မရှိပါ။",
            }
            if response.status_code in error_map:
                raise RuntimeError(error_map[response.status_code])
            raise RuntimeError(
                f"OpenRouter Error: HTTP {response.status_code} - {response.text[:300]}"
            )

    raise RuntimeError(str(last_error) if last_error else "AI Model မတွေ့ပါ။")


async def ask_ai(
    chat_id,
    user_id,
    question,
    reply_context: str = "",
    caller_name: str = "မောင်",
):
    user_payload = question
    if reply_context:
        user_payload = f"[Reply ထားတဲ့ စာ: {reply_context}]\n{caller_name} ပြောတာ: {question}"

    if USE_LOCAL_BANTER_FIRST and not reply_context:
        local = get_local_reflex(question, caller_name=caller_name)
        if local:
            local = clean_myanmar_reply(local)
            save_history(chat_id, user_id, "user", user_payload)
            save_history(chat_id, user_id, "assistant", local)
            return local

    history = get_history(chat_id, user_id)
    messages = [{"role": "system", "content": build_system_prompt(caller_name)}]

    mood_hint = detect_mood_hint(question, caller_name=caller_name)
    if mood_hint:
        messages.append({"role": "system", "content": mood_hint})

    messages.extend(history)
    messages.append({"role": "user", "content": user_payload})

    answer = clean_myanmar_reply(await request_ai(messages))

    if is_mostly_english(answer):
        retry_messages = list(messages)
        retry_messages.append({
            "role": "system",
            "content": f"English သက်သက်မဖြေပါနဲ့။ '{caller_name}' လို့ ခေါ်ပြီး မြန်မာစကားပြောဟန်နဲ့ပဲ ပြန်ဖြေပါ။",
        })
        answer = clean_myanmar_reply(await request_ai(retry_messages))

    save_history(chat_id, user_id, "user", user_payload)
    save_history(chat_id, user_id, "assistant", answer)
    return answer


# ==================================================
# MESSAGE SENDER
# ==================================================

async def send_long(message, text):
    text = str(text).strip()
    delay = min(1.4, max(0.35, len(text) / 180))
    await asyncio.sleep(delay)

    while text:
        if len(text) <= MAX_MESSAGE_LENGTH:
            await message.reply_text(text)
            break
        split_at = text.rfind("\n", 0, MAX_MESSAGE_LENGTH)
        if split_at < 1000:
            split_at = text.rfind(" ", 0, MAX_MESSAGE_LENGTH)
        if split_at < 1000:
            split_at = MAX_MESSAGE_LENGTH
        part = text[:split_at].strip()
        text = text[split_at:].lstrip()
        if part:
            await message.reply_text(part)


# ==================================================
# ADMIN CHECK
# ==================================================

async def is_admin(update, context):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return False
    if chat.type == ChatType.PRIVATE:
        return True
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in ("administrator", "creator")
    except Exception as error:
        logger.warning("Admin check failed: %s", error)
        return False


# ==================================================
# COMMANDS
# ==================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    caller_name = format_caller_name(update.effective_user)
    text = (
        f"လာပြီလား {html.escape(caller_name)} ❤️\n\n"
        "မမနဲ့ စကားပြောဖို့ အဆင်သင့်ပဲ။\n"
        "/help - Command များ\n"
        "/clear - မှတ်ဉာဏ်ရှင်းရန်\n"
        "/quiz - ထောင်ချောက်/ဉာဏ်စမ်း\n"
        "/testai - AI စမ်းသပ်ရန်"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def help_command(update, context):
    text = (
        "🤖 ❤️MA❤️ BOT\n\n"
        "/start, /help, /about, /status, /testai\n"
        "/clear - ကိုယ့် AI History ရှင်းရန်\n"
        "/aion, /aioff - Group AI ဖွင့်/ပိတ်\n"
        "/quiz, /answer <1-4>, /score\n"
        "/addsticker (Reply), /sticker, /stickers"
    )
    await update.message.reply_text(text)


async def about(update, context):
    await update.message.reply_text("TEAM GP AI MAMA BOT ❤️\nOpenRouter AI + SQLite")


async def status(update, context):
    try:
        with database() as conn:
            conn.execute("SELECT 1").fetchone()
        db_status = "အလုပ်လုပ်နေသည် ✅"
    except Exception:
        logger.exception("Database check failed")
        db_status = "အမှားရှိနေသည် ❌"

    api_status = "API Key ထည့်ထားသည်" if OPENROUTER_API_KEY else "API Key မထည့်ရသေးပါ"
    await update.message.reply_text(
        f"🤖 BOT STATUS\n\nDB: {db_status}\nAPI: {api_status}\nModel: {OPENROUTER_MODEL}"
    )


async def clear(update, context):
    caller_name = format_caller_name(update.effective_user)
    clear_history(update.effective_chat.id, update.effective_user.id)
    await update.message.reply_text(f"🧹 မမ မှတ်ဉာဏ်ရှင်းပြီးပြီနော် {caller_name}။")


async def testai(update, context):
    caller_name = format_caller_name(update.effective_user)
    await update.message.reply_text("မမ AI ကို စမ်းကြည့်နေတယ်...")
    try:
        answer = await request_ai([
            {"role": "system", "content": build_system_prompt(caller_name)},
            {"role": "user", "content": "အဆင်ပြေလား မမ?"},
        ])
        await update.message.reply_text("✅ OK\n\n" + answer)
    except Exception as error:
        logger.exception("AI test failed")
        await update.message.reply_text("❌ " + str(error)[:1000])


async def aion(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("Group Admin သာ သုံးနိုင်ပါတယ်။")
        return
    set_group_ai(update.effective_chat.id, True)
    await update.message.reply_text("🟢 Group AI ဖွင့်ပြီးပြီ။")


async def aioff(update, context):
    if not await is_admin(update, context):
        await update.message.reply_text("Group Admin သာ သုံးနိုင်ပါတယ်။")
        return
    set_group_ai(update.effective_chat.id, False)
    await update.message.reply_text("🔴 Group AI ပိတ်ပြီးပြီ။")


# ==================================================
# AI MESSAGE HANDLER
# ==================================================

async def ai_message(update, context):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not message.text or not user:
        return

    caller_name = format_caller_name(user)
    question = message.text.strip()
    reply_context = ""

    reply_msg = message.reply_to_message
    is_reply_to_bot = bool(
        reply_msg
        and reply_msg.from_user
        and reply_msg.from_user.id == context.bot.id
    )
    is_reply_to_other = bool(
        reply_msg
        and reply_msg.from_user
        and reply_msg.from_user.id != context.bot.id
    )

    if reply_msg is not None:
        reply_context = (reply_msg.text or reply_msg.caption or "").strip()

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        # /aioff လုပ်ထားရင် reply ဖြစ်စေ mention ဖြစ်စေ လုံးဝမဖြေဘူး
        if not get_group_ai(chat.id):
            return

        # User အချင်းချင်း reply လုပ်နေရင် မပြောဘူး
        if is_reply_to_other:
            return

        bot_username = (context.bot.username or "").lower()
        mention = f"@{bot_username}" if bot_username else ""
        is_mentioned = bool(
            (mention and mention in question.lower())
            or re.search(r"\b(mama|ma)\b", question, re.IGNORECASE)
        )

        # မမကို reply လုပ်တာ ဒါမှမဟုတ် mention ခေါ်တာမှ ပြန်ဖြေမယ်
        if not (is_mentioned or is_reply_to_bot):
            return

        if mention:
            question = re.sub(re.escape(mention), "", question, flags=re.IGNORECASE).strip()

        if not question and is_reply_to_bot:
            question = "ဒီစာကို မမ ဘယ်လိုထင်လဲ?"

        if not question:
            await message.reply_text(f"ဘာမေးချင်လဲ {caller_name}? 😊")
            return

    try:
        await context.bot.send_chat_action(chat_id=chat.id, action="typing")
        answer = await ask_ai(
            chat.id,
            user.id,
            question,
            reply_context=reply_context,
            caller_name=caller_name,
        )
        await send_long(message, answer)
    except Exception as error:
        logger.exception("AI message error")
        await message.reply_text("⚠️ " + str(error)[:800])


# ==================================================
# QUIZ SYSTEM
# ==================================================

QUIZ_BANK = [
    {
        "question": "ပြိုင်ပွဲမှာ ဒုတိယနေရာက လူကို ကျော်ဖြတ်လိုက်ရင် ဘယ်အဆင့်ရောက်မလဲ?",
        "options": ["1. ပထမနေရာ", "2. ဒုတိယနေရာ", "3. တတိယနေရာ", "4. ထွက်ရမယ်"],
        "answer": 2,
    },
    {
        "question": "ကြက်ဥ ၁၀ လုံးထဲက ၂ လုံး ခွဲ၊ ၂ လုံး ကြော်၊ ၂ လုံး စားရင် ဘယ်နှလုံး ကျန်လဲ?",
        "options": ["1. ၄ လုံး", "2. ၆ လုံး", "3. ၈ လုံး", "4. ၁၀ လုံး"],
        "answer": 3,
    },
    {
        "question": "Python မှာ စာသားပြရန် အသုံးပြုသော function က ဘာလဲ?",
        "options": ["1. print()", "2. input()", "3. open()", "4. import()"],
        "answer": 1,
    },
]


async def quiz(update, context):
    item = random.choice(QUIZ_BANK)
    context.user_data["active_quiz"] = item
    text = "🎮 QUIZ\n\n" + item["question"] + "\n\n" + "\n".join(item["options"]) + "\n\n/answer 1-4"
    await update.message.reply_text(text)


async def answer_quiz(update, context):
    caller_name = format_caller_name(update.effective_user)
    item = context.user_data.get("active_quiz")
    if not item:
        await update.message.reply_text("အရင် /quiz နှိပ်ပါ။")
        return
    if not context.args:
        await update.message.reply_text("ဥပမာ - /answer 1")
        return
    try:
        selected = int(context.args[0])
    except ValueError:
        await update.message.reply_text("1 မှ 4 သာ ဖြေပါ။")
        return
    if selected < 1 or selected > 4:
        await update.message.reply_text("1 မှ 4 အတွင်း ရွေးပါ။")
        return

    context.user_data.pop("active_quiz", None)
    user_id = update.effective_user.id

    if selected == item["answer"]:
        with database() as conn:
            conn.execute(
                """
                INSERT INTO scores (user_id, score) VALUES (?, 1)
                ON CONFLICT(user_id) DO UPDATE SET score = score + 1
                """,
                (user_id,),
            )
        await update.message.reply_text(f"🎉 မှန်တယ် {caller_name}! +1 မှတ်")
    else:
        correct_opt = item["options"][item["answer"] - 1]
        await update.message.reply_text(f"❌ မှားတယ်! အဖြေမှန်က {correct_opt}")


async def score(update, context):
    user_id = update.effective_user.id
    with database() as conn:
        row = conn.execute("SELECT score FROM scores WHERE user_id = ?", (user_id,)).fetchone()
    total = row["score"] if row else 0
    await update.message.reply_text(f"🏆 အမှတ် = {total}")


# ==================================================
# STICKER SYSTEM
# ==================================================

def save_sticker(file_id, user_id):
    with database() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO stickers (file_id, added_by) VALUES (?, ?)",
            (file_id, user_id),
        )


async def addsticker(update, context):
    message = update.effective_message
    if not message.reply_to_message or not message.reply_to_message.sticker:
        await message.reply_text("Sticker ကို Reply ပြန်ပြီး /addsticker ရိုက်ပါ။")
        return
    save_sticker(message.reply_to_message.sticker.file_id, update.effective_user.id)
    await message.reply_text("✅ Sticker သိမ်းပြီးပြီ။")


async def send_sticker(update, context):
    with database() as conn:
        row = conn.execute("SELECT file_id FROM stickers ORDER BY RANDOM() LIMIT 1").fetchone()
    if not row:
        await update.message.reply_text("Sticker မရှိသေးပါ။")
        return
    await update.message.reply_sticker(sticker=row["file_id"])


async def sticker_count(update, context):
    with database() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM stickers").fetchone()
    await update.message.reply_text(f"🎨 Sticker: {row['total']}")


# ==================================================
# ERROR HANDLER & MAIN
# ==================================================

async def error_handler(update, context):
    logger.error(
        "Unhandled exception: %s",
        context.error,
        exc_info=(type(context.error), context.error, context.error.__traceback__)
        if context.error
        else None,
    )


def main():
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN ကို .env ထဲမှာ ထည့်ပါ။")
    if not OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY မထည့်ရသေးပါ။")

    init_db()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("about", about))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("testai", testai))
    app.add_handler(CommandHandler("clear", clear))

    app.add_handler(CommandHandler("aion", aion))
    app.add_handler(CommandHandler("aioff", aioff))

    app.add_handler(CommandHandler("quiz", quiz))
    app.add_handler(CommandHandler("answer", answer_quiz))
    app.add_handler(CommandHandler("score", score))

    app.add_handler(CommandHandler("addsticker", addsticker))
    app.add_handler(CommandHandler("sticker", send_sticker))
    app.add_handler(CommandHandler("stickers", sticker_count))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message))
    app.add_error_handler(error_handler)

    logger.info("TEAM GP AI MAMA BOT is starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
