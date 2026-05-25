import os
import re
import time
import datetime
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
from dotenv import load_dotenv
from database import (
    init_db, save_game_result, get_user_stats, get_user_stats_by_username, get_leaderboard, get_chat_stats,
    get_or_create_daily_word, get_daily_result, save_daily_result,
    get_chat_theme, set_chat_theme,
    get_all_reminders, upsert_reminder, delete_reminder,
    get_solo_mode, toggle_solo_mode,
    save_suggested_word, get_pending_suggested_words,
    approve_suggested_word, deny_suggested_word,
    get_chat_limit, set_chat_limit, get_user_limit, set_user_limit,
    get_daily_usage, get_chat_daily_total, increment_daily_usage, decrement_daily_usage,
    find_user_id_by_name,
)
from game import start_game, check_guess, get_game, end_game, use_hint, get_active_games_in_chat
from arabic import normalize, is_valid_arabic
from renderer import save_grid, THEMES

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")

THEME_NAMES = ["default", "light", "ocean", "colorblind", "kfupm", "pink"]

# Telegram handles (without @) that are exempt from game limits and can use /limit
ADMIN_USERNAMES: set[str] = {"bilalbunk"}

def _is_admin(user) -> bool:
    return bool(user.username) and user.username.lower() in ADMIN_USERNAMES

def _check_game_limit(user_id: int, chat_id: int, language: str) -> tuple[bool, str]:
    """Return (blocked, message). Empty message means not blocked."""
    # DMs are always unlimited
    if chat_id == user_id:
        return False, ""

    usage = get_daily_usage(user_id, chat_id)
    lang_games = usage["en_games"] if language == "EN" else usage["ar_games"]
    total_games = usage["total"]

    # Language-specific limit (user override > chat-wide)
    lang_key = "en_daily" if language == "EN" else "ar_daily"
    effective_lang = get_user_limit(user_id, chat_id, language)
    if effective_lang is None:
        effective_lang = get_chat_limit(chat_id, lang_key)
    if effective_lang is not None and lang_games >= effective_lang:
        label = "English" if language == "EN" else "Arabic"
        return True, (
            f"bum bum You've reached your daily {label} game limit ({effective_lang}).\n"
            f"It will resets at midnight UTC+3!"
        )

    # Total per-player daily limit (user override > chat-wide)
    effective_total = get_user_limit(user_id, chat_id, "ALL")
    if effective_total is None:
        effective_total = get_chat_limit(chat_id, "player_daily")
    if effective_total is not None and total_games >= effective_total:
        return True, (
            f" You've reached your daily game limit ({effective_total}).\n"
            f" Resets at midnight UTC+3!"
        )

    # Chat-wide daily total
    chat_cap = get_chat_limit(chat_id, "chat_daily")
    if chat_cap is not None and get_chat_daily_total(chat_id) >= chat_cap:
        return True, (
            f" This chat has reached its daily game limit ({chat_cap}).\n"
            f" Resets at midnight UTC+3!"
        )

    return False, ""

# ── Multiplayer grid registry ─────────────────────────────────────────────
# Maps (chat_id, message_id) → owner_user_id so replies to any grid find the right game.

_grid_messages: dict[tuple[int, int], int] = {}

def _register_grid(chat_id: int, message_id: int, owner_user_id: int) -> None:
    _grid_messages[(chat_id, message_id)] = owner_user_id

def _unregister_game_grids(owner_user_id: int, chat_id: int) -> None:
    keys = [k for k, v in _grid_messages.items() if k[0] == chat_id and v == owner_user_id]
    for k in keys:
        del _grid_messages[k]

# ── Rate limiting ─────────────────────────────────────────────────────────

_RATE_LIMIT_SECONDS = 3
_last_guess: dict[int, float] = {}

def _is_rate_limited(user_id: int) -> bool:
    now = time.monotonic()
    if now - _last_guess.get(user_id, 0) < _RATE_LIMIT_SECONDS:
        return True
    _last_guess[user_id] = now
    return False

# ── Helpers ───────────────────────────────────────────────────────────────

