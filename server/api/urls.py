from django.urls import path

from . import views

urlpatterns = [
    path("env", views.env),
    path("jira/check", views.check_jira),
    path("migrations", views.migrations),
    path("migrations/<str:mid>", views.migration),
    path("migrations/<str:mid>/jobs", views.start_job),
    path("migrations/<str:mid>/jobs/latest", views.job_latest),
    path("migrations/<str:mid>/jobs/stop", views.job_stop),
    path("migrations/<str:mid>/retry-failed", views.retry_failed),
    path("migrations/<str:mid>/repair", views.repair),
    path("migrations/<str:mid>/preflight", views.preflight),
    path("migrations/<str:mid>/preflight/decide", views.preflight_decide),
    path("migrations/<str:mid>/preflight/approve", views.preflight_approve),
    path("migrations/<str:mid>/policy", views.policy),
    path("migrations/<str:mid>/failures", views.failures),
    path("migrations/<str:mid>/plan", views.plan),
    path("migrations/<str:mid>/plan/approve", views.plan_approve),
    path("migrations/<str:mid>/people", views.people),
    path("migrations/<str:mid>/ledger", views.ledger),
    path("migrations/<str:mid>/ledger/decide", views.ledger_decide),
    path("migrations/<str:mid>/ledger/accept-expected", views.ledger_accept_expected),
    path("migrations/<str:mid>/ledger.csv", views.ledger_csv),
    path("migrations/<str:mid>/report", views.report),
    path("migrations/<str:mid>/report.html", views.report_html),
    path("migrations/<str:mid>/reports/<int:version>.html", views.report_html),
    path("migrations/<str:mid>/signoff", views.signoff),
]
