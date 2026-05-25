import re

# Diacritics and special characters to strip
DIACRITICS = re.compile(r'[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06DC\u06DF-\u06E4\u06E7\u06E8\u06EA-\u06ED]')

# Normalize common letter variations
REPLACEMENTS = [
    # Alef variations → plain alef
    (re.compile(r'[أإآٱ]'), 'ا'),
    # Dotless yeh / alef maqsura → yeh
    (re.compile(r'[ىئ]'), 'ي'),
    # Waw with hamza → plain waw
    (re.compile(r'ؤ'), 'و'),
]

def normalize(word: str) -> str:
    """Normalize Arabic word for fair comparison."""
    # Strip diacritics
    word = DIACRITICS.sub('', word)
    # Apply letter replacements
    for pattern, replacement in REPLACEMENTS:
        word = pattern.sub(replacement, word)
    # Strip whitespace
    word = word.strip()
    return word

def is_valid_arabic(word: str) -> bool:
    """Check that word contains only Arabic letters."""
    normalized = normalize(word)
    return bool(re.match(r'^[\u0600-\u06FF]+$', normalized))

def arabic_word_length(word: str) -> int:
    """Get true letter count after normalization."""
    return len(normalize(word))