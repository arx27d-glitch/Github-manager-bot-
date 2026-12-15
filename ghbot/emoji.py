"""Premium (custom) emoji helpers.

IDs come from your telegram-premium-emoji-ids.json (pack: SoLo_HaMiD).
To add more, just add a line:  "name": ("<custom_emoji_id>", "fallback emoji")
"""
import re

EMOJI = {
    "ok":     ("5084979757905347540", "✅"),
    "fire":   ("5116414868357907335", "🔥"),
    "bolt":   ("5085022089103016925", "⚡"),
    "spark":  ("5104960787579929462", "✨"),
    "heart":  ("5084974483685507801", "💜"),
    "blue":   ("5082628525303792441", "💙"),
    "no":     ("5116151848855667552", "🚫"),
    "warn":   ("4915853119839011973", "⚠️"),
    "pin":    ("4917985158784615388", "📌"),
    "lock":   ("4904500559203009298", "🔒"),
    "globe":  ("4906943755644306322", "🌐"),
    "new":    ("4918438965029110683", "🆕"),
    "case":   ("5118686540985271080", "💼"),
    "brain":  ("5116599934203724812", "🧠"),
    "alarm":  ("5116508099213001597", "🚨"),
    "link":   ("4916086774649848789", "🔗"),
    "star":   ("5116163917713769254", "⭐"),
    "chat":   ("5116468787377341336", "💬"),
    "ninja":  ("5116116063188157350", "🥷"),
    "alien":  ("5116512467194741904", "👾"),
    "bell":   ("4915820259044230152", "🔔"),
    "user":   ("5116582462276764538", "👤"),
    "gear":   ("4904936030232117798", "⚙️"),
    "top":    ("4904832912362309275", "🔝"),
    "test":   ("5134183530313548836", "🧪"),
    "snake":  ("5116298753917060171", "🐍"),
    "bulb":   ("5123359615727174427", "💡"),
    "wave":   ("4918354603281482671", "👋"),
    "clock":  ("5123230779593196220", "⏰"),
    "money":  ("5116648080787112958", "💰"),
    "skull":  ("5125286720308249351", "💀"),
    "up":     ("5116395218882528029", "⏫"),
    "down":   ("5116204921766544244", "⏬"),
    "bomb":   ("5134472688986756318", "💣"),
    "ghost":  ("5082478549340783285", "👻"),
    "ufo":    ("5116380246626534280", "🛸"),
    "thumb":  ("4915896438879159184", "👍"),
    "cam":    ("4918159650420950146", "📷"),
    "eye":    ("5122983123188974322", "👁"),
    "next":   ("5426957556662681471", "➡️"),
    "cross":  ("5427072554412032448", "❌"),
    "crown":  ("5424915918188726339", "👑"),
    "back":   ("5415640923428112589", "↗"),
}


def e(name: str) -> str:
    """Inline premium emoji for HTML parse mode."""
    eid, fb = EMOJI[name]
    return f'<tg-emoji emoji-id="{eid}">{fb}</tg-emoji>'


def icon(name: str | None) -> str | None:
    """custom_emoji_id for inline button icons."""
    return EMOJI[name][0] if name else None


_TAG = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)


def strip_premium(text: str) -> str:
    """Replace premium emoji tags with their normal fallback emoji."""
    return _TAG.sub(r"\1", text)


# ------------------------------------------------------------------ buttons
# normal emoji at the start of a button label -> premium emoji that replaces it
AUTO = {
    "✅": "ok", "🚫": "no", "🔒": "lock", "🔑": "lock", "🌐": "globe", "👤": "user", "⚙️": "gear",
    "💬": "chat", "🔗": "link", "🔔": "bell", "👑": "crown", "⭐": "star", "⚡": "bolt", "🧪": "test",
    "⬆️": "up", "⬇️": "down", "👍": "thumb", "➡️": "next", "📂": "case", "➕": "new", "🤖": "brain",
    "🔎": "eye", "🧠": "brain", "❓": "bulb", "✖️": "cross", "👁": "eye",
}


def split_label(text: str) -> tuple[str, str]:
    """('🗑', 'Delete') for '🗑 Delete'; ('', text) when there is no leading emoji."""
    head, _, rest = text.partition(" ")
    if head and not any(ch.isalnum() for ch in head):
        return head, rest.strip()
    return "", text


_DANGER_EMOJI = {"🗑", "🚫", "➖", "🚪", "✖️", "⏹", "🔌", "🔴"}
_SUCCESS_EMOJI = {"✅", "➕", "▶️", "⬆️", "🟢", "🔀", "👍"}
_PRIMARY_CB = {"rps", "pf", "ib", "sr", "rm", "fb0", "il:open", "pl:open", "al", "cp", "ad", "ai"}


def button_style(text: str, cb: str | None, ic: str | None) -> str | None:
    """red = destructive, green = create / confirm, blue = main sections, None = default."""
    head = split_label(text)[0]
    if ic in ("no", "bomb") or head in _DANGER_EMOJI:
        return "danger"
    if head in ("⬅️", "🏠", "↩️"):  # navigation stays neutral
        return None
    # "show open / show closed" are filters, not actions
    if cb in ("il:closed", "pl:closed", "il:open", "pl:open") and head in ("🟢", "🔴"):
        return None
    if ic in ("ok", "new") or head in _SUCCESS_EMOJI:
        return "success"
    if cb in _PRIMARY_CB or cb == "login":
        return "primary"
    return None
