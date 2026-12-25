"""Deterministic transcript cleanup and formatting for ANA dictation.

Supports 'exact' and 'clean' modes without requiring Ollama or any cloud API.
Never invents content or alters intended meaning.
"""

import re

SPOKEN_PUNCTUATION = [
    (r"\bnew paragraph\b", "\n\n"),
    (r"\bnew line\b", "\n"),
    (r"\bquestion mark\b", "?"),
    (r"\bexclamation mark\b", "!"),
    (r"\bexclamation point\b", "!"),
    (r"\bfull stop\b", "."),
    (r"\bperiod\b", "."),
    (r"\bcomma\b", ","),
    (r"\bsemicolon\b", ";"),
    (r"\bcolon\b", ":"),
]

FILLER_PATTERN = re.compile(r"(?<!\w)(?:um+|uh+|er+|ah+)(?!\w)[,\s]*", re.IGNORECASE)
REPEATED_WORD_PATTERN = re.compile(r"\b([a-zA-Z]+)\s+\1\b", re.IGNORECASE)
QUESTION_STARTERS = ("who", "what", "when", "where", "why", "how", "is", "are", "can", "could", "would", "will", "do", "does", "did")


def process_transcript(
    raw_text: str,
    mode: str = "clean",
    spoken_punctuation: bool = True,
    remove_fillers: bool = False,
    vocabulary=None,
) -> str:
    """Format raw STT output according to 'exact' or 'clean' mode."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    if spoken_punctuation:
        for pat, replacement in SPOKEN_PUNCTUATION:
            text = re.sub(pat, replacement, text, flags=re.IGNORECASE)

    if vocabulary is not None:
        text = vocabulary.apply_post_processing(text)

    if (mode or "clean").strip().lower() == "exact":
        return _clean_punctuation_spacing(text)

    if remove_fillers:
        text = FILLER_PATTERN.sub(" ", text)

    # Conservative repeated-word dedup (e.g. "the the" -> "the")
    text = REPEATED_WORD_PATTERN.sub(r"\1", text)
    text = _clean_punctuation_spacing(text)
    text = _capitalize_sentences(text)

    # Add conservative terminal punctuation if missing
    if text and text[-1] not in ".!?\n":
        first_word = re.split(r"\s+", text, maxsplit=1)[0].lower()
        text += "?" if first_word in QUESTION_STARTERS else "."

    return text


def _clean_punctuation_spacing(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    text = re.sub(r"([.,!?;:])([^\s\n.,!?;:])", r"\1 \2", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _capitalize_sentences(text: str) -> str:
    # Capitalize standalone "i"
    text = re.sub(r"\bi\b", "I", text)
    # Capitalize first character and character after . ! ? or newline
    chars = list(text)
    cap_next = True
    for idx, ch in enumerate(chars):
        if cap_next and ch.isalpha():
            chars[idx] = ch.upper()
            cap_next = False
        elif ch in ".!?\n":
            cap_next = True
        elif not ch.isspace():
            cap_next = False
    return "".join(chars)
