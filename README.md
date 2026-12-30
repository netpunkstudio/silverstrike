# SilverStrike
[![Actions Status](https://github.com/agstrike/silverstrike/workflows/Test%20and%20Lint/badge.svg)](https://github.com/agstrike/silverstrike/actions)
[![codecov](https://codecov.io/gh/agstrike/silverstrike/branch/master/graph/badge.svg)](https://codecov.io/gh/agstrike/silverstrike)

Webapp based on Django to manage personal finances


> [!NOTE]  
> Current status: I've moved on to managing my finances using a simplified workflow and am no longer actively using or developing Silverstrike.
> 
> I will continue keeping it compatible to current or at least LTS releases of django but won't be adding any features.
> I'll be accepting merge requests and if somebody wants to continue working on it I'm open to transfering the project over eventually.


## Get SilverStrike running on your machine

The easiest way to deploy SilverStrike is to clone this repository and use the provided docker-compose file. Check out you own branch so you can persist your configuration. 
You need to set a SECRET_KEY and should update the domain names and then you can start it up. 
You can generate yourself a random secrety key by running `python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())'`

After starting the container, you should create yourself a user account
`docker-compose exec -it ags python manage.py createsuperuser`

To update SilverStrike simply fetch the changes from GitHub and rebuild your container.

By default sqlite is used which should be enough for a local installation. If you'd rather use postgresdb or mariadb you can uncomment the relevant parts in the docker-compose.

In the deploy directory you can find a couple of files:
- **nginx.conf** minimal nginx configuration for a reverse proxy setup
- **local_settings.py** Use this file to override any of the settings found in `settings.py`
- **demo_middleware.py** If you want to use some kind of external authentication you could use this as a starting point

## Log in with Authelia

SilverStrike can use [Authelia](https://www.authelia.com) as an OpenID Connect provider. Every user sees and edits the same data, so the members of a household can each use their own Authelia login for the shared accounts. **Everybody you let in has full access to all accounts.**

1. Create a client secret. Authelia gets the digest, SilverStrike the plaintext:
   `docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 --variant sha512 --random --random.length 72 --random.charset rfc3986`
2. Add a client to the Authelia configuration. The `deny` default makes sure that only the listed users get in:

   ```yaml
   identity_providers:
     oidc:
       authorization_policies:
         silverstrike:
           default_policy: 'deny'
           rules:
             - policy: 'one_factor' # or two_factor
               subject:
                 - 'user:alice'
                 - 'user:bob'
       clients:
         - client_id: 'silverstrike'
           client_name: 'SilverStrike'
           client_secret: '$pbkdf2-sha512$...' # the digest
           authorization_policy: 'silverstrike'
           require_pkce: true
           pkce_challenge_method: 'S256'
           redirect_uris:
             - 'https://silverstrike.example.com/auth/oidc/authelia/login/callback/'
           scopes: ['openid', 'profile', 'email', 'groups']
           token_endpoint_auth_method: 'client_secret_basic'
   ```
3. Set `AUTHELIA_URL`, `AUTHELIA_CLIENT_ID` and `AUTHELIA_CLIENT_SECRET` in the docker-compose file. `CSRF_TRUSTED_ORIGIN` has to be the public `https://` address. The container must be able to reach `AUTHELIA_URL`.
4. Optionally set `AUTHELIA_ALLOWED_GROUPS` to also have SilverStrike check the Authelia groups at every login.

The first login creates a SilverStrike user. If you already have a user with the same name or email address, log in with its password once and choose *Link Authelia* on the profile page.

Logging in with a password keeps working, so you can still get in when Authelia is down. Blocking somebody in Authelia does not end their current SilverStrike session or revoke their API key. Deactivate the user in `/admin/` for that.

## Contributing

You can contribute in several ways. If you know how to code or are a designer, you are welcome to contribute using pull requests.  
If you speak languages other than english, you are welcome to help translate SilverStrike.

If nothing of the above suits you, you can still contribute by opening issues about defects and things that could be improved or request entirely new features that you think would help others.

More information can be found [here](https://github.com/agstrike/silverstrike/blob/master/CONTRIBUTING.md).
