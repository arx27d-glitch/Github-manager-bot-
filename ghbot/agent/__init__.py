"""AI agent: lets users run their whole GitHub account in plain language.

safety.py  secret redaction and path rules
tools.py   registry of every GitHub action the AI may call (read / write / danger)
runner.py  tool-calling loop with confirmation pauses and prompt-injection guard
render.py  plain-text rendering of tool results (used by the slash commands)
"""
