from django.urls import path

from signups.bots import bot_callback

from . import automation, messaging, outreach
from . import console as views

urlpatterns = [
    path("", views.projects, name="projects"),
    path("projects.csv", views.export_csv, name="export_csv"),
    path("projects/<int:pk>/", views.project, name="project"),
    path("projects/<int:pk>/contributors/", views.contributors, name="contributors"),
    path("projects/<int:pk>/contributors/<int:uid>/", views.contributors, name="contributor"),
    path(
        "projects/<int:pk>/contributors/<int:uid>/check/",
        views.check_contributor,
        name="check_contributor",
    ),
    path("projects/<int:pk>/bookmark/", views.bookmark, name="bookmark"),
    path("projects/<int:pk>/links/", views.add_link, name="add_link"),
    path("reviews/", views.reviews, name="reviews"),
    path("reviews/<int:pk>/", views.review, name="review"),
    path("sync/", views.jobs, name="jobs"),
    path("settings/", automation.workspace, name="settings"),
    path("messages/", messaging.inbox, name="inbox"),
    path("messages/start/", outreach.start, name="start"),
    path("messages/community/<int:pk>/<int:link_id>/", outreach.community, name="community_contact"),
    path("messages/log/", outreach.log, name="contact_log"),
    path("messages/<int:pk>/result/", outreach.result, name="contact_result"),
    path("messages/<int:pk>/", messaging.compose_view, name="compose"),
    path("messages/cancel/<int:pk>/", messaging.cancel, name="cancel_message"),
    path("messages/templates/", messaging.templates, name="templates"),
    path("messages/accounts/", messaging.accounts, name="accounts"),
    path("integrations/bot/<int:pk>/", bot_callback, name="bot_callback"),
    path("sync/plans/", automation.plans, name="plans"),
    path("sync/plans/new/", automation.edit_plan, name="new_plan"),
    path("sync/plans/<int:pk>/", automation.edit_plan, name="edit_plan"),
    path("sync/plans/<int:pk>/action/", automation.plan_action, name="plan_action"),
    path("reviews/rules/", automation.rules, name="rules"),
    path("campaigns/", views.campaigns, name="campaigns"),
    path("campaigns/<int:pk>/", views.campaign, name="campaign"),
    path("registrations/<int:pk>/invite/", views.send_invite, name="invite"),
    path("registrations/<int:pk>/confirm/", views.confirm_social, name="confirm_social"),
    path("registrations/<int:pk>/reveal/", views.reveal_social, name="reveal_social"),
]
