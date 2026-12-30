from django.core.exceptions import ImproperlyConfigured

PROVIDER_ID = 'authelia'


def get_providers(environ):
    """
    Build SOCIALACCOUNT_PROVIDERS from the AUTHELIA_* environment variables.

    Imported by the settings module, so this must not import any models.
    """
    names = ('AUTHELIA_URL', 'AUTHELIA_CLIENT_ID', 'AUTHELIA_CLIENT_SECRET')
    values = [environ.get(name, '').strip() for name in names]
    groups = [g.strip() for g in environ.get('AUTHELIA_ALLOWED_GROUPS', '').split(',') if g.strip()]
    if not any(values) and not groups:
        return {}
    missing = [name for name, value in zip(names, values) if not value]
    if missing:
        raise ImproperlyConfigured('Authelia login also needs {}'.format(', '.join(missing)))

    url, client_id, secret = values
    scope = ['openid', 'profile', 'email']
    if groups:
        scope.append('groups')
    return {
        'openid_connect': {
            'APPS': [{
                'provider_id': PROVIDER_ID,
                'name': 'Authelia',
                'client_id': client_id,
                'secret': secret,
                'settings': {
                    'server_url': url.rstrip('/'),
                    'token_auth_method': 'client_secret_basic',
                    'oauth_pkce_enabled': True,
                    'scope': scope,
                    'allowed_groups': groups,
                },
            }],
        },
    }
