"""Secret detection and path rules shared by the AI assistant and the agent tools."""
import re

SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|\b\d{8,10}:[A-Za-z0-9_-]{35}\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|(?<=://)[^\s/:@]+:[^\s@]+(?=@)")

_SAFE_ENV_SUFFIX = (".example", ".sample", ".template", ".dist")
_SECRET_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials", "secrets.json"}
_SECRET_EXT = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")


def redact(text: str) -> str:
    """Replace anything that looks like a token or password with [REDACTED]."""
    return SECRETS.sub("[REDACTED]", text)


def has_secret(text: str) -> bool:
    return bool(SECRETS.search(text))


def is_secret_path(path: str) -> bool:
    """True for files that normally hold secrets (.env, private keys...). .env.example is fine."""
    name = path.rsplit("/", 1)[-1].lower()
    if name.startswith(".env"):
        return not name.endswith(_SAFE_ENV_SUFFIX)
    return name in _SECRET_NAMES or name.endswith(_SECRET_EXT)
