from django.urls import include, path, re_path

from api.views import spa

urlpatterns = [
    path("api/", include("api.urls")),
    re_path(r"^(?P<path>.*)$", spa),  # the built React app (web/dist); dev uses Vite on :5180
]
