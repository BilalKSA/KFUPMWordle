import re
import sqlite3
import datetime
from arabic import normalize

def init_db():
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()

    # Words table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            word TEXT NOT NULL,
            language TEXT NOT NULL,  -- 'EN' or 'AR'
            used INTEGER DEFAULT 0
        )
    """)

    # Game sessions table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            word TEXT NOT NULL,
            language TEXT NOT NULL,
            attempts INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',  -- 'active', 'won', 'lost'
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Stats table (global per user)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS stats (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0,
            wins_en INTEGER DEFAULT 0,
            wins_ar INTEGER DEFAULT 0,
            streak INTEGER DEFAULT 0,
            best_streak INTEGER DEFAULT 0
        )
    """)
    # Migrate existing stats table if wins_en/wins_ar columns are missing
    for col in ("wins_en", "wins_ar"):
        try:
            cursor.execute(f"ALTER TABLE stats ADD COLUMN {col} INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass

    # Per-chat leaderboard table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_members (
            user_id INTEGER,
            chat_id INTEGER,
            username TEXT,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, chat_id)
        )
    """)
    # Migrate existing chat_members table if columns are missing
    for col_def in (
        "losses INTEGER DEFAULT 0",
        "tg_username TEXT",
    ):
        try:
            cursor.execute(f"ALTER TABLE chat_members ADD COLUMN {col_def}")
        except sqlite3.OperationalError:
            pass

    # Daily word table — one word per language per day, shared by all players
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_words (
            date TEXT,
            language TEXT,
            word TEXT,
            PRIMARY KEY (date, language)
        )
    """)

    # Tracks whether a user already played a given daily word
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_plays (
            user_id INTEGER,
            date TEXT,
            language TEXT,
            status TEXT,
            attempts INTEGER,
            PRIMARY KEY (user_id, date, language)
        )
    """)

    # Per-chat daily reminders
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            chat_id INTEGER PRIMARY KEY,
            time_str TEXT NOT NULL
        )
    """)

    # Per-chat settings (theme, etc.)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_settings (
            chat_id INTEGER PRIMARY KEY,
            theme TEXT DEFAULT 'default'
        )
    """)

    # Per-user preferences
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_prefs (
            user_id INTEGER PRIMARY KEY,
            solo_mode INTEGER DEFAULT 0
        )
    """)

    # Suggested words — guesses rejected as not_in_wordlist, awaiting admin review.
    # approved: NULL = pending, 1 = approved (migrated), 0 = denied.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS suggested_words (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            word     TEXT    NOT NULL,
            language TEXT    NOT NULL,
            approved INTEGER DEFAULT NULL,
            UNIQUE(word, language)
        )
    """)

    # Per-user per-chat daily game usage (EN and AR counts tracked separately)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_usage (
            user_id  INTEGER,
            chat_id  INTEGER,
            date     TEXT,
            en_games INTEGER DEFAULT 0,
            ar_games INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, chat_id, date)
        )
    """)

    # Admin-configurable limits per chat
    # keys: player_daily, en_daily, ar_daily, chat_daily
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_limits (
            chat_id INTEGER,
            key     TEXT,
            value   INTEGER,
            PRIMARY KEY (chat_id, key)
        )
    """)

    # Per-user limit overrides (language: 'EN', 'AR', or 'ALL')
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_limits (
            user_id     INTEGER,
            chat_id     INTEGER,
            language    TEXT,
            daily_limit INTEGER,
            PRIMARY KEY (user_id, chat_id, language)
        )
    """)

    conn.commit()
    conn.close()
    print("Database ready.")

def add_word(word, language):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    lang = language.upper()
    stored = normalize(word.strip()) if lang == "AR" else word.upper().strip()
    cursor.execute("INSERT INTO words (word, language) VALUES (?, ?)", (stored, lang))
    conn.commit()
    conn.close()

def word_exists(word, language):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    lang = language.upper()
    stored = normalize(word.strip()) if lang == "AR" else word.upper().strip()
    cursor.execute("SELECT 1 FROM words WHERE word = ? AND language = ?", (stored, lang))
    exists = cursor.fetchone() is not None
    conn.close()
    return exists

def _insert_word(cursor, stored, lang, added, skipped):
    cursor.execute("SELECT 1 FROM words WHERE word = ? AND language = ?", (stored, lang))
    if cursor.fetchone():
        return added, skipped + 1
    cursor.execute("INSERT INTO words (word, language) VALUES (?, ?)", (stored, lang))
    return added + 1, skipped

