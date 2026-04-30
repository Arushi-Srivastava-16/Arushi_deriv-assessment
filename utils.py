def sanitize_input(text: str) -> str:
    return text.strip()


def truncate(text: str, max_chars: int = 4000) -> str:
    return text[:max_chars]
