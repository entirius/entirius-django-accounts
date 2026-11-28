# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Social login callback (customer/login/<provider>/callback/): the account checks of the password login."""

import json
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from django.contrib.auth import get_user_model
from django.test import Client

from django_accounts import settings as accounts_settings
from django_accounts.jwt import TokenAccessSocialLogin
from django_accounts.models import Customer
from django_accounts.models.socials import SocialLoginProviders
from django_accounts.views.api import social_login

User = get_user_model()

FRONT_URL = "https://shop.test/social"
NEW_EMAIL = "new-social@example.com"
EXISTING_EMAIL = "testuser@example.com"  # the conftest customer


class _ProviderResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")

    def json(self) -> dict:
        if self._payload is None:
            raise requests.JSONDecodeError("Expecting value", "<html>", 0)
        return self._payload


class _FakeProvider:
    """Stands in for the provider HTTP API: a token for any code, then ``profile`` as the user profile."""

    def __init__(self) -> None:
        self.profile: dict = {}
        self.calls: list[dict] = []
        self.failure: Exception | _ProviderResponse | None = None

    def __call__(self, url: str, **kwargs) -> _ProviderResponse:
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure is not None:
            return self.failure
        is_token_call = "access_token?" in url or url.startswith(social_login.GOOGLE_ADAPTER.access_token_url)
        return _ProviderResponse({"access_token": "provider-token"} if is_token_call else self.profile)


@pytest.fixture
def fake_provider(monkeypatch) -> _FakeProvider:
    fake = _FakeProvider()
    monkeypatch.setattr(social_login.requests, "get", fake)
    monkeypatch.setattr(social_login.requests, "post", fake)
    return fake


def _provider(channel, name: str) -> SocialLoginProviders:
    return SocialLoginProviders.objects.create(
        channel=channel,
        provider=name,
        is_enabled=True,
        client_id="client-id",
        key="client-secret",
        callback_url=f"https://api.test/{name}/callback/",
        front_url={"en": FRONT_URL},
    )


def _callback_url(channel, name: str) -> str:
    return f"/{accounts_settings.PUBLIC_BASE_URL}/accounts/v1/{channel.idx}/customer/login/{name}/callback/"


def _callback(fake_provider, channel, name: str, profile: dict) -> dict[str, list[str]]:
    _provider(channel, name)
    fake_provider.profile = profile
    return _front_query(Client().get(_callback_url(channel, name), {"code": "auth-code", "lang": "en"}))