def load_words_from_file(filepath, language):
    """Load words from a plain text file (one per line). Returns (added, skipped)."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    lang = language.upper()
    added = skipped = 0
    with open(filepath, encoding="utf-8") as f:
        for line in f:
            word = line.strip()
            if not word or word.startswith("#"):
                continue
            stored = normalize(word) if lang == "AR" else word.upper()
            if len(stored) != 5:
                skipped += 1
                continue
            added, skipped = _insert_word(cursor, stored, lang, added, skipped)
    conn.commit()
    conn.close()
    return added, skipped

def load_arabic_from_js(filepath):
    """Load Arabic words from a JS/TS file — handles both single and double quoted strings."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    added = skipped = 0
    with open(filepath, encoding="utf-8") as f:
        content = f.read()
    # Match Arabic sequences inside single OR double quotes
    for raw in re.findall(r"['\"]([؀-ۿ]+)['\"]", content):
        stored = normalize(raw)
        if len(stored) != 5:
            skipped += 1
            continue
        added, skipped = _insert_word(cursor, stored, "AR", added, skipped)
    conn.commit()
    conn.close()
    return added, skipped

def save_game_result(user_id, username, chat_id, won, attempts, language, hints_used=0, tg_username=None):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    lang = language.upper()

    # Ensure user row exists in global stats
    cursor.execute("""
        INSERT INTO stats (user_id, username) VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET username = excluded.username
    """, (user_id, username))

    if won:
        lang_col = "wins_en" if lang == "EN" else "wins_ar"
        if hints_used > 0:
            # Hint used: win counts but streak is not incremented
            cursor.execute(f"""
                UPDATE stats SET wins = wins + 1, {lang_col} = {lang_col} + 1
                WHERE user_id = ?
            """, (user_id,))
        else:
            cursor.execute(f"""
                UPDATE stats SET
                    wins = wins + 1,
                    {lang_col} = {lang_col} + 1,
                    streak = streak + 1,
                    best_streak = CASE WHEN streak + 1 > best_streak THEN streak + 1 ELSE best_streak END
                WHERE user_id = ?
            """, (user_id,))
    else:
        cursor.execute("""
            UPDATE stats SET losses = losses + 1, streak = 0
            WHERE user_id = ?
        """, (user_id,))

    # Ensure user row exists in per-chat leaderboard
    cursor.execute("""
        INSERT INTO chat_members (user_id, chat_id, username, tg_username, wins, losses) VALUES (?, ?, ?, ?, 0, 0)
        ON CONFLICT(user_id, chat_id) DO UPDATE SET
            username = excluded.username,
            tg_username = COALESCE(excluded.tg_username, tg_username)
    """, (user_id, chat_id, username, tg_username))

    if won:
        cursor.execute("""
            UPDATE chat_members SET wins = wins + 1
            WHERE user_id = ? AND chat_id = ?
        """, (user_id, chat_id))
    else:
        cursor.execute("""
            UPDATE chat_members SET losses = losses + 1
            WHERE user_id = ? AND chat_id = ?
        """, (user_id, chat_id))

    conn.commit()
    conn.close()

def _row_to_stats(row):
    wins, losses, wins_en, wins_ar, streak, best_streak = row
    total = wins + losses
    return {
        "wins": wins, "losses": losses,
        "wins_en": wins_en, "wins_ar": wins_ar,
        "streak": streak, "best_streak": best_streak,
        "win_rate": round(wins / total * 100, 1) if total > 0 else 0.0,
    }

def get_user_stats(user_id):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT wins, losses, wins_en, wins_ar, streak, best_streak
        FROM stats WHERE user_id = ?
    """, (user_id,))
    row = cursor.fetchone()
    conn.close()
    return _row_to_stats(row) if row else None

def get_user_stats_by_username(username):
    """Look up stats by display name (partial, case-insensitive match against stored full_name)."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    bare = username.lstrip("@")
    cursor.execute("""
        SELECT wins, losses, wins_en, wins_ar, streak, best_streak
        FROM stats WHERE LOWER(username) LIKE LOWER(?)
        ORDER BY wins DESC LIMIT 1
    """, (f"%{bare}%",))
    row = cursor.fetchone()
    conn.close()
    return _row_to_stats(row) if row else None

