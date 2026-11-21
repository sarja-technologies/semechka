"""Process-level configuration (environment only). Product settings live in the settings registry."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _data_dir() -> Path:
    return Path(os.environ.get("SEMECHKA_DATA_DIR", Path.home() / ".local/share/semechka")).expanduser()


@dataclass
class Config:
    data_dir: Path = field(default_factory=_data_dir)
    database_url: str | None = field(default_factory=lambda: os.environ.get("SEMECHKA_DATABASE_URL"))
    # Private by default: loopback only. LAN exposure is an explicit choice.
    host: str = field(default_factory=lambda: os.environ.get("SEMECHKA_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("SEMECHKA_PORT", "8780")))
    secure_cookies: bool = field(default_factory=lambda: os.environ.get("SEMECHKA_SECURE_COOKIES", "auto") == "1")
    cookie_mode: str = field(default_factory=lambda: os.environ.get("SEMECHKA_SECURE_COOKIES", "auto"))
    web_dir: Path | None = field(default_factory=lambda: Path(p) if (p := os.environ.get("SEMECHKA_WEB_DIR")) else None)
    # Trinodal AI (the same-origin /trinodal/ proxy). The service token is read from this file on every request that
    # needs it; it is never stored in the database and never returned by any API. Default: <data dir>/trinodal-token.
    trinodal_token_file: Path | None = field(default_factory=lambda: Path(p).expanduser() if (p := os.environ.get("SEMECHKA_TRINODAL_TOKEN_FILE")) else None)
    # The name this instance gives itself in the X-Trinodal-Actor header (<name>/<user id>). Default: derived from the
    # instance's own key, so it is stable and unique without being configured.
    instance_name: str = field(default_factory=lambda: os.environ.get("SEMECHKA_INSTANCE_NAME", ""))
    # Where the shared secret for the signed Schemra proxy headers lives (a file, mode 0600; never in the database).
    schemra_secret_file: str | None = field(default_factory=lambda: os.environ.get("SEMECHKA_SCHEMRA_SECRET_FILE") or None)
    # 3D Studio (docs/STUDIO3D.md): the Spark's Studio3D service and the photogrammetry service behind it. The Studio3D bearer token is read from this
    # file on every request that needs it; it is never stored in the database, in the repository or in any response. Both URLs are private-network only.
    studio3d_url: str = field(default_factory=lambda: os.environ.get("SEMECHKA_STUDIO3D_URL", "").rstrip("/"))
    studio3d_token_file: Path | None = field(default_factory=lambda: Path(p).expanduser() if (p := os.environ.get("SEMECHKA_STUDIO3D_TOKEN_FILE")) else None)
    recon3d_url: str = field(default_factory=lambda: os.environ.get("SEMECHKA_RECON3D_URL", "").rstrip("/"))
    # Test hooks: disable background sweepers.
    background: bool = True

    def ensure(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.data_dir, 0o700)

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'semechka.db'}"

    @property
    def key_path(self) -> Path:
        return self.data_dir / "master.key"

    @property
    def trinodal_token_path(self) -> Path:
        return self.trinodal_token_file or (self.data_dir / "trinodal-token")

    @property
    def studio3d_token_path(self) -> Path:
        return self.studio3d_token_file or (self.data_dir / "studio3d-token")

    @property
    def setup_token_path(self) -> Path:
        return self.data_dir / "setup-token"

    @property
    def schemra_secret_path(self) -> Path:
        return Path(self.schemra_secret_file).expanduser() if self.schemra_secret_file else self.data_dir / "schemra-proxy.secret"
