"""Kora's agent council.

Kora (the analysis engine, plus Claude for chat) and Atlas (an independent research and risk reviewer on the OpenAI
API) assess the same facts separately, and the platform records both. Neither agent can place, change or close a
trade, approve a strategy or loosen a gate. In shadow mode (the default) Atlas changes nothing; in veto mode it can only
downgrade an eligible setup to Watch. See docs/agents.md.
"""
