"""Processo dos agentes (agendador). Inicie com `python tarefas.py worker`.

O `python tarefas.py iniciar` (e o "Iniciar painel.bat") já liga este processo
junto com o painel.

Tarefas agendadas:
- Fase 1: no modo simulação, mantém os dados fictícios do dia em dia.
- Fase 2: lê o Olist (somente leitura) a cada OLIST_SYNC_MINUTES minutos.
- Fase 3: lê o Mercado Livre (perguntas, reputação, taxas) a cada ML_SYNC_MINUTES
  e roda o Respondedor de perguntas a cada AGENT_QUESTIONS_MINUTES.
- Fase 4: Vigia de estoque, Conferência de NF-e e Alerta de despacho a cada 15 min;
  Margem real e Termômetro da reputação a cada hora.
- Fase 5: Relatório diário (confere a cada 10 min se já passou do horário de envio).
"""

import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.blocking import BlockingScheduler

from app.agents.margin import run_margin_agent
from app.agents.nfe_check import run_nfe_check
from app.agents.dispatch import run_dispatch_alerts
from app.agents.postsale import run_postsale_agent
from app.agents.prices import run_prices_agent
from app.agents.reviews import run_reviews_agent
from app.agents.listings import run_listings_agent
from app.agents.questions import run_questions_agent
from app.agents.reputation import run_reputation_check
from app.agents.boost import run_boost_agent
from app.agents.stock_watch import run_stock_watch
from app.reports.daily import run_daily_report

from app.config import get_settings
from app.core.db import get_sessionmaker
from app.fake_data.seed import refresh_demo_if_stale
from app.sync.ml_sync import run_ml_sync
from app.automations.runner import run_automations
from app.sync.shopee_sync import keep_shopee_alive, run_shopee_sync
from app.sync.year_history import run_year_history
from app.sync.onix_sync import onix_due, run_onix_sync
from app.sync.olist_sync import run_olist_sync
from app.core.text import plural

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("worker")


def job_refresh_demo() -> None:
    """No modo simulação, gera os dados de 'hoje' quando o dia vira."""
    with get_sessionmaker()() as db:
        if refresh_demo_if_stale(db):
            logger.info("Dados de simulação do dia gerados.")


def job_sync_olist() -> None:
    """Lê novidades do Olist. Não faz nada se o Olist não estiver conectado.

    Também mantém a autorização viva: cada leitura renova o token quando preciso
    (o refresh token do Olist vale só 1 dia).
    """
    run = run_olist_sync(get_sessionmaker())
    if run is not None:
        logger.info("Olist: sincronização %s %s", run.status, run.counts)


def job_sync_ml() -> None:
    """Lê perguntas, reputação e taxas do Mercado Livre (nada é respondido aqui)."""
    run = run_ml_sync(get_sessionmaker())
    if run is not None:
        logger.info("Mercado Livre: sincronização %s %s", run.status, run.counts)


def job_year_history() -> None:
    """Relatório do ano: busca as vendas do ano no Mercado Livre e na Shopee, aos poucos (só leitura)."""
    try:
        counts = run_year_history(get_sessionmaker())
        if counts:
            logger.info("Relatório do ano: %s", counts)
    except Exception:  # noqa: BLE001 - o worker nunca pode cair
        logger.exception("Erro na busca das vendas do ano")


def job_shopee_token() -> None:
    """Shopee: lê pedidos, prazos de envio e taxas (renovando o acesso antes de vencer)."""
    try:
        run = run_shopee_sync(get_sessionmaker())
        if run is None:
            keep_shopee_alive(get_sessionmaker())
        else:
            logger.info("Shopee: sincronização %s %s", run.status, run.counts)
    except Exception:  # noqa: BLE001 - o worker nunca pode cair
        logger.exception("Erro na sincronização da Shopee")


def job_sync_onix() -> None:
    """Onix (loja física): custo, marca e qtd. mínima dos produtos — só leitura."""
    try:
        # Confere a cada 30 min; lê de fato a cada N horas (ou 1 hora depois de uma falha).
        settings = get_settings()
        if not onix_due(get_sessionmaker(), hours=max(1, settings.onix_sync_hours),
                        open_hour=settings.onix_open_hour, close_hour=settings.onix_close_hour):
            return
        run = run_onix_sync(get_sessionmaker())
        if run is not None:
            logger.info("Onix: %s %s", run.status, run.counts)
    except Exception:  # noqa: BLE001 - o worker nunca pode cair
        logger.exception("Erro ao ler o Onix")


def job_agent_questions() -> None:
    """Agente 1: gera sugestões de resposta (nada é enviado sem aprovação)."""
    run = run_questions_agent(get_sessionmaker())
    if run is not None:
        logger.info("Respondedor de perguntas: %s — %s", run.status, run.summary)


def job_agent_postsale() -> None:
    """Agente 5 — Pós-venda: sugere respostas às mensagens dos compradores e avisa reclamações."""
    try:
        run_postsale_agent(get_sessionmaker())
    except Exception:  # noqa: BLE001 - o worker nunca pode cair
        logger.exception("Erro no agente de pós-venda")


def job_checks() -> None:
    """Fase 4: Vigia de estoque e Conferência de NF-e (sem IA, só leitura e alertas), a cada 5 min."""
    for name, runner in (("Vigia de estoque", run_stock_watch), ("Conferência de NF-e", run_nfe_check),
                         ("Alerta de despacho", run_dispatch_alerts), ("Impulsionador da Shopee", run_boost_agent)):
        run = runner(get_sessionmaker())
        if run is not None:
            logger.info("%s: %s — %s", name, run.status, run.summary)


