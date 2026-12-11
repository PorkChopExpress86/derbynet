from django.urls import path

from ui.replay import views

urlpatterns = [
    path("livestream/whep", views.whep, name="livestream-whep"),
    path(
        "livestream/whep/<str:session>",
        views.whep_session,
        name="livestream-session",
    ),
    path("livestream/auth", views.livestream_auth, name="livestream-auth"),
]