def _looks_like_guess(text: str, language: str) -> bool:
    if language == "EN":
        return bool(re.fullmatch(r"[A-Za-z]{5}", text.strip()))
    else:
        return is_valid_arabic(text.strip()) and len(normalize(text.strip())) == 5

def _get_username(user) -> str:
    return user.full_name

async def _process_guess(
    update: Update, guess_word: str, user_id: int, chat_id: int,
    guesser_id: int | None = None,
):
    # user_id   — the game owner (whose game we play against)
    # guesser_id — who typed the guess; defaults to owner for single-player
    if guesser_id is None:
        guesser_id = user_id

    if _is_rate_limited(guesser_id):
        await update.message.reply_text("اصبر على رزقك يا مسلم")
        return

    game = get_game(user_id, chat_id)
    if not game:
        await update.message.reply_text("No active game! Start one with /playen or /playar")
        return

    result = check_guess(user_id, chat_id, guess_word)

    if "error" in result:
        if result["error"] == "wrong_length":
            await update.message.reply_text(
                f"❌ Word must be {result['expected']} letters long!"
            )
        elif result["error"] == "already_guessed":
            await update.message.reply_text(
                f"🔁 You already guessed *{result['word']}*! Try a different word.\n"
                f"🔁 لقد جربت *{result['word']}* من قبل! جرب كلمة أخرى.",
                parse_mode="Markdown"
            )
        elif result["error"] == "not_in_wordlist":
            lang = game["language"]
            lang_en = "English" if lang == "EN" else "Arabic"
            lang_ar = "الإنجليزية" if lang == "EN" else "العربية"
            w = result["word"]
            save_suggested_word(w, lang)
            await update.message.reply_text(
                f"❌ '{w}' is not a valid {lang_en} word, try again!\n"
                f"❌ '{w}' ليست كلمة {lang_ar} صحيحة، حاول مرة أخرى!"
            )
        elif result["error"] == "not_arabic":
            await update.message.reply_text("❌ Please enter a valid Arabic word!")
        elif result["error"] == "no_game":
            await update.message.reply_text("No active game! Use /playen or /playar")
        return

    theme = get_chat_theme(chat_id)
    grid_path = f"grid_{user_id}.png"
    save_grid(
        game["attempts"],
        word_length=len(game["word"]),
        language=game["language"],
        path=grid_path,
        theme=theme,
    )

    emoji_map = {"G": "🟩", "Y": "🟨", "X": "⬛"}
    is_ar = game["language"] == "AR"
    emoji_history = "\n".join(
        " ".join(emoji_map[r] for r in (reversed(a["result"]) if is_ar else a["result"]))
        for a in game["attempts"]
    )

    guesser_name = _get_username(update.effective_user)
    guesser_tg_username = update.effective_user.username
    # In multiplayer, prefix each caption with who made the guess
    mp_prefix = f"✏️ *{guesser_name}* guessed:\n" if guesser_id != user_id else ""

    if result["status"] == "won":
        caption = (
            f"{mp_prefix}🎉 {'Solved' if guesser_id != user_id else 'You'} won in {result['attempts']} attempt(s)!\n\n"
            f"{emoji_history}\n\n"
            f"The word was: {result['word']}"
        )
        hints_used = game.get("hints_used", 0)
        save_game_result(guesser_id, guesser_name,
                         chat_id, True, result["attempts"], game["language"],
                         hints_used=hints_used, tg_username=guesser_tg_username)
        if game.get("is_daily"):
            save_daily_result(guesser_id, _daily_date(), game["language"], "won", result["attempts"])
        _unregister_game_grids(user_id, chat_id)
        end_game(user_id, chat_id)
    elif result["status"] == "lost":
        caption = (
            f"{mp_prefix}💀 Game over! All 6 attempts used.\n\n"
            f"{emoji_history}\n\n"
            f"The word was: {result['word']}"
        )
        save_game_result(guesser_id, guesser_name,
                         chat_id, False, result["attempts"], game["language"],
                         tg_username=guesser_tg_username)
        if game.get("is_daily"):
            save_daily_result(guesser_id, _daily_date(), game["language"], "lost", result["attempts"])
        _unregister_game_grids(user_id, chat_id)
        end_game(user_id, chat_id)
    else:
        caption = (
            f"{mp_prefix}{emoji_history}\n\n"
            f"Attempt {result['attempts']}/6 — {result['tries_left']} tries left!"
        )

    with open(grid_path, "rb") as photo:
        sent = await update.message.reply_photo(photo=photo, caption=caption,
                                                 parse_mode="Markdown")
    os.remove(grid_path)
    _register_grid(chat_id, sent.message_id, user_id)

    if result["status"] == "won":
        await update.message.reply_sticker("CAACAgQAAxkBAAFJGc5p_hhTPTc7Vfyzeh91B_qq9VlZ1AACuwsAArYlCFPE-rpQu32UjTsE")

