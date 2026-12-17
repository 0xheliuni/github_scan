from django.urls import path

from . import views

app_name = "signups"
urlpatterns = [
    path("oauth/callback/", views.callback, name="callback"),
    path("<slug:slug>/", views.join, name="join"),
]
