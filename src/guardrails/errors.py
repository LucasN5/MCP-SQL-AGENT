"""Error shared by the guardrails."""


class GuardrailBlockedError(ValueError):
    """The request was refused; the message says why and is safe to show to the LLM."""
