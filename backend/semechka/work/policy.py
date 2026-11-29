"""Permission policy for Work tool calls (PLAN.md section 7) as code.

`decide(effect, mode, elevated)` is the table; `risk(tool, args)` the deterministic "elevated" rules; `forbidden(tool, args)`
the few things no mode allows (the host, its sockets, credentials, cloud metadata). Modes only ever narrow: a subagent runs
with `narrow(parent_mode, requested_mode)`, so it can never be more permissive than the agent that started it.

The container is the security boundary; this policy is the consent layer on top of it (what the person is asked about).
"""
from __future__ import annotations

import re

from .contracts import MODE_ORDER, Mode, PolicyDecision, ToolSpec, narrow

# effect -> (ask, auto, full).  "auto*" = auto unless elevated (then ask).
TABLE: dict[str, tuple[str, str, str]] = {
    "read":         ("auto", "auto",  "auto"),
    "orchestrate":  ("auto", "auto",  "auto"),
    "propose":      ("auto", "auto",  "auto"),
    "write":        ("ask",  "auto*", "auto"),
    "exec":         ("ask",  "auto*", "auto"),
    "install":      ("ask",  "auto*", "auto"),
    "browser_read": ("ask",  "auto*", "auto"),
    "browser_act":  ("ask",  "auto*", "auto"),
    "delete":       ("ask",  "ask",   "auto"),
    "record":       ("ask",  "ask",   "auto"),
    "external":     ("ask",  "ask",   "ask"),
}

REASONS = {
    "read": "Reads data",
    "orchestrate": "Coordinates agents",
    "propose": "Proposes something for you to review",
    "write": "Creates or changes files in the project workspace",
    "exec": "Runs a command in the project container (no network)",
    "install": "Runs a command with internet access (for example a package install)",
    "browser_read": "Opens or reads a web page in the browser",
    "browser_act": "Clicks, types or submits in the browser",
    "delete": "Deletes files in the project workspace",
    "record": "Saves memory or a decision directly",
    "external": "Has an effect outside the workspace",
}

MODES = [("ask", "Ask"), ("auto", "Automatic"), ("full", "Full Workspace Access")]


def decide(effect: str, mode: str, elevated: bool = False, reason: str = "") -> PolicyDecision:
    """The PLAN.md 7 table. Unknown effects are denied (safest default, investigation 04 risk 9)."""
    row = TABLE.get(effect)
    m = mode if mode in MODE_ORDER else "ask"
    if row is None:
        return PolicyDecision("deny", reason or "This kind of action is not allowed in Work.", elevated)
    cell = row[MODE_ORDER[m]]
    if cell == "auto*":
        cell = "ask" if elevated else "auto"
    return PolicyDecision(cell, reason or REASONS.get(effect, ""), elevated)  # type: ignore[arg-type]


def narrow_mode(parent: str | None, requested: str | None) -> Mode:
    """Subagent mode = the stricter of the parent's and the requested one; nothing requested = the parent's."""
    return narrow(parent, requested) if requested else narrow(parent)


def allowed_modes(ceiling: str) -> list[dict]:
    c = MODE_ORDER.get(ceiling, 0)
    return [{"id": i, "label": label, "allowed": MODE_ORDER[i] <= c} for i, label in MODES]


