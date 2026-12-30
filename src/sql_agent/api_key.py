def is_one_key(text: str) -> bool:
    return bool(text) and text.isascii() and text.isprintable() and " " not in text