def _daily_date() -> str:
    return datetime.date.today().isoformat()

# ── Commands ──────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Welcome to Wordle Bot!\n\n"
        "Commands:\n"
        "/play — Start a new game\n"
        "/playen — Start English game\n"
        "/playar — Start Arabic game\n"
        "/daily — Play today's shared daily word\n"
        "/hint — Reveal one letter (no streak penalty)\n"
        "/giveup — Reveal the word and end game\n"
        "/stats — Your personal statistics\n"
        "/gcstats — This group's overall stats\n"
        "/leaderboard — Top players in this chat\n"
        "/theme — Choose your grid color theme\n"
        "/reminderon HH:MM — Set daily reminder\n"
        "/reminderoff — Remove daily reminder\n"
        "/help — Show this message\n\n"
        "Just type your 5-letter word to guess!"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Commands:\n"
        "/play — Start a new game\n"
        "/playen — Start English game\n"
        "/playar — Start Arabic game\n"
        "/daily — Play today's shared daily word\n"
        "/hint — Reveal one letter (no streak penalty)\n"
        "/giveup — Reveal the word and end game\n"
        "/stats — Your statistics\n"
        "/gcstats — Group stats\n"
        "/leaderboard — Top players in this chat\n"
        "/theme — Choose grid color theme\n"
        "/reminderon HH:MM — Set daily reminder\n"
        "/reminderoff — Remove daily reminder\n\n"
        "Just type your 5-letter word to guess!"
    )

def _play_keyboard(solo: bool) -> InlineKeyboardMarkup:
    solo_label = "🔒 Solo: ON" if solo else "🔓 Solo: OFF"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🟩 English", callback_data="play_EN"),
            InlineKeyboardButton("🟩 العربية", callback_data="play_AR"),
        ],
        [InlineKeyboardButton(solo_label, callback_data="solo_toggle")],
    ])

async def play(update: Update, context: ContextTypes.DEFAULT_TYPE):
    solo = get_solo_mode(update.effective_user.id)
    await update.message.reply_text(
        "🎮 Choose your language / اختر لغتك:",
        reply_markup=_play_keyboard(solo)
    )

async def play_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    chat_id = query.message.chat_id
    language = query.data.split("_")[1]

    existing = get_game(user_id, chat_id)
    if existing and existing["status"] == "active":
        await query.answer("العب اللعبة الي بديتها طيب", show_alert=True)
        return

    if not _is_admin(query.from_user):
        blocked, msg = _check_game_limit(user_id, chat_id, language)
        if blocked:
            await query.answer(msg, show_alert=True)
            return

    word = start_game(user_id, chat_id, language, solo_mode=get_solo_mode(user_id))
    if not word:
        await query.answer("❌ No words left in the database!", show_alert=True)
        return

    if chat_id != user_id:
        increment_daily_usage(user_id, chat_id, language)

    await query.answer()
    await query.message.delete()

    solo = get_solo_mode(user_id)
    lang_label = "English 🇬🇧" if language == "EN" else "Arabic 🇸🇦"
    solo_tag = " 🔒" if solo else ""
    caption = (
        f"🎮 {lang_label} Wordle started{solo_tag}!\n"
        f"Guess the {len(word)}-letter word.\n"
        f"You have 6 attempts.\n\n"
        f"Just type your guess!"
    )

    theme = get_chat_theme(chat_id)
    grid_path = f"grid_{user_id}_start.png"
    save_grid([], word_length=len(word), language=language, path=grid_path, theme=theme)
    with open(grid_path, "rb") as photo:
        sent = await context.bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
    os.remove(grid_path)
    _register_grid(chat_id, sent.message_id, user_id)