# ---- deterministic risk rules --------------------------------------------------------------------------------------------
_SH = r"(?:^|[\s;&|(`$])"
_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|da|k|fi)?sh\b"), "Pipes a download straight into a shell"),
    (re.compile(_SH + r"git\s+(?:-\S+\s+)*push\b"), "Pushes to a git remote"),
    (re.compile(_SH + r"(?:ssh|scp|sftp|telnet|nc|ncat|netcat|socat)(?:\s|$)"), "Opens a connection to another machine"),
    (re.compile(_SH + r"rsync\b[^;&|]*\S+:"), "Copies files to or from another machine"),
    (re.compile(_SH + r"sudo\b"), "Asks for administrator rights"),
    (re.compile(_SH + r"rm\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*\s+|-[a-zA-Z]*f[a-zA-Z]*\s+|--recursive\s+|--force\s+)+"
                r"(?:/work/?|/|~/?|\.|\./|\*|/work/\*|\$HOME/?)(?:\s|$|;|&)"), "Deletes the whole project or more"),
    (re.compile(r"\b(?:pip3?|python3?\s+-m\s+pip|npm|pnpm|yarn|gem|cargo)\s+(?:install|add|i)\b[^;&|]*(?:https?://|git\+|git@)"),
     "Installs a package from a URL"),
    (re.compile(r"(?:>>?|\btee\s+(?:-a\s+)?)\s*/(?!work\b|work/|tmp\b|tmp/|dev/null\b|dev/stdout\b|dev/stderr\b)\S"),
     "Writes outside /work"),
    (re.compile(r"\bchmod\s+[^;&|]*[ugoa]*\+[rwx]*s"), "Sets a setuid/setgid bit"),
]
_FORBIDDEN: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?:docker|podman|containerd)\.sock|/run/podman|/var/run/docker"), "Container runtime sockets are off limits."),
    (re.compile(r"169\.254\.169\.254|metadata\.google\.internal|\bfd00:ec2::254\b"), "Cloud metadata addresses are off limits."),
    (re.compile(r"/etc/shadow\b|\.ssh/id_[a-z0-9]+\b|/proc/1/(?:environ|root)\b"), "Host credentials are off limits."),
]
_COMMAND_KEYS = ("command", "code", "script", "shell")


def _command_text(args: dict) -> str:
    return "\n".join(str(args[k]) for k in _COMMAND_KEYS if isinstance(args.get(k), str))


def risk(tool: str, args: dict, spec: ToolSpec | None = None) -> str | None:
    """A short reason when the call is 'elevated' (deterministic rules, PLAN.md 7), else None. The tool's own `risk` hook runs
    first, then the built-in command and browser rules."""
    if spec is not None and spec.risk is not None:
        try:
            r = spec.risk(args)
        except Exception:
            r = "The tool could not assess its own risk"
        if r:
            return r
    text = _command_text(args)
    if text:
        for rx, why in _RULES:
            if rx.search(text):
                return why
    if tool.startswith("browser") or (spec is not None and spec.effect in ("browser_act", "browser_read")):
        action = str(args.get("action") or "").lower()
        field = " ".join(str(args.get(k) or "") for k in ("selector", "field", "field_type", "input_type")).lower()
        if "password" in field or args.get("field_type") == "password":
            return "Types into a password field"
        if action in ("submit",) or args.get("submit") is True:
            return "Submits a form"
        if any(w in field for w in ("card", "cvc", "cvv", "iban", "payment")):
            return "Types into a payment field"
    return None


def forbidden(tool: str, args: dict) -> str | None:
    text = _command_text(args) + "\n" + "\n".join(str(args.get(k) or "") for k in ("path", "url", "cwd"))
    for rx, why in _FORBIDDEN:
        if rx.search(text):
            return why
    return None


def effect_for(spec: ToolSpec, args: dict) -> str:
    """A command that asks for network access is an install-class effect, whatever the tool's static class."""
    if spec.effect == "exec" and bool(args.get("network")):
        return "install"
    return spec.effect


def evaluate(spec: ToolSpec, args: dict, mode: str) -> tuple[str, str, PolicyDecision]:
    """-> (effect, risk reason or '', decision) for one requested call."""
    why = forbidden(spec.name, args)
    eff = effect_for(spec, args)
    if why:
        return eff, why, PolicyDecision("deny", why, True)
    r = risk(spec.name, args, spec) or ""
    d = decide(eff, mode, bool(r))
    if r and d.decision == "ask":
        d.reason = f"{d.reason}. {r}."
    return eff, r, d
