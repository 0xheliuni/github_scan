from django.urls import path

from . import console as views

urlpatterns = [
    path("", views.projects, name="projects"),
    path("projects.csv", views.export_csv, name="export_csv"),
    path("projects/<int:pk>/", views.project, name="project"),
    path("projects/<int:pk>/bookmark/", views.bookmark, name="bookmark"),
    path("projects/<int:pk>/links/", views.add_link, name="add_link"),
    path("reviews/", views.reviews, name="reviews"),
    path("reviews/<int:pk>/", views.review, name="review"),
    path("sync/", views.jobs, name="jobs"),
    path("campaigns/", views.campaigns, name="campaigns"),
    path("campaigns/<int:pk>/", views.campaign, name="campaign"),
    path("registrations/<int:pk>/invite/", views.send_invite, name="invite"),
    path("registrations/<int:pk>/confirm/", views.confirm_social, name="confirm_social"),
    path("registrations/<int:pk>/reveal/", views.reveal_social, name="reveal_social"),
]
