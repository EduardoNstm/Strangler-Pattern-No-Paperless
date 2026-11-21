"""Shared normalization of the public projection and literal inputs."""

import re
import unicodedata


def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def simple_chunks(value: str) -> list[str]:
    # The reference's remove_long(129) measures UTF-8 bytes before lowercase/folding.
    return [token for token in nfc(value).split() if len(token.encode("utf-8")) < 129]


def public_words_text(value: str) -> str:
    # Replace oversized words with an oversized ASCII token that the index/query
    # length filter drops. Keeping a token here preserves phrase position gaps.
    # This also prevents a previously valid lexical PUT failing on an immense
    # token introduced by the public companion's pattern tokenizer.
    return re.sub(
        r"[^\W_]+",
        lambda match: "x" * 129 if len(match[0].encode("utf-8")) >= 129 else match[0],
        nfc(value),
    )


def contains_cjk(value: str) -> bool:
    # Advanced CJK widening needs its own verified compiler. Reject instead of silently
    # substituting token equality for the reference's field-sensitive substring matching.
    return any(
        c in "ーｰ〆ﾞﾟ"
        or any(
            script in unicodedata.name(c, "")
            for script in (
                "CJK",
                "IDEOGRAPH",
                "HIRAGANA",
                "KATAKANA",
                "HANGUL",
            )
        )
        for c in value
    )


def cjk_runs(value: str) -> list[str]:
    runs: list[str] = []
    current = ""
    for char in nfc(value):
        if contains_cjk(char):
            current += char
        else:
            if len(current) >= 2:
                runs.append(current)
            current = ""
    if len(current) >= 2:
        runs.append(current)
    return runs
