from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from .config import Config
from .crypto import Vault, load_or_create_master_key
from . import migrations
from .db import Database
from .scheduler import Scheduler
from .security import RateLimiter
from .settings_svc import SettingsService


@dataclass
class AppState:
    cfg: Config
    db: Database
    vault: Vault
    settings: SettingsService
    limiter: RateLimiter = field(default_factory=RateLimiter)
    active: dict[str, int] = field(default_factory=dict)  # user_id -> in-flight generations
    health_cache: dict[str, tuple[float, dict]] = field(default_factory=dict)
    started: float = field(default_factory=time.time)
    seen: dict[str, float] = field(default_factory=dict)  # session id_hash -> last activity, written to the database in batches
    stop_events: dict[str, asyncio.Event] = field(default_factory=dict)
    scheduler: Scheduler = field(default_factory=Scheduler)  # per-backend generation queue (see scheduler.py)
    trinodal_open: dict[str, int] = field(default_factory=dict)  # user_id -> requests being served through /trinodal/
    lifecycle: dict[str, dict] = field(default_factory=dict)  # backend_id -> model load/unload in progress or last

    @property
    def cookie_name(self) -> str:
        """Per-instance session cookie. Browsers share cookies across ports on one host, so two instances
        on the same address must not use the same name. Derived from this instance's own master key."""
        return "smk_" + self.vault.mac("session-cookie-name", "cookie")[:10]

    @classmethod
    def build(cls, cfg: Config) -> "AppState":
        cfg.ensure()
        db = Database(cfg.db_url)
        from . import models_film, models_goose  # noqa: F401  (additive tables)
        from .work import models as _work2_models  # noqa: F401  (0.22.0 Work tables, additive)
        db.create_all()
        migrations.apply(db, cfg.data_dir)
        vault = Vault(load_or_create_master_key(cfg.key_path))
        return cls(cfg, db, vault, SettingsService(db, vault))
