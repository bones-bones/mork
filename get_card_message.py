import hc_constants


def oversized_card_image_message(
    author_id: int,
    size_bytes: int,
    max_bytes: int = hc_constants.MAX_CARD_IMAGE_BYTES,
) -> str | None:
    """Return a rejection message if `size_bytes` exceeds `max_bytes`, else `None`."""
    if size_bytes <= max_bytes:
        return None
    size_mb = size_bytes / (1024 * 1024)
    max_mb = max_bytes // (1024 * 1024)
    return (
        f"<@{author_id}>, this file is too big yo. it's {size_mb:.1f} MB, "
        f"please keep it under {max_mb} MB. if you have a good reason, petition LLLLLL"
    )


def submission_card_name(content: str) -> str:
    return (content or "").strip().split("\n", 1)[0].strip()


def parseCardNameAndAuthor(acceptanceMessage: str) -> tuple[str, str]:
    message = acceptanceMessage or ""
    if not message:
        return "", ""
    if message.startswith("by "):
        return "", str(message.split("by ", 1)[1])
    if " by " in message:
        firstPart, secondPart = message.rsplit(" by ", 1)
        return str(firstPart), str(secondPart)
    return message, ""


def get_card_message(acceptanceMessage: str):
    dbname, card_author = parseCardNameAndAuthor(acceptanceMessage)

    resolvedName = dbname if dbname != "" else "Crazy card with no name"
    resolvedAuthor = card_author if card_author != "" else "no author"

    return f"**{resolvedName}** by **{resolvedAuthor}**"
