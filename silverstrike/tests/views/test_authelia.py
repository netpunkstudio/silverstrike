from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

import jwt

import requests

from silverstrike.authelia import get_providers
from silverstrike.models import Account

URL = 'https://auth.example.com'
ENV = {'AUTHELIA_URL': URL + '/', 'AUTHELIA_CLIENT_ID': 'silverstrike', 'AUTHELIA_CLIENT_SECRET': 'secret'}
LOGIN = '/auth/oidc/authelia/login/'
User = get_user_model()


class FakeAuthelia:
    """Answers the requests which allauth sends to Authelia."""

    def __init__(self, username, email=None, groups=()):
        self.userinfo = {'sub': 'uuid-of-' + username, 'preferred_username': username, 'name': username.title(),
                         'groups': list(groups)}
        if email:
            self.userinfo.update(email=email, email_verified=True)
        self.token_request = None

    def request(self, session, method, url, **kwargs):
        path = urlsplit(url).path
        if path == '/.well-known/openid-configuration':
            data = {'issuer': URL, 'authorization_endpoint': URL + '/authorize', 'token_endpoint': URL + '/token',
                    'userinfo_endpoint': URL + '/userinfo', 'jwks_uri': URL + '/jwks'}
        elif path == '/token':
            self.token_request = kwargs
            claims = {'iss': URL, 'aud': 'silverstrike', 'sub': self.userinfo['sub'], 'iat': 1, 'exp': 9999999999}
            data = {'access_token': 'token', 'token_type': 'bearer', 'expires_in': 3600,
                    'id_token': jwt.encode(claims, 'k' * 32, algorithm='HS256')}
        elif path == '/userinfo':
            data = self.userinfo
        else:
            raise AssertionError('unexpected request to ' + url)
        response = requests.Response()
        response.status_code = 200
        response.headers['content-type'] = 'application/json'
        response.json = lambda: data
        return response


class ProviderSettingsTests(SimpleTestCase):
    def test_disabled_without_environment(self):
        self.assertEqual(get_providers({}), {})

    def test_incomplete_environment(self):
        with self.assertRaisesMessage(ImproperlyConfigured, 'AUTHELIA_CLIENT_ID, AUTHELIA_CLIENT_SECRET'):
            get_providers({'AUTHELIA_URL': URL})
        with self.assertRaises(ImproperlyConfigured):
            get_providers({'AUTHELIA_ALLOWED_GROUPS': 'household'})

    def test_groups(self):
        app = get_providers(dict(ENV, AUTHELIA_ALLOWED_GROUPS='a, b,'))['openid_connect']['APPS'][0]
        self.assertEqual(app['settings']['allowed_groups'], ['a', 'b'])
        self.assertIn('groups', app['settings']['scope'])


@override_settings(SOCIALACCOUNT_PROVIDERS={})
class AutheliaDisabledTests(TestCase):
    def test_nothing_is_offered(self):
        self.assertNotContains(self.client.get(reverse('account_login')), 'Authelia')
        self.client.force_login(User.objects.create_user('alice'))
        self.assertNotContains(self.client.get(reverse('profile')), 'Single sign-on')
        self.assertEqual(self.client.post(LOGIN).status_code, 404)


@override_settings(SOCIALACCOUNT_PROVIDERS=get_providers(ENV),
                   ACCOUNT_ADAPTER='silverstrike.signupadapter.SignupDisabledAdapter')
