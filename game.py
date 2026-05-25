import random
from database import get_random_word, init_db, word_exists
from arabic import normalize, is_valid_arabic

# Stores active games in memory: {(user_id, chat_id): game_state}
active_games = {}

def start_game(user_id, chat_id, language, word=None, is_daily=False, solo_mode=False):
    if word is None:
        word = get_random_word(language)
    if not word:
        return None

    active_games[(user_id, chat_id)] = {
        "word": word,
        "language": language,
        "attempts": [],
        "max_tries": 6,
        "status": "active",
        "hints_used": 0,
        "is_daily": is_daily,
        "solo_mode": solo_mode,
    }
    return word

def use_hint(user_id, chat_id):
    game = active_games.get((user_id, chat_id))
    if not game or game["status"] != "active":
        return None

    word = game["word"]
    revealed = {
        i for attempt in game["attempts"]
        for i, r in enumerate(attempt["result"]) if r == "G"
    }
    unrevealed = [i for i in range(len(word)) if i not in revealed]
    if not unrevealed:
        return None

    pos = random.choice(unrevealed)
    game["hints_used"] += 1
    return pos, word[pos]

def check_guess(user_id, chat_id, guess):
    game = active_games.get((user_id, chat_id))

    if not game:
        return {"error": "no_game"}
    if game["status"] != "active":
        return {"error": "game_over"}

    word = game["word"]
    if game["language"] == "AR":
        guess = normalize(guess.strip())
    else:
        guess = guess.upper().strip()

    if len(guess) != len(word):
        return {"error": "wrong_length", "expected": len(word)}

    if any(a["guess"] == guess for a in game["attempts"]):
        return {"error": "already_guessed", "word": guess}

    if not word_exists(guess, game["language"]):
        return {"error": "not_in_wordlist", "word": guess}

    # Score each letter: G = green, Y = yellow, X = gray
    result = ["X"] * len(word)
    word_letters = list(word)
    guess_letters = list(guess)

    # First pass: find greens
    for i in range(len(word)):
        if guess_letters[i] == word_letters[i]:
            result[i] = "G"
            word_letters[i] = None
            guess_letters[i] = None

    # Second pass: find yellows
    for i in range(len(word)):
        if guess_letters[i] is None:
            continue
        if guess_letters[i] in word_letters:
            result[i] = "Y"
            word_letters[word_letters.index(guess_letters[i])] = None

    game["attempts"].append({"guess": guess, "result": result})

    if all(r == "G" for r in result):
        game["status"] = "won"
        return {"status": "won", "guess": guess, "result": result,
                "attempts": len(game["attempts"]), "word": word}

    if len(game["attempts"]) >= game["max_tries"]:
        game["status"] = "lost"
        return {"status": "lost", "guess": guess, "result": result,
                "attempts": len(game["attempts"]), "word": word}

    return {"status": "active", "guess": guess, "result": result,
            "attempts": len(game["attempts"]),
            "tries_left": game["max_tries"] - len(game["attempts"])}

def get_game(user_id, chat_id):
    return active_games.get((user_id, chat_id))

def get_active_games_in_chat(chat_id):
    """Return [(owner_user_id, game_state)] for every active game in this chat."""
    return [
        (uid, g) for (uid, cid), g in active_games.items()
        if cid == chat_id and g["status"] == "active"
    ]

def end_game(user_id, chat_id):
    active_games.pop((user_id, chat_id), None)

if __name__ == "__main__":
    init_db()
    word = start_game(1, 1, "EN")
    print(f"Word: {word}")
    print(check_guess(1, 1, "BRAIN"))
    print(check_guess(1, 1, word))