def get_leaderboard(chat_id, limit=10):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT cm.username, cm.wins, COALESCE(s.streak, 0)
        FROM chat_members cm
        LEFT JOIN stats s ON cm.user_id = s.user_id
        WHERE cm.chat_id = ?
        ORDER BY cm.wins DESC LIMIT ?
    """, (chat_id, limit))
    rows = cursor.fetchall()
    conn.close()
    return rows

def get_chat_stats(chat_id):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT
            COUNT(DISTINCT user_id)      AS players,
            COALESCE(SUM(wins), 0)       AS total_wins,
            COALESCE(SUM(losses), 0)     AS total_losses,
            username, MAX(wins)          AS top_wins
        FROM chat_members
        WHERE chat_id = ?
    """, (chat_id,))
    row = cursor.fetchone()
    conn.close()
    if not row or row[0] == 0:
        return None
    players, total_wins, total_losses, top_username, top_wins = row
    total = total_wins + total_losses
    win_rate = round(total_wins / total * 100, 1) if total > 0 else 0.0
    return {
        "players": players,
        "total_wins": total_wins,
        "total_losses": total_losses,
        "win_rate": win_rate,
        "top_username": top_username,
        "top_wins": top_wins,
    }

def get_or_create_daily_word(language):
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT word FROM daily_words WHERE date = ? AND language = ?",
                   (today, language.upper()))
    row = cursor.fetchone()
    if row:
        conn.close()
        return row[0], today
    cursor.execute("SELECT word FROM words WHERE language = ? ORDER BY RANDOM() LIMIT 1",
                   (language.upper(),))
    word_row = cursor.fetchone()
    if not word_row:
        conn.close()
        return None, today
    word = word_row[0]
    cursor.execute("INSERT INTO daily_words (date, language, word) VALUES (?, ?, ?)",
                   (today, language.upper(), word))
    conn.commit()
    conn.close()
    return word, today

def get_daily_result(user_id, language):
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT status, attempts FROM daily_plays
        WHERE user_id = ? AND date = ? AND language = ?
    """, (user_id, today, language.upper()))
    row = cursor.fetchone()
    conn.close()
    return {"status": row[0], "attempts": row[1], "date": today} if row else None

def save_daily_result(user_id, date, language, status, attempts):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT OR REPLACE INTO daily_plays (user_id, date, language, status, attempts)
        VALUES (?, ?, ?, ?, ?)
    """, (user_id, date, language.upper(), status, attempts))
    conn.commit()
    conn.close()

def get_chat_theme(chat_id):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT theme FROM chat_settings WHERE chat_id = ?", (chat_id,))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else "default"

def set_chat_theme(chat_id, theme):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO chat_settings (chat_id, theme) VALUES (?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET theme = excluded.theme
    """, (chat_id, theme))
    conn.commit()
    conn.close()

def get_all_reminders():
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT chat_id, time_str FROM reminders")
    rows = cursor.fetchall()
    conn.close()
    return rows

def upsert_reminder(chat_id, time_str):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO reminders (chat_id, time_str) VALUES (?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET time_str = excluded.time_str
    """, (chat_id, time_str))
    conn.commit()
    conn.close()

def delete_reminder(chat_id):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("DELETE FROM reminders WHERE chat_id = ?", (chat_id,))
    conn.commit()
    conn.close()

def get_random_word(language):
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT word FROM words 
        WHERE language = ? AND used = 0 
        ORDER BY RANDOM() LIMIT 1
    """, (language.upper(),))
    row = cursor.fetchone()
    if row:
        cursor.execute("UPDATE words SET used = 1 WHERE word = ? AND language = ?",
                       (row[0], language.upper()))
        conn.commit()
    conn.close()
    return row[0] if row else None

def save_suggested_word(word: str, language: str) -> None:
    """Record a rejected guess for admin review. Silently ignores duplicates."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR IGNORE INTO suggested_words (word, language) VALUES (?, ?)",
        (word, language.upper()),
    )
    conn.commit()
    conn.close()

def get_pending_suggested_words(language: str | None = None) -> list:
    """Return [(id, word, language)] for all pending (unapproved) suggestions."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    if language:
        cursor.execute(
            "SELECT id, word, language FROM suggested_words WHERE approved IS NULL AND language = ? ORDER BY id",
            (language.upper(),),
        )
    else:
        cursor.execute(
            "SELECT id, word, language FROM suggested_words WHERE approved IS NULL ORDER BY language, id"
        )
    rows = cursor.fetchall()
    conn.close()
    return rows

def approve_suggested_word(word_id: int) -> tuple | None:
    """Approve a suggestion: migrate it to the words table and mark approved.
    Returns (word, language) on success, None if not found."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT word, language FROM suggested_words WHERE id = ?", (word_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return None
    word, language = row
    # Migrate to main wordlist (ignore if already there)
    cursor.execute(
        "INSERT OR IGNORE INTO words (word, language) VALUES (?, ?)",
        (word, language),
    )
    cursor.execute(
        "UPDATE suggested_words SET approved = 1 WHERE id = ?",
        (word_id,),
    )
    conn.commit()
    conn.close()
    return word, language

def deny_suggested_word(word_id: int) -> None:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("UPDATE suggested_words SET approved = 0 WHERE id = ?", (word_id,))
    conn.commit()
    conn.close()

def get_chat_limit(chat_id: int, key: str) -> int | None:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM chat_limits WHERE chat_id = ? AND key = ?", (chat_id, key))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None

def set_chat_limit(chat_id: int, key: str, value: int) -> None:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO chat_limits (chat_id, key, value) VALUES (?, ?, ?)
        ON CONFLICT(chat_id, key) DO UPDATE SET value = excluded.value
    """, (chat_id, key, value))
    conn.commit()
    conn.close()

def get_user_limit(user_id: int, chat_id: int, language: str) -> int | None:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT daily_limit FROM user_limits
        WHERE user_id = ? AND chat_id = ? AND language = ?
    """, (user_id, chat_id, language))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None

