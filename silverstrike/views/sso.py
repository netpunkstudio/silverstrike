from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.helpers import render_authentication_error
from allauth.socialaccount.providers.openid_connect import views

from requests import RequestException


def login(request, provider_id):
    """allauth doesn't handle an unreachable provider when starting the login."""
    try:
        return views.login(request, provider_id)
    except RequestException as e:
        provider = get_adapter().get_provider(request, provider_id)
        return render_authentication_error(request, provider, exception=e)