async def _start_game(update: Update, user_id: int, chat_id: int, language: str):
    existing = get_game(user_id, chat_id)
    if existing and existing["status"] == "active":
        await update.message.reply_text("العب اللعبة الي بديتها طيب")
        return

    if not _is_admin(update.effective_user):
        blocked, msg = _check_game_limit(user_id, chat_id, language)
        if blocked:
            await update.message.reply_text(msg)
            return

    solo = get_solo_mode(user_id)
    word = start_game(user_id, chat_id, language, solo_mode=solo)
    if not word:
        await update.message.reply_text("❌ No words left in the database! Ask the admin to add more.")
        return

    if chat_id != user_id:
        increment_daily_usage(user_id, chat_id, language)

    lang_label = "English 🇬🇧" if language == "EN" else "Arabic 🇸🇦"
    solo_tag = " 🔒" if solo else ""
    caption = (
        f"🎮 {lang_label} Wordle started{solo_tag}!\n"
        f"Guess the {len(word)}-letter word.\n"
        f"You have 6 attempts.\n\n"
        f"Just type your guess!"
    )

    theme = get_chat_theme(chat_id)
    grid_path = f"grid_{user_id}_start.png"
    save_grid([], word_length=len(word), language=language, path=grid_path, theme=theme)
    with open(grid_path, "rb") as photo:
        sent = await update.message.reply_photo(photo=photo, caption=caption)
    os.remove(grid_path)
    _register_grid(chat_id, sent.message_id, user_id)

async def playen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _start_game(update, update.effective_user.id, update.effective_chat.id, "EN")

async def playar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _start_game(update, update.effective_user.id, update.effective_chat.id, "AR")

# ── Daily word ────────────────────────────────────────────────────────────

async def daily(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🟩 English", callback_data="daily_EN"),
        InlineKeyboardButton("🟩 العربية", callback_data="daily_AR"),
    ]])
    await update.message.reply_text(
        "📅 Choose today's daily language / اختر لغة كلمة اليوم:",
        reply_markup=keyboard
    )

async def solo_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    new_state = toggle_solo_mode(user_id)
    if new_state:
        msg = "🔒 Solo mode ON — only you can guess in your games."
    else:
        msg = "🔓 Solo mode OFF — others can contribute to your games."
    await query.answer(msg, show_alert=True)
    await query.edit_message_reply_markup(reply_markup=_play_keyboard(new_state))

async def daily_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    chat_id = query.message.chat_id
    language = query.data.split("_")[1]

    already = get_daily_result(user_id, language)
    if already:
        emoji = "🎉" if already["status"] == "won" else "💀"
        await query.answer(
            f"{emoji} You already played today's daily! Come back tomorrow.",
            show_alert=True
        )
        return

    existing = get_game(user_id, chat_id)
    if existing and existing["status"] == "active":
        await query.answer(
            "العب اللعبة الي بديتها طيب",
            show_alert=True
        )
        return

    word, date = get_or_create_daily_word(language)
    if not word:
        await query.answer("❌ No daily word available!", show_alert=True)
        return

    start_game(user_id, chat_id, language, word=word, is_daily=True)

    await query.answer()
    await query.message.delete()

    lang_label = "English 🇬🇧" if language == "EN" else "Arabic 🇸🇦"
    caption = (
        f"📅 Daily {lang_label} Wordle — {date}\n"
        f"Guess the {len(word)}-letter word.\n"
        f"You have 6 attempts.\n\n"
        f"Just type your guess!"
    )

    theme = get_chat_theme(chat_id)
    grid_path = f"grid_{user_id}_daily.png"
    save_grid([], word_length=len(word), language=language, path=grid_path, theme=theme)
    with open(grid_path, "rb") as photo:
        sent = await context.bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
    os.remove(grid_path)
    _register_grid(chat_id, sent.message_id, user_id)

# ── Hint ──────────────────────────────────────────────────────────────────