class AutheliaLoginTests(TestCase):
    def sso(self, authelia, client=None, query='', callback=None):
        client = client or self.client
        with mock.patch('requests.Session.request', autospec=True, side_effect=authelia.request):
            response = client.post(LOGIN + query)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(URL + '/authorize?'), response.url)
            self.authorize = parse_qs(urlsplit(response.url).query)
            data = dict(callback or {'code': 'code'}, state=self.authorize['state'][0])
            return client.get(LOGIN + 'callback/', data)

    def assertAnonymous(self, client=None):
        self.assertNotIn('_auth_user_id', (client or self.client).session)

    def test_spouses_share_the_accounts(self):
        Account.objects.create(name='joint account')
        for name in ('alice', 'bob'):
            client = self.client_class()
            response = self.sso(FakeAuthelia(name, name + '@example.com'), client)
            self.assertRedirects(response, reverse('index'))
            self.assertContains(client.get(reverse('accounts')), 'joint account')
        self.assertEqual(set(User.objects.values_list('username', flat=True)), {'alice', 'bob'})
        self.assertFalse(User.objects.filter(is_staff=True).exists())

    def test_second_login_reuses_the_user(self):
        authelia = FakeAuthelia('alice', 'alice@example.com')
        self.sso(authelia)
        authelia.userinfo.update(preferred_username='renamed', email='new@example.com')
        self.sso(authelia, self.client_class())
        self.assertEqual(User.objects.get().username, 'alice')

    def test_authorization_request(self):
        authelia = FakeAuthelia('alice')
        with override_settings(ACCOUNT_DEFAULT_HTTP_PROTOCOL='https'):
            self.sso(authelia)
        self.assertEqual(self.authorize['redirect_uri'], ['https://testserver/auth/oidc/authelia/login/callback/'])
        self.assertEqual(self.authorize['code_challenge_method'], ['S256'])
        self.assertEqual(set(self.authorize['scope'][0].split()), {'openid', 'profile', 'email'})
        self.assertTrue(authelia.token_request['data']['code_verifier'])

    def test_login_page_keeps_the_next_url(self):
        response = self.client.get(reverse('account_login'), {'next': '/budgets/'})
        self.assertContains(response, 'Sign in with Authelia')
        self.assertContains(response, LOGIN + '?next=%2Fbudgets%2F')
        response = self.sso(FakeAuthelia('alice'), query='?next=%2Fbudgets%2F')
        self.assertRedirects(response, '/budgets/')

    def test_existing_user_has_to_link_the_account(self):
        for username, email in (('alice', ''), ('admin', 'Alice@example.com')):
            with self.subTest(username=username):
                user = User.objects.create_superuser(username, email, 'password')
                authelia = FakeAuthelia('alice', 'alice@example.com')
                client = self.client_class()
                self.assertContains(self.sso(authelia, client), 'already exists', status_code=403)
                self.assertAnonymous(client)

                self.assertTrue(client.login(username=username, password='password'))
                self.assertContains(client.get(reverse('profile')), 'Link Authelia')
                self.assertRedirects(self.sso(authelia, client, '?process=connect'), reverse('profile'))
                self.assertContains(client.get(reverse('profile')), 'Linked')

                client = self.client_class()
                self.assertRedirects(self.sso(authelia, client), reverse('index'))
                self.assertEqual(client.session['_auth_user_id'], str(user.pk))
                user.refresh_from_db()
                self.assertTrue(user.check_password('password'))
                user.delete()

    def test_allowed_groups_are_checked_on_every_login(self):
        providers = get_providers(dict(ENV, AUTHELIA_ALLOWED_GROUPS='household'))
        with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
            with self.assertLogs('silverstrike.socialadapter', 'WARNING'):
                response = self.sso(FakeAuthelia('guest', groups=['friends']))
            self.assertContains(response, 'not allowed', status_code=403)
            self.assertAnonymous()
            self.assertFalse(User.objects.exists())

            self.assertRedirects(self.sso(FakeAuthelia('alice', groups=['household'])), reverse('index'))
            client = self.client_class()
            with self.assertLogs('silverstrike.socialadapter', 'WARNING'):
                self.assertEqual(self.sso(FakeAuthelia('alice'), client).status_code, 403)
            self.assertAnonymous(client)

    def test_deactivated_user_can_not_log_in(self):
        authelia = FakeAuthelia('alice')
        self.sso(authelia)
        User.objects.update(is_active=False)
        client = self.client_class()
        self.sso(authelia, client)
        self.assertAnonymous(client)

    def test_errors_from_authelia(self):
        for error, text in (('access_denied', 'cancelled'), ('server_error', 'sign-on failed')):
            with self.subTest(error=error), self.assertLogs('silverstrike.socialadapter', 'WARNING'):
                response = self.sso(FakeAuthelia('alice'), callback={'error': error})
                if response.status_code == 302:
                    response = self.client.get(response.url)
                self.assertContains(response, text, status_code=response.status_code)
                self.assertAnonymous()

    def test_unreachable_authelia(self):
        with mock.patch('requests.Session.request', side_effect=requests.ConnectionError), \
                self.assertLogs('silverstrike.socialadapter', 'WARNING'):
            response = self.client.post(LOGIN)
        self.assertContains(response, 'sign-on failed', status_code=response.status_code)

    def test_regular_signup_stays_closed(self):
        self.client.post(reverse('account_signup'), {
            'username': 'mallory', 'password1': 'aVeryLong1Pass', 'password2': 'aVeryLong1Pass'})
        self.assertFalse(User.objects.exists())
