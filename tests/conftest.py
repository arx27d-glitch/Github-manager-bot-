"""Test setup: make `ghbot` importable and let the pure-Python parts load without the Telegram/HTTP stack."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:  # the agent tests never open a network connection; a stub is enough when aiohttp is not installed
    import aiohttp  # noqa: F401
except ImportError:
    stub = types.ModuleType("aiohttp")
    stub.ClientSession = stub.ClientTimeout = object
    sys.modules["aiohttp"] = stub
