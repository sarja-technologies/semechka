"""Generation speed of one model reply, in tokens per second. Chat and Work both use it.

A speed is only ever a real measurement, never an estimate:
  * "backend": the model server's own generation speed (`predicted_per_second` in its timings: llama.cpp, Ollama, Yaob,
    Sarness). Used as it is.
  * "measured by Semechka": the completion tokens the server counted, divided by the time from the first token to the last
    token of this reply. Queue time, model loading and reading the prompt are not in it.

No speed (None) when neither exists, when the reply is too short to time, or when the reply took more than one model call
(a retry or a repair turn: the time and the tokens of the calls cannot be divided honestly).
"""
from __future__ import annotations

import math

MIN_TOKENS = 8        # a measured speed needs at least this many tokens: a few tokens in a fraction of a second say nothing
MIN_SECONDS = 0.5     # ... and at least this much time between the first and the last token
SOURCE_SERVER = "backend"
SOURCE_MEASURED = "measured by Semechka"


def generation_speed(*, timings: dict | None, completion_tokens: int | None, first_at: float | None, last_at: float | None,
                     calls: int = 1) -> tuple[float, str] | None:
    """(tokens per second, where it came from), or None. `first_at` / `last_at` are monotonic clock readings of the first and
    the last token of the reply; `calls` is how many model calls made this reply (only one call gives a speed)."""
    if calls != 1:
        return None
    server = (timings or {}).get("predicted_per_second") if isinstance(timings, dict) else None
    if isinstance(server, (int, float)) and not isinstance(server, bool) and math.isfinite(server) and server > 0:
        return round(float(server), 2), SOURCE_SERVER
    if not completion_tokens or first_at is None or last_at is None:
        return None
    span = last_at - first_at
    if completion_tokens < MIN_TOKENS or not math.isfinite(span) or span <= 0 or span < MIN_SECONDS:
        return None
    return round(completion_tokens / span, 2), SOURCE_MEASURED


def speed_fields(speed: tuple[float, str] | None) -> dict:
    """The optional fields a saved event or stored reply carries; empty when there is no speed (old data has none either)."""
    if not speed:
        return {}
    return {"tokens_per_s": speed[0], "tps_source": speed[1]}
