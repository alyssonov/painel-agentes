"""Meta de faturamento do mês: quanto já foi, previsão no ritmo atual e quanto falta por dia.

A meta fica nas regras da loja (``store_settings``, chave ``meta_mensal_cents``) e vale para
todo mês até alguém mudar. O faturamento é o mesmo do quadro "Este mês" (sem cancelados).
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc
from app.services.store_settings import get_setting, set_setting

KEY = "meta_mensal_cents"


def get_goal(db: Session) -> int:
    try:
        return max(0, int(get_setting(db, KEY) or 0))
    except (TypeError, ValueError):
        return 0


def set_goal(db: Session, cents: int) -> None:
    set_setting(db, KEY, max(0, int(cents)))


@dataclass
class GoalView:
    goal: int
    achieved: int
    projection: int      # fechamento do mês se o ritmo continuar
    per_day_needed: int  # quanto vender por dia (de hoje até o fim do mês) para bater
    days_left: int
    early: bool = False  # primeiros dias do mês: previsão ainda instável

    @property
    def pct(self) -> float:
        return min(self.achieved / self.goal * 100, 100.0) if self.goal else 0.0

    @property
    def done(self) -> bool:
        return self.achieved >= self.goal

    @property
    def on_track(self) -> bool:
        return self.projection >= self.goal


def goal_view(goal: int, achieved: int, today: date, now_utc: datetime) -> GoalView | None:
    """Conta da meta. ``achieved`` = faturamento do mês até agora."""
    if not goal:
        return None
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    day_start, _ = local_day_bounds_utc(today)
    # Dias decorridos, com a fração de hoje (às 12h de hoje conta meio dia).
    elapsed = (today.day - 1) + max(0.0, min(1.0, (now_utc - day_start).total_seconds() / 86400))
    elapsed = max(elapsed, 0.25)  # começo do mês: evita previsão exagerada nas primeiras horas
    projection = round(achieved / elapsed * days_in_month)
    days_left = days_in_month - today.day + 1  # hoje ainda conta
    per_day = max(0, -(-(goal - achieved) // days_left)) if days_left else 0
    return GoalView(goal, achieved, projection, per_day, days_left, early=today.day <= 3)