def _front_query(resp) -> dict[str, list[str]]:
    assert resp.status_code == 302
    location = urlparse(resp["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == FRONT_URL
    return parse_qs(location.query)


def _google_profile(email: str | None = NEW_EMAIL, verified: bool = True) -> dict:
    profile = {"id": "g-1", "verified_email": verified}
    if email is not None:
        profile["email"] = email
    return profile


def _customer_id(query: dict[str, list[str]]) -> str:
    assert "error" not in query
    return TokenAccessSocialLogin.helper.decode(query["access_social"][0])["customer_id"]


@pytest.mark.django_db
class TestSocialLoginSignsIn:
    def test_new_google_customer_is_created(self, fake_provider, channel):
        query = _callback(fake_provider, channel, "google", _google_profile())

        customer = Customer.objects.get(user__email=NEW_EMAIL)
        assert _customer_id(query) == str(customer.uid)

    def test_existing_google_customer_signs_in(self, fake_provider, channel, customer):
        query = _callback(fake_provider, channel, "google", _google_profile(EXISTING_EMAIL))

        assert _customer_id(query) == str(customer.uid)

    def test_new_facebook_customer_is_created(self, fake_provider, channel):
        query = _callback(fake_provider, channel, "facebook", {"id": "f-1", "email": NEW_EMAIL})

        assert _customer_id(query) == str(Customer.objects.get(user__email=NEW_EMAIL).uid)

    def test_existing_facebook_customer_signs_in(self, fake_provider, channel, customer):
        query = _callback(fake_provider, channel, "facebook", {"id": "f-1", "email": EXISTING_EMAIL})

        assert _customer_id(query) == str(customer.uid)

    @pytest.mark.parametrize("name", ["google", "facebook"])
    def test_returning_social_customer_signs_in_again(self, fake_provider, channel, monkeypatch, name):
        # A customer the social login creates is stored inactive and unverified; the flags do not apply here.
        monkeypatch.setattr(accounts_settings, "IS_ACTIVE_REQUIRED", True)
        monkeypatch.setattr(accounts_settings, "IS_VERIFY_REQUIRED", True)
        first = _callback(fake_provider, channel, name, _google_profile())
        customer = Customer.objects.get(user__email=NEW_EMAIL)
        assert (customer.is_active, customer.is_verified) == (False, False)

        again = Client().get(_callback_url(channel, name), {"code": "auth-code", "lang": "en"})

        assert _customer_id(first) == str(customer.uid)
        assert _customer_id(_front_query(again)) == str(customer.uid)

    @pytest.mark.parametrize("name", ["google", "facebook"])
    def test_every_provider_call_has_a_timeout(self, fake_provider, channel, name):
        _callback(fake_provider, channel, name, _google_profile())

        assert len(fake_provider.calls) == 2
        assert all(c["timeout"] == accounts_settings.ACCOUNTS_SOCIAL_LOGIN_TIMEOUT for c in fake_provider.calls)


@pytest.mark.django_db
class TestSocialLoginRefuses:
    @pytest.mark.parametrize("name", ["google", "facebook"])
    def test_inactive_user(self, fake_provider, channel, customer, name):
        User.objects.filter(pk=customer.user_id).update(is_active=False)

        query = _callback(fake_provider, channel, name, _google_profile(EXISTING_EMAIL))

        assert query == {"error": ["user_not_active"]}

    @pytest.mark.parametrize("name", ["google", "facebook"])
    def test_channel_blacklist(self, fake_provider, channel, customer, name):
        customer.blacklist_channels.add(channel)

        query = _callback(fake_provider, channel, name, _google_profile(EXISTING_EMAIL))

        assert query == {"error": ["user_not_allowed_in_channel"]}

    def test_unverified_google_email_creates_nothing(self, fake_provider, channel):
        query = _callback(fake_provider, channel, "google", _google_profile(verified=False))

        assert query == {"error": ["email_not_verified"]}
        assert not User.objects.filter(email=NEW_EMAIL).exists()

    def test_unverified_google_email_of_existing_customer(self, fake_provider, channel, customer):
        query = _callback(fake_provider, channel, "google", _google_profile(EXISTING_EMAIL, verified=False))

        assert query == {"error": ["email_not_verified"]}

    def test_google_profile_without_email(self, fake_provider, channel):
        query = _callback(fake_provider, channel, "google", _google_profile(email=None))

        assert query == {"error": ["email_missing"]}

    def test_facebook_profile_without_email(self, fake_provider, channel):
        query = _callback(fake_provider, channel, "facebook", {"id": "f-1"})

        assert query == {"error": ["email_missing"]}
        assert not Customer.objects.exists()

    @pytest.mark.parametrize("name", ["google", "facebook"])
    @pytest.mark.parametrize(
        "failure",
        [requests.Timeout("timed out"), _ProviderResponse({"error": "invalid_grant"}, 400), _ProviderResponse(None)],
        ids=["timeout", "error-status", "not-json"],
    )
    def test_provider_failure(self, fake_provider, channel, name, failure):
        fake_provider.failure = failure

        query = _callback(fake_provider, channel, name, _google_profile())

        assert query == {"error": ["provider_unavailable"]}
        assert not User.objects.filter(email=NEW_EMAIL).exists()


@pytest.mark.django_db
class TestPasswordLoginKeepsCustomerFlags:
    """The social login skips Customer.is_active / is_verified; the password login and refresh still check them."""

    def _login(self, channel):
        url = f"/{accounts_settings.PUBLIC_BASE_URL}/accounts/v1/{channel.idx}/customer/tokens/"
        body = {"email": EXISTING_EMAIL, "password": "Test1234!"}
        return Client().post(url, data=json.dumps(body), content_type="application/json")

    def test_inactive_customer_is_refused(self, channel, customer, monkeypatch):
        monkeypatch.setattr(accounts_settings, "IS_ACTIVE_REQUIRED", True)
        Customer.objects.filter(pk=customer.pk).update(is_active=False)

        resp = self._login(channel)

        assert resp.status_code == 403
        assert resp.json()["meta"]["status"] == "user_not_active"

    def test_unverified_customer_is_refused(self, channel, customer, monkeypatch):
        monkeypatch.setattr(accounts_settings, "IS_VERIFY_REQUIRED", True)
        Customer.objects.filter(pk=customer.pk).update(is_verified=False)

        resp = self._login(channel)

        assert resp.status_code == 403
        assert resp.json()["meta"]["status"] == "user_not_verified"

    def test_refresh_of_inactive_customer_is_refused(self, channel, customer, monkeypatch):
        monkeypatch.setattr(accounts_settings, "IS_ACTIVE_REQUIRED", True)
        refresh = self._login(channel).json()["data"]["refresh"]
        Customer.objects.filter(pk=customer.pk).update(is_active=False)

        url = f"/{accounts_settings.PUBLIC_BASE_URL}/accounts/v1/{channel.idx}/customer/tokens/refresh/"
        resp = Client().post(url, data=json.dumps({"refresh": refresh}), content_type="application/json")

        assert resp.status_code == 403
        assert resp.json()["meta"]["status"] == "user_not_active"
