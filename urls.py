from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView

from silverstrike.views import sso


urlpatterns = [
    path('admin/', admin.site.urls),
    path('auth/oidc/<provider_id>/login/', sso.login),
    path('', include('silverstrike.urls')),
]
