"""Cópia de segurança do banco: antes de atualizar a estrutura (migrações) e uma por dia.

SQLite (o banco local do computador da loja): cópias em data/backups, feitas aqui com a API de
backup do SQLite (a cópia fica consistente mesmo com o painel aberto). Guarda as últimas KEEP.
PostgreSQL (servidor): quem copia é o serviço "backup" do docker-compose (deploy/backup.sh), na
pasta ./backups, que o painel lê só para mostrar a situação em Contas conectadas.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from app.config import get_settings

ROOT = Path(__file__).resolve().parents[2]
KEEP = 14
DAILY_EVERY = timedelta(hours=24)
LATE_AFTER = timedelta(hours=36)  # sem cópia nova há mais que isso = atrasada
FAIL_FILE = "ultima-falha.txt"     # existe enquanto a última tentativa de cópia falhou
SERVER_FOLDER = ROOT / "backups"   # docker-compose: ./backups montada no painel (só leitura)


def sqlite_path(url: str) -> Path | None:
    if not url.startswith("sqlite:///") or url.endswith(":memory:"):
        return None
    path = Path(url.split("///", 1)[1])
    return path if path.is_absolute() else ROOT / path


def pending_migrations(db_file: Path) -> str | None:
    """Versão nova que será aplicada, ou None se o banco já está atualizado (ou não existe)."""
    if not db_file.exists():
        return None
    head = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
    with sqlite3.connect(db_file) as conn:
        try:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        except sqlite3.OperationalError:
            return None
    current = row[0] if row else None
    return head if current and current != head else None


def backup_before_migrate(url: str | None = None, *, always: bool = False) -> Path | None:
    """Copia o banco se houver migração pendente (ou sempre, com always=True)."""
    db_file = sqlite_path(url or get_settings().database_url)
    if db_file is None or not db_file.exists():
        return None
    head = pending_migrations(db_file)
    if head is None and not always:
        return None
    folder = db_file.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    label = f"antes-da-versao-{head}" if head else "manual"
    target = folder / f"{db_file.stem}-{datetime.now():%Y%m%d-%H%M%S}-{label}.db"
    with sqlite3.connect(db_file) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    for old in sorted(folder.glob(f"{db_file.stem}-*.db"))[:-KEEP]:
        old.unlink()
    return target


def _folder_and_pattern(url: str) -> tuple[Path, str] | None:
    db_file = sqlite_path(url)
    if db_file is not None:
        return db_file.parent / "backups", f"{db_file.stem}-*.db"
    if url.startswith("postgresql"):
        return SERVER_FOLDER, "painel-*.dump"
    return None


def daily_backup(url: str | None = None, *, now: datetime | None = None) -> Path | None:
    """Cópia diária do SQLite (chamada pelo worker de hora em hora; só copia se a última tem 24 h)."""
    url = url or get_settings().database_url
    db_file = sqlite_path(url)
    if db_file is None or not db_file.exists():
        return None
    folder = db_file.parent / "backups"
    copies = sorted(folder.glob(f"{db_file.stem}-*.db"), key=lambda f: f.stat().st_mtime)
    now = now or datetime.now()
    if copies and now - datetime.fromtimestamp(copies[-1].stat().st_mtime) < DAILY_EVERY:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{db_file.stem}-{now:%Y%m%d-%H%M%S}-diaria.db"
    try:
        with sqlite3.connect(db_file) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
    except (sqlite3.Error, OSError) as exc:
        target.unlink(missing_ok=True)
        (folder / FAIL_FILE).write_text(f"{now:%Y-%m-%d %H:%M:%S} {type(exc).__name__}", encoding="utf-8")
        raise
    (folder / FAIL_FILE).unlink(missing_ok=True)
    for old in sorted(folder.glob(f"{db_file.stem}-*.db"))[:-KEEP]:
        old.unlink()
    return target


@dataclass
class BackupStatus:
    state: str  # "em_dia" | "atrasada" | "falhou" | "sem_copia" | "indisponivel"
    last_at: datetime | None = None
    copies: int = 0
    total_bytes: int = 0
    server: bool = False  # cópias feitas pelo servidor (PostgreSQL)

    @property
    def size_label(self) -> str:
        mb = self.total_bytes / 1024 / 1024
        return f"{mb:.1f} MB".replace(".", ",") if mb >= 0.1 else "menos de 0,1 MB"


def backup_status(url: str | None = None, *, now: datetime | None = None) -> BackupStatus:
    """Situação das cópias de segurança: última, quantas guardadas, tamanho e se está em dia."""
    found = _folder_and_pattern(url or get_settings().database_url)
    if found is None:
        return BackupStatus("indisponivel")
    folder, pattern = found
    server = pattern.endswith(".dump")
    if server and not folder.exists():
        return BackupStatus("indisponivel", server=True)
    copies = [f for f in folder.glob(pattern) if f.is_file()] if folder.exists() else []
    if not copies:
        return BackupStatus("falhou" if (folder / FAIL_FILE).exists() else "sem_copia", server=server)
    last = max(copies, key=lambda f: f.stat().st_mtime)
    last_at = datetime.fromtimestamp(last.stat().st_mtime)
    status = BackupStatus("em_dia", last_at, len(copies), sum(f.stat().st_size for f in copies), server)
    if (folder / FAIL_FILE).exists():
        status.state = "falhou"
    elif (now or datetime.now()) - last_at > LATE_AFTER:
        status.state = "atrasada"
    return status