async def hint(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    result = use_hint(user_id, chat_id)
    if result is None:
        game = get_game(user_id, chat_id)
        if not game:
            await update.message.reply_text("No active game! Use /playen or /playar")
        else:
            await update.message.reply_text("All letters are already revealed!")
        return
    pos, letter = result
    await update.message.reply_text(
        f"💡 Hint: letter #{pos + 1} is *{letter}*\n"
        f"_(Using a hint won't break your streak, but this win won't count toward it.)_",
        parse_mode="Markdown"
    )

# ── Guess ─────────────────────────────────────────────────────────────────

async def guess_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /guess <word>\nExample: /guess apple")
        return
    await _process_guess(update, context.args[0].strip(),
                         update.effective_user.id, update.effective_chat.id)

async def auto_guess(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    msg = update.message
    text = (msg.text or "").strip()
    if not text:
        return

    # ── Path 1: reply to a known grid → multiplayer for that specific game ──
    # Telegram always delivers replies to bot messages even with privacy mode ON.
    reply = msg.reply_to_message
    if reply is not None and reply.from_user is not None and reply.from_user.is_bot:
        owner_user_id = _grid_messages.get((chat_id, reply.message_id))
        if owner_user_id is not None:
            game = get_game(owner_user_id, chat_id)
            if game and game["status"] == "active":
                if game.get("solo_mode") and user_id != owner_user_id:
                    await update.message.reply_text("🔒 هذي اللعبة سولو، ما تقدر تشارك فيها")
                elif _looks_like_guess(text, game["language"]):
                    await _process_guess(update, text, owner_user_id, chat_id, guesser_id=user_id)
        return  # Always stop after handling a grid reply

    # ── Path 2: plain message — sender's own active game ────────────────────
    game = get_game(user_id, chat_id)
    if game and game["status"] == "active":
        if _looks_like_guess(text, game["language"]):
            await _process_guess(update, text, user_id, chat_id)
        return

    # ── Path 3: plain message, no own game — contribute to any active game ──
    # Solo-mode games are skipped; applies to the first open matching game.
    for owner_id, other_game in get_active_games_in_chat(chat_id):
        if other_game.get("solo_mode"):
            continue
        if _looks_like_guess(text, other_game["language"]):
            await _process_guess(update, text, owner_id, chat_id, guesser_id=user_id)
            return

async def giveup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    game = get_game(user_id, chat_id)
    if not game:
        await update.message.reply_text("No active game to give up on!")
        return
    language = game["language"]
    word = game["word"]
    _unregister_game_grids(user_id, chat_id)
    end_game(user_id, chat_id)
    if chat_id != user_id:
        decrement_daily_usage(user_id, chat_id, language)
    await update.message.reply_text(f"🏳️ You gave up! The word was: {word}")

# ── Stats / Leaderboard ───────────────────────────────────────────────────

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        target = context.args[0].strip()
        display = target.lstrip("@")
        s = get_user_stats_by_username(target)
        if not s:
            await update.message.reply_text(f"No stats found for {display}.")
            return
        header = f"📊 Stats for {display}"
    else:
        s = get_user_stats(update.effective_user.id)
        if not s:
            await update.message.reply_text(
                "You haven't played any games yet! Use /playen or /playar to start."
            )
            return
        header = "📊 Your Stats"

    await update.message.reply_text(
        f"{header}\n\n"
        f"🏅 Wins: {s['wins']}   ❌ Losses: {s['losses']}\n"
        f"📈 Win Rate: {s['win_rate']}%\n"
        f"🔥 Current Streak: {s['streak']}\n"
        f"⭐ Best Streak: {s['best_streak']}\n\n"
        f"🇬🇧 English Wins: {s['wins_en']}\n"
        f"🇸🇦 Arabic Wins: {s['wins_ar']}",
        disable_notification=True,
    )

async def gcstats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    s = get_chat_stats(chat_id)
    if not s:
        await update.message.reply_text("No games have been played in this chat yet!")
        return
    top_name = s['top_username'] or "Unknown"
    await update.message.reply_text(
        f"📊 Group Stats\n\n"
        f"👥 Players: {s['players']}\n"
        f"🏆 Total Wins: {s['total_wins']}\n"
        f"❌ Total Losses: {s['total_losses']}\n"
        f"📈 Group Win Rate: {s['win_rate']}%\n\n"
        f"🥇 Top Player: {top_name} — {s['top_wins']} win{'s' if s['top_wins'] != 1 else ''}",
    )

async def leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    rows = get_leaderboard(chat_id)
    if not rows:
        await update.message.reply_text("No games played in this chat yet!")
        return
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["🏆 Leaderboard — Top 10\n"]
    for rank, (username, wins, streak) in enumerate(rows, start=1):
        prefix = medals.get(rank, f"{rank}.")
        streak_str = f" 🔥{streak}" if streak > 0 else ""
        name = username.lstrip("@") if username else "Unknown"
        lines.append(f"{prefix} {name} — {wins} win{'s' if wins != 1 else ''}{streak_str}")
    await update.message.reply_text("\n".join(lines), disable_notification=True)

# ── Theme ─────────────────────────────────────────────────────────────────

async def theme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    current = get_chat_theme(chat_id)
    buttons = [
        InlineKeyboardButton(
            f"{'✅ ' if t == current else ''}{t.capitalize()}",
            callback_data=f"theme_{t}"
        )
        for t in THEME_NAMES
    ]
    keyboard = InlineKeyboardMarkup([buttons[0:2], buttons[2:4], buttons[4:]])
    await update.message.reply_text(
        f"🎨 Choose your grid color theme (current: *{current}*):",
        reply_markup=keyboard,
        parse_mode="Markdown"
    )

async def theme_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    chat_id = query.message.chat_id
    theme = query.data.split("_", 1)[1]
    if theme not in THEME_NAMES:
        await query.answer("Unknown theme.", show_alert=True)
        return
    set_chat_theme(chat_id, theme)
    await query.answer(f"Theme set to {theme}!")
    buttons = [
        InlineKeyboardButton(
            f"{'✅ ' if t == theme else ''}{t.capitalize()}",
            callback_data=f"theme_{t}"
        )
        for t in THEME_NAMES
    ]
    keyboard = InlineKeyboardMarkup([buttons[0:2], buttons[2:4], buttons[4:]])
    await query.edit_message_text(
        f"🎨 Choose your grid color theme (current: *{theme}*):",
        reply_markup=keyboard,
        parse_mode="Markdown"
    )

# ── Reminders ─────────────────────────────────────────────────────────────

async def reminderon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not context.args:
        await update.message.reply_text("Usage: /reminderon HH:MM  (e.g. /reminderon 09:00)")
        return
    time_str = context.args[0].strip()
    if not re.fullmatch(r"\d{2}:\d{2}", time_str):
        await update.message.reply_text("❌ Invalid time format. Use HH:MM (e.g. 09:00)")
        return
    hour, minute = int(time_str[:2]), int(time_str[3:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        await update.message.reply_text("❌ Invalid time value.")
        return

    upsert_reminder(chat_id, time_str)
    _schedule_reminder(context.application, chat_id, hour, minute)
    await update.message.reply_text(f"🔔 Daily reminder set for {time_str} UTC!")

async def reminderoff(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    delete_reminder(chat_id)
    _remove_reminder_job(context.application, chat_id)
    await update.message.reply_text("🔕 Daily reminder removed.")

def _reminder_job_name(chat_id: int) -> str:
    return f"reminder_{chat_id}"

def _schedule_reminder(app, chat_id: int, hour: int, minute: int):
    _remove_reminder_job(app, chat_id)
    app.job_queue.run_daily(
        _send_reminder,
        time=datetime.time(hour=hour, minute=minute, tzinfo=datetime.timezone.utc),
        chat_id=chat_id,
        name=_reminder_job_name(chat_id),
    )

def _remove_reminder_job(app, chat_id: int):
    name = _reminder_job_name(chat_id)
    for job in app.job_queue.get_jobs_by_name(name):
        job.schedule_removal()

async def _send_reminder(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.chat_id
    await context.bot.send_message(
        chat_id=chat_id,
        text="📅 Don't forget to play today's daily Wordle!\nUse /daily to start."
    )

async def post_init(app):
    for chat_id, time_str in get_all_reminders():
        try:
            hour, minute = int(time_str[:2]), int(time_str[3:])
            _schedule_reminder(app, chat_id, hour, minute)
        except Exception:
            pass

# ── Owner ─────────────────────────────────────────────────────────────────

def _pending_keyboard(rows: list) -> InlineKeyboardMarkup:
    buttons = []
    for word_id, word, language in rows:
        flag = "🇬🇧" if language == "EN" else "🇸🇦"
        buttons.append([
            InlineKeyboardButton(f"{flag} {word}", callback_data="noop"),
            InlineKeyboardButton("✅", callback_data=f"wapprove_{word_id}"),
            InlineKeyboardButton("❌", callback_data=f"wdeny_{word_id}"),
        ])
    return InlineKeyboardMarkup(buttons)

async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_pending_suggested_words()
    if not rows:
        await update.message.reply_text("✅ No pending word suggestions.")
        return
    en = [(i, w, l) for i, w, l in rows if l == "EN"]
    ar = [(i, w, l) for i, w, l in rows if l == "AR"]
    lines = [f"📝 *Pending suggestions* — {len(rows)} total\n"]
    if en:
        lines.append(f"🇬🇧 English: {len(en)}")
    if ar:
        lines.append(f"🇸🇦 Arabic: {len(ar)}")
    lines.append("\n_Showing first 20. ✅ approve → migrates to wordlist | ❌ deny → discards_")
    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=_pending_keyboard(rows[:20]),
    )

async def word_review_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data

    if data == "noop":
        await query.answer()
        return

    action, word_id_str = data.split("_", 1)
    word_id = int(word_id_str)

    if action == "wapprove":
        result = approve_suggested_word(word_id)
        if result:
            word, lang = result
            flag = "🇬🇧" if lang == "EN" else "🇸🇦"
            await query.answer(f"✅ {flag} '{word}' approved and added to wordlist!")
        else:
            await query.answer("Already processed.", show_alert=True)
    elif action == "wdeny":
        deny_suggested_word(word_id)
        await query.answer("❌ Word denied.")

    # Refresh the keyboard: remove the row that was just acted on
    current_rows = get_pending_suggested_words()
    if not current_rows:
        await query.edit_message_text("✅ All suggestions have been reviewed.")
        return
    en = [(i, w, l) for i, w, l in current_rows if l == "EN"]
    ar = [(i, w, l) for i, w, l in current_rows if l == "AR"]
    lines = [f"📝 *Pending suggestions* — {len(current_rows)} total\n"]
    if en:
        lines.append(f"🇬🇧 English: {len(en)}")
    if ar:
        lines.append(f"🇸🇦 Arabic: {len(ar)}")
    lines.append("\n_Showing first 20. ✅ approve → migrates to wordlist | ❌ deny → discards_")
    await query.edit_message_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=_pending_keyboard(current_rows[:20]),
    )

async def limit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat_id = update.effective_chat.id

    if not _is_admin(user):
        await update.message.reply_text(" بس جو يقدر /limit.")
        return

    args = context.args or []

    def _fmt(v):
        return f"{v} games/day" if v is not None else "no limit"

    if not args:
        pl = get_chat_limit(chat_id, "player_daily")
        en = get_chat_limit(chat_id, "en_daily")
        ar = get_chat_limit(chat_id, "ar_daily")
        ch = get_chat_limit(chat_id, "chat_daily")
        await update.message.reply_text(
            "🎮 Daily Limits — this chat\n\n"
            f"Per-player total:  {_fmt(pl)}\n"
            f"Per-player EN:     {_fmt(en)}\n"
            f"Per-player AR:     {_fmt(ar)}\n"
            f"Chat total:        {_fmt(ch)}\n\n"
            "Admin only — commands:\n"
            "/limit <N>            per-player total\n"
            "/limit EN <N>         per-player English\n"
            "/limit AR <N>         per-player Arabic\n"
            "/limit chat <N>       chat daily total\n"
            "/limit @user <N>      override for one player\n"
            "/limit EN @user <N>   EN override for one player\n"
            "/limit AR @user <N>   AR override for one player"
        )
        return

    try:
        # /limit 5
        if len(args) == 1:
            n = int(args[0])
            set_chat_limit(chat_id, "player_daily", n)
            await update.message.reply_text(f"✅ Per-player daily limit set to {n} games.")

        elif len(args) == 2:
            first = args[0].upper()

            # /limit EN 3 | /limit AR 3 | /limit chat 10
            if first in ("EN", "AR", "CHAT"):
                key_map = {"EN": "en_daily", "AR": "ar_daily", "CHAT": "chat_daily"}
                label_map = {"EN": "English", "AR": "Arabic", "CHAT": "chat total"}
                n = int(args[1])
                set_chat_limit(chat_id, key_map[first], n)
                await update.message.reply_text(f"✅ {label_map[first]} daily limit set to {n} games.")

            # /limit @username 5
            elif args[0].startswith("@"):
                n = int(args[1])
                uid = find_user_id_by_name(args[0], chat_id)
                if not uid:
                    await update.message.reply_text(
                        f"❌ Player '{args[0]}' not found.\n"
                        "They must have completed at least one game in this chat."
                    )
                    return
                set_user_limit(uid, chat_id, "ALL", n)
                await update.message.reply_text(f"✅ {args[0]}'s daily total limit set to {n} games.")

            else:
                raise ValueError

        elif len(args) == 3:
            lang = args[0].upper()
            # /limit AR @username 5 | /limit EN @username 5
            if lang in ("EN", "AR") and args[1].startswith("@"):
                n = int(args[2])
                uid = find_user_id_by_name(args[1], chat_id)
                if not uid:
                    await update.message.reply_text(
                        f" Player '{args[1]}' not found.\n"
                        "They must have completed at least one game in this chat."
                    )
                    return
                set_user_limit(uid, chat_id, lang, n)
                lang_label = "English" if lang == "EN" else "Arabic"
                await update.message.reply_text(
                    f"✅ {args[1]}'s daily {lang_label} limit set to {n} games."
                )
            else:
                raise ValueError

        else:
            raise ValueError

    except ValueError:
        await update.message.reply_text(
            " Invalid format. Examples:\n"
            "/limit 5\n"
            "/limit EN 3\n"
            "/limit AR @username 3\n"
            "/limit chat 20"
        )

async def owner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "للاتصال على مدير كليم البترول اتصل على\n@bilalbunk"
    )

# ── Main ──────────────────────────────────────────────────────────────────

def main():
    init_db()
    app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("play", play))
    app.add_handler(CallbackQueryHandler(play_callback, pattern="^play_"))
    app.add_handler(CallbackQueryHandler(solo_callback, pattern="^solo_toggle$"))
    app.add_handler(CommandHandler("playen", playen))
    app.add_handler(CommandHandler("playar", playar))
    app.add_handler(CommandHandler("daily", daily))
    app.add_handler(CallbackQueryHandler(daily_callback, pattern="^daily_"))
    app.add_handler(CommandHandler("hint", hint))
    app.add_handler(CommandHandler("guess", guess_command))
    app.add_handler(CommandHandler("giveup", giveup))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("limit", limit_command))
    app.add_handler(CommandHandler("owner", owner))
    app.add_handler(CommandHandler("pending", pending))
    app.add_handler(CallbackQueryHandler(word_review_callback, pattern="^(wapprove|wdeny|noop)"))
    app.add_handler(CommandHandler("gcstats", gcstats))
    app.add_handler(CommandHandler("leaderboard", leaderboard))
    app.add_handler(CommandHandler("theme", theme_command))
    app.add_handler(CallbackQueryHandler(theme_callback, pattern="^theme_"))
    app.add_handler(CommandHandler("reminderon", reminderon))
    app.add_handler(CommandHandler("reminderoff", reminderoff))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, auto_guess))

    print("✅ Bot is running...")
    # allowed_updates=Update.ALL_TYPES is required so Telegram delivers plain-text
    # group messages to the bot (needed for auto-guess in GCs).
    # You must also disable privacy mode in BotFather:
    #   /setprivacy → @<botname> → Disable
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
