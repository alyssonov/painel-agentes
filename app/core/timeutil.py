"""Datas: o banco guarda UTC; a loja enxerga o horário de Brasília."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.core.db import utcnow


def store_tz() -> ZoneInfo:
    return get_settings().tz


def local_today() -> date:
    """Data de hoje no fuso da loja."""
    return datetime.now(store_tz()).date()


def local_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Início e fim de um dia local, convertidos para UTC (sem fuso) para consultar o banco."""
    tz = store_tz()
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = start + timedelta(days=1)
    return (
        start.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
        end.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
    )


def to_local(dt_utc: datetime) -> datetime:
    """Converte uma data do banco (UTC) para o horário da loja."""
    return dt_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(store_tz())


def time_ago(dt_utc: datetime | None, now: datetime | None = None) -> str:
    """Tempo desde uma data do banco (UTC), em português simples: "agora", "há 12 min", "há 3 h", "há 2 dias"."""
    if dt_utc is None:
        return ""
    minutes = int(((now or utcnow()) - dt_utc).total_seconds() // 60)
    if minutes < 1:
        return "agora"
    if minutes < 60:
        return f"há {minutes} min"
    if minutes < 24 * 60:
        return f"há {minutes // 60} h"
    days = minutes // (24 * 60)
    return "há 1 dia" if days == 1 else f"há {days} dias"


__all__ = ["local_today", "local_day_bounds_utc", "to_local", "utcnow", "store_tz", "time_ago"]
