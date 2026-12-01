"""Tarefas do dia da equipe (ex.: "imprimir etiquetas até 10h") e quem marcou como feita."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class Task(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    # Responsável (vazio = qualquer pessoa da equipe pode fazer).
    assignee_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"),
                                                    nullable=True)
    # Quando aparece: todo_dia | dias_uteis | seg..dom (um dia da semana) | uma_vez (no dia ``on_date``).
    repeat: Mapped[str] = mapped_column(String(20), default="dias_uteis")
    on_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "10:00" (opcional)
    is_active: Mapped[bool] = mapped_column(default=True)


class TaskDone(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "task_done"
    __table_args__ = (UniqueConstraint("company_id", "task_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    done_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    done_at: Mapped[datetime] = mapped_column(DateTime)
