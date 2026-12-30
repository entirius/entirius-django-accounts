# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""The token endpoints answer 4xx, not 500, for a body or a token they cannot use."""

import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

pytestmark = pytest.mark.django_db


@pytest.fixture
def post(api_client, channel):
    def _post(name: str, body: str):
        url = reverse(name, kwargs={"version": "v1", "channel_idx": channel.idx})
        return api_client.post(url, data=body, content_type="application/json")

    return _post


@pytest.mark.parametrize(
    "body", [{}, {"refresh": None}, {"refresh": ""}, {"refresh": []}, {"refresh": "abc"}, {"refresh": "a.b.c"}]
)
def test_refresh_without_a_usable_token_is_403(post, body):
    assert post("token-refresh", json.dumps(body)).status_code == 403


@pytest.mark.parametrize("name", ["token-create", "token-refresh", "token-validate"])
@pytest.mark.parametrize("body", ["", "{not json", "[]", '"text"', "null"])
def test_body_that_is_not_a_json_object_is_400(post, name, body):
    assert post(name, body).status_code == 400


def test_blacklist_body_that_is_not_a_json_object_is_400(post, api_client, customer, settings):
    settings.AUTHENTICATION_BACKENDS = ["django_accounts.backends.JWTAccessBackend"]
    access = RefreshToken.for_user(customer.user).access_token
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

    assert post("token-blacklist", "{not json").status_code == 400


def test_refresh_for_a_user_without_a_customer_is_403(post):
    user = get_user_model().objects.create_user(username="staff", email="staff@example.com")

    assert post("token-refresh", json.dumps({"refresh": str(RefreshToken.for_user(user))})).status_code == 403


@pytest.mark.parametrize("change", ["deleted", "inactive"])
def test_refresh_for_a_user_that_is_gone_or_inactive_is_403(post, customer, change):
    body = json.dumps({"refresh": str(RefreshToken.for_user(customer.user))})
    if change == "deleted":
        customer.user.delete()
    else:
        get_user_model().objects.filter(pk=customer.user.pk).update(is_active=False)

    assert post("token-refresh", body).status_code == 403


def test_refresh_with_a_good_token_still_works(post, customer):
    response = post("token-refresh", json.dumps({"refresh": str(RefreshToken.for_user(customer.user))}))

    assert response.status_code == 200
    assert response.json()["data"]["customer_id"] == str(customer.uid)
    assert response.json()["data"]["access"]
