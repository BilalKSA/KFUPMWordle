import os
from database import init_db, load_words_from_file, load_arabic_from_js

BASE = os.path.dirname(__file__)

init_db()

en_added, en_skipped = load_words_from_file(os.path.join(BASE, "words", "valid-wordle-words.txt"), "EN")
print(f"English: {en_added} added, {en_skipped} skipped")

ar_added, ar_skipped = load_arabic_from_js(os.path.join(BASE, "words", "Dictionary.js"))
print(f"Arabic (Dictionary.js): {ar_added} added, {ar_skipped} skipped")

# words.ts uses the same single-quote format — the JS loader handles it fine
ts_added, ts_skipped = load_arabic_from_js(os.path.join(BASE, "words", "words.ts"))
print(f"Arabic (words.ts):      {ts_added} added, {ts_skipped} skipped")