def set_user_limit(user_id: int, chat_id: int, language: str, value: int) -> None:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO user_limits (user_id, chat_id, language, daily_limit) VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, chat_id, language) DO UPDATE SET daily_limit = excluded.daily_limit
    """, (user_id, chat_id, language, value))
    conn.commit()
    conn.close()

def get_daily_usage(user_id: int, chat_id: int) -> dict:
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT en_games, ar_games FROM daily_usage
        WHERE user_id = ? AND chat_id = ? AND date = ?
    """, (user_id, chat_id, today))
    row = cursor.fetchone()
    conn.close()
    en, ar = (row[0], row[1]) if row else (0, 0)
    return {"en_games": en, "ar_games": ar, "total": en + ar}

def get_chat_daily_total(chat_id: int) -> int:
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        SELECT COALESCE(SUM(en_games + ar_games), 0) FROM daily_usage
        WHERE chat_id = ? AND date = ?
    """, (chat_id, today))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0

def increment_daily_usage(user_id: int, chat_id: int, language: str) -> None:
    today = datetime.date.today().isoformat()
    col = "en_games" if language.upper() == "EN" else "ar_games"
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO daily_usage (user_id, chat_id, date, en_games, ar_games) VALUES (?, ?, ?, 0, 0)
        ON CONFLICT(user_id, chat_id, date) DO NOTHING
    """, (user_id, chat_id, today))
    cursor.execute(f"""
        UPDATE daily_usage SET {col} = {col} + 1
        WHERE user_id = ? AND chat_id = ? AND date = ?
    """, (user_id, chat_id, today))
    conn.commit()
    conn.close()

def decrement_daily_usage(user_id: int, chat_id: int, language: str) -> None:
    today = datetime.date.today().isoformat()
    col = "en_games" if language.upper() == "EN" else "ar_games"
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute(f"""
        UPDATE daily_usage SET {col} = MAX({col} - 1, 0)
        WHERE user_id = ? AND chat_id = ? AND date = ?
    """, (user_id, chat_id, today))
    conn.commit()
    conn.close()

def find_user_id_by_name(name_query: str, chat_id: int) -> int | None:
    """Find a user_id in a chat by Telegram handle (tg_username) or partial full_name."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    bare = name_query.lstrip("@")
    cursor.execute("""
        SELECT user_id FROM chat_members
        WHERE chat_id = ? AND (
            LOWER(tg_username) = LOWER(?)
            OR LOWER(username) LIKE LOWER(?)
        )
        LIMIT 1
    """, (chat_id, bare, f"%{bare}%"))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None

def get_solo_mode(user_id) -> bool:
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("SELECT solo_mode FROM user_prefs WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return bool(row[0]) if row else False

def toggle_solo_mode(user_id) -> bool:
    """Flip the user's solo_mode preference and return the new value."""
    conn = sqlite3.connect("wordle.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO user_prefs (user_id, solo_mode) VALUES (?, 1)
        ON CONFLICT(user_id) DO UPDATE SET solo_mode = 1 - solo_mode
    """, (user_id,))
    conn.commit()
    cursor.execute("SELECT solo_mode FROM user_prefs WHERE user_id = ?", (user_id,))
    new_val = bool(cursor.fetchone()[0])
    conn.close()
    return new_val

if __name__ == "__main__":
    init_db()

    # Add some test words
    test_words_en = ["APPLE", "BRAIN", "CLOUD", "DRINK", "EAGLE"]
    test_words_ar = ["رسالة", "جريدة", "مدرسة", "شجرات", "بلادي"]

    for w in test_words_en:
        add_word(w, "EN")
    for w in test_words_ar:
        add_word(w, "AR")

    print("Test words added!")