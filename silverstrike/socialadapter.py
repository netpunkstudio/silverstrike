import logging

from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Creates a user on the first single sign-on, even if the regular signup is disabled.
    Who may log in is decided by the identity provider and the optional allowed_groups.
    """

    def pre_social_login(self, request, sociallogin):
        # runs on every login, so removing somebody from the group locks them out again
        allowed = sociallogin.provider.app.settings.get('allowed_groups')
        if not allowed:
            return
        groups = (sociallogin.account.get_provider_account().get_user_data() or {}).get('groups') or []
        if not set(allowed).intersection(groups):
            logger.warning('Rejected single sign-on of %s: not in an allowed group', sociallogin.account.uid)
            self._reject(request, _('Your account is not allowed to use SilverStrike.'))

    def is_open_for_signup(self, request, sociallogin):
        # Never link to an existing user automatically: allauth would remove the password of
        # users whose email address isn't verified, e.g. those made with createsuperuser.
        user = sociallogin.user
        same_user = Q(username__iexact=user.username) if user.username else Q()
        if user.email:
            same_user |= Q(email__iexact=user.email) | Q(emailaddress__email__iexact=user.email)
        if same_user and get_user_model().objects.filter(same_user).exists():
            self._reject(request, _(
                'A SilverStrike user with your name or email address already exists. '
                'Log in with its password and link the accounts on the profile page.'))
        return True

    def get_connect_redirect_url(self, request, socialaccount):
        return reverse('profile')

    def on_authentication_error(self, request, provider, error=None, exception=None, extra_context=None):
        logger.warning('Single sign-on failed: %s %r', error, exception)

    def _reject(self, request, message):
        raise ImmediateHttpResponse(
            render(request, 'account/sso_rejected.html', {'message': message}, status=403))
