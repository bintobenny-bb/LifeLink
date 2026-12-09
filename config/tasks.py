import logging
from io import StringIO

from celery import shared_task
from celery.signals import task_failure
from django.core.management import call_command

from ai_assistant.services.demand_forecast import dispatch_shortage_alerts_to_admins

celery_logger = logging.getLogger("celery")


@task_failure.connect
def log_celery_task_failure(sender=None, task_id=None, exception=None, **kwargs):
    """Log Celery task failures without leaking sensitive task arguments."""
    task_name = getattr(sender, "name", "unknown-task")
    celery_logger.error(
        "Celery task failed: name=%s task_id=%s error=%s",
        task_name,
        task_id,
        type(exception).__name__ if exception else "UnknownError",
    )


@shared_task(
    name="lifelink.monitor_blood_expiry",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def task_monitor_blood_expiry():
    out = StringIO()
    call_command("monitor_blood_expiry", stdout=out)
    return out.getvalue().strip()


@shared_task(
    name="lifelink.cleanup_expired_reservations",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def task_cleanup_expired_reservations():
    out = StringIO()
    call_command("cleanup_expired_reservations", stdout=out)
    return out.getvalue().strip()


@shared_task(
    name="lifelink.send_appointment_reminders",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def task_send_appointment_reminders(hours=24):
    out = StringIO()
    call_command("send_appointment_reminders", hours=hours, stdout=out)
    return out.getvalue().strip()


@shared_task(
    name="lifelink.check_critical_stock_alerts",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def task_check_critical_stock_alerts():
    out = StringIO()
    call_command("check_critical_stock_alerts", stdout=out)
    return out.getvalue().strip()


@shared_task(
    name="lifelink.dispatch_ai_shortage_alerts",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def task_dispatch_ai_shortage_alerts():
    return dispatch_shortage_alerts_to_admins()