def job_margin() -> None:
    """De hora em hora: Margem real, Termômetro da reputação, Preços e Avaliações (Fase 7)."""
    for name, runner in (("Margem real", run_margin_agent), ("Termômetro da reputação", run_reputation_check),
                         ("Preços", run_prices_agent), ("Avaliações e devoluções", run_reviews_agent),
                         ("Anúncios", run_listings_agent)):
        run = runner(get_sessionmaker())
        if run is not None:
            logger.info("%s: %s — %s", name, run.status, run.summary)


def job_automations() -> None:
    """Automações: avisos por e-mail dos alertas novos (só o que a loja ligou em Automações)."""
    try:
        result = run_automations(get_sessionmaker())
        if result.sent or result.error:
            logger.info("Automações: %s%s", plural(result.sent, "aviso enviado"),
                        f" — erro: {result.error}" if result.error else "")
    except Exception:  # noqa: BLE001 - o worker nunca pode cair
        logger.exception("Erro nas automações")


def job_daily_report() -> None:
    """Fase 5: relatório diário (confere a cada 10 min se já passou do horário)."""
    run = run_daily_report(get_sessionmaker())
    if run is not None:
        logger.info("Relatório diário: %s — %s", run.status, run.summary)


def job_weekly_report() -> None:
    """Resumo semanal com IA (segunda a partir das 8h; confere a cada 30 min)."""
    try:
        from app.reports.weekly import run_weekly_report
        report = run_weekly_report(get_sessionmaker())
        if report is not None:
            logger.info("Resumo semanal: %s", report.status)
    except Exception:  # noqa: BLE001 - o agendador não pode parar
        logger.exception("Erro no resumo semanal")


def job_monthly_report() -> None:
    """Fechamento do mês por e-mail (dia 1 a partir das 8h; confere a cada 30 min)."""
    try:
        from app.reports.monthly import run_monthly_report
        report = run_monthly_report(get_sessionmaker())
        if report is not None:
            logger.info("Fechamento do mês: %s", report.status)
    except Exception:  # noqa: BLE001 - o agendador não pode parar
        logger.exception("Erro no fechamento do mês")


def job_daily_backup() -> None:
    """Cópia de segurança diária do banco local (SQLite). No servidor, quem copia é o serviço backup."""
    try:
        from app.core.backup import daily_backup
        path = daily_backup()
        if path is not None:
            logger.info("Cópia de segurança diária salva: %s", path.name)
    except Exception:  # noqa: BLE001 - o agendador não pode parar
        logger.exception("Erro na cópia de segurança diária")


def main() -> None:
    settings = get_settings()
    settings.check_ready()
    scheduler = BlockingScheduler(timezone=settings.tz)
    if settings.dry_run:
        scheduler.add_job(job_refresh_demo, "interval", minutes=15, id="refresh_demo",
                          max_instances=1, coalesce=True)
        job_refresh_demo()
    scheduler.add_job(job_sync_olist, "interval", minutes=settings.olist_sync_minutes, id="sync_olist",
                      max_instances=1, coalesce=True)
    scheduler.add_job(job_sync_ml, "interval", minutes=settings.ml_sync_minutes, id="sync_ml",
                      max_instances=1, coalesce=True)
    scheduler.add_job(job_shopee_token, "interval", minutes=settings.shopee_sync_minutes, id="shopee_token",
                      max_instances=1, coalesce=True)
    if settings.onix_configured:
        # Primeira leitura logo ao ligar (em segundo plano, sem atrasar o resto).
        scheduler.add_job(job_sync_onix, "interval", minutes=30, id="sync_onix",
                          max_instances=1, coalesce=True, next_run_time=datetime.now(settings.tz))
    scheduler.add_job(job_agent_questions, "interval", minutes=settings.agent_questions_minutes,
                      id="agent_questions", max_instances=1, coalesce=True)
    scheduler.add_job(job_agent_postsale, "interval", minutes=1, id="agent_postsale",
                      max_instances=1, coalesce=True)
    scheduler.add_job(job_checks, "interval", minutes=5, id="checks", max_instances=1, coalesce=True)
    # Primeira rodada 1 minuto depois de ligar: o painel reinicia a cada atualização e, sem isso,
    # a busca do ano esperaria 10 minutos de novo a cada reinício.
    scheduler.add_job(job_year_history, "interval", minutes=10, id="year_history", max_instances=1, coalesce=True,
                      next_run_time=datetime.now(settings.tz) + timedelta(minutes=1))
    scheduler.add_job(job_margin, "interval", minutes=60, id="margin", max_instances=1, coalesce=True)
    scheduler.add_job(job_daily_report, "interval", minutes=10, id="daily_report", max_instances=1, coalesce=True)
    scheduler.add_job(job_automations, "interval", minutes=1, id="automations", max_instances=1, coalesce=True)
    scheduler.add_job(job_weekly_report, "interval", minutes=30, id="weekly_report", max_instances=1, coalesce=True)
    scheduler.add_job(job_monthly_report, "interval", minutes=30, id="monthly_report", max_instances=1, coalesce=True)
    scheduler.add_job(job_daily_backup, "interval", minutes=60, id="daily_backup", max_instances=1, coalesce=True,
                      next_run_time=datetime.now(settings.tz) + timedelta(minutes=2))
    logger.info("Worker iniciado (DRY_RUN=%s). Ctrl+C para parar.", settings.dry_run)
    try:
        job_sync_olist()
        job_sync_ml()
        job_shopee_token()
        job_checks()
        job_margin()
        job_daily_report()
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Worker parado.")


if __name__ == "__main__":
    main()
