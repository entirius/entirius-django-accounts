# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Wishlist (wishlist/, wishlist/product/?uid=): a customer's wishlist serves its owner only, a guest one its holder."""

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from rest_framework_simplejwt.tokens import RefreshToken

from django_accounts import settings as accounts_settings
from django_accounts.models import Customer, ProductRepresentation, Wishlist, WishlistProduct
from django_accounts.models.managers import NOT_OWNER_MESSAGE

User = get_user_model()

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _jwt_backend(settings):
    # The test settings authenticate with ModelBackend only; the v1 views need the customer JWT backend.
    settings.AUTHENTICATION_BACKENDS = ["django_accounts.backends.JWTAccessBackend"]


@pytest.fixture
def products(channel) -> list[ProductRepresentation]:
    return [ProductRepresentation.objects.create(sku=sku, channel=channel) for sku in ("SKU-1", "SKU-2")]


@pytest.fixture
def other_customer(channel) -> Customer:
    user = User.objects.create_user(username="other@example.com", email="other@example.com", password="Other1234!")
    return Customer.objects.create(user=user, is_active=True, is_verified=True, source_channel=channel)


@pytest.fixture
def other_wishlist(other_customer, channel, products) -> Wishlist:
    wishlist = Wishlist.objects.create(customer=other_customer, channel=channel)
    WishlistProduct.objects.create(wishlist=wishlist, product=products[0], extra={"size": "L"})
    return wishlist


@pytest.fixture
def guest_wishlist(channel, products) -> Wishlist:
    wishlist = Wishlist.objects.create(customer=None, channel=channel)
    WishlistProduct.objects.create(wishlist=wishlist, product=products[0])
    return wishlist


def _client(customer: Customer | None = None) -> Client:
    if customer is None:
        return Client()
    return Client(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(customer.user).access_token}")


def _url(channel, path: str, uid) -> str:
    return f"/{accounts_settings.PUBLIC_BASE_URL}/accounts/v1/{channel.idx}/{path}?uid={uid}"


def _send(method: str, channel, path: str, uid, body: dict | None = None, customer: Customer | None = None):
    send = getattr(_client(customer), method)
    return send(_url(channel, path, uid), data=json.dumps(body or {}), content_type="application/json")


def _post_product(channel, uid, customer=None):
    return _send("post", channel, "wishlist/product/", uid, {"sku": ["SKU-2"]}, customer)


def _delete_product(channel, uid, customer=None):
    return _send("delete", channel, "wishlist/product/", uid, {"sku": ["SKU-1"]}, customer)


def _patch_product(channel, uid, customer=None):
    body = {"products": [{"sku": "SKU-1", "extra": {"size": "XL"}}]}
    return _send("patch", channel, "wishlist/product/", uid, body, customer)


def _merge(channel, uid, customer=None):
    return _send("post", channel, "wishlist/", uid, customer=customer)


def _skus(wishlist: Wishlist) -> set[str]:
    return set(WishlistProduct.objects.filter(wishlist=wishlist).values_list("product__sku", flat=True))


def _assert_refused(resp) -> None:
    assert resp.status_code == 400
    assert resp.json()["meta"]["message"] == NOT_OWNER_MESSAGE


ACTIONS = [_post_product, _delete_product, _patch_product]


class TestOtherCustomersWishlist:
    @pytest.mark.parametrize("action", [*ACTIONS, _merge])
    def test_refused_for_another_customer(self, channel, customer, other_wishlist, action):
        _assert_refused(action(channel, other_wishlist.uid, customer))

        other_wishlist.refresh_from_db()
        assert _skus(other_wishlist) == {"SKU-1"}
        assert WishlistProduct.objects.get(wishlist=other_wishlist).extra == {"size": "L"}
        assert not Wishlist.objects.filter(customer=customer).exists()

    @pytest.mark.parametrize("action", ACTIONS)
    def test_refused_for_a_guest(self, channel, other_wishlist, action):
        _assert_refused(action(channel, other_wishlist.uid))

        assert _skus(other_wishlist) == {"SKU-1"}

    def test_get_is_refused(self, channel, customer, other_wishlist):
        _assert_refused(_client(customer).get(_url(channel, "wishlist/", other_wishlist.uid)))


class TestOwnWishlist:
    def test_owner_adds_changes_and_removes(self, channel, customer, products):
        wishlist = Wishlist.objects.create(customer=customer, channel=channel)
        WishlistProduct.objects.create(wishlist=wishlist, product=products[0])

        assert _post_product(channel, wishlist.uid, customer).status_code == 200
        assert _patch_product(channel, wishlist.uid, customer).status_code == 200
        assert _delete_product(channel, wishlist.uid, customer).status_code == 200

        assert _skus(wishlist) == {"SKU-2"}

    def test_owner_merge_of_own_uid_keeps_the_wishlist(self, channel, customer, products):
        wishlist = Wishlist.objects.create(customer=customer, channel=channel)
        WishlistProduct.objects.create(wishlist=wishlist, product=products[0])

        resp = _merge(channel, wishlist.uid, customer)

        assert resp.status_code == 200
        assert resp.json()["data"]["uid"] == str(wishlist.uid)
        assert _skus(wishlist) == {"SKU-1"}


class TestGuestWishlist:
    def test_holder_adds_changes_and_removes(self, channel, guest_wishlist):
        assert _post_product(channel, guest_wishlist.uid).status_code == 200
        assert _patch_product(channel, guest_wishlist.uid).status_code == 200
        assert _delete_product(channel, guest_wishlist.uid).status_code == 200

        assert _skus(guest_wishlist) == {"SKU-2"}

    def test_customer_using_a_guest_uid_takes_it_over(self, channel, customer, guest_wishlist):
        resp = _post_product(channel, guest_wishlist.uid, customer)

        assert resp.status_code == 200
        guest_wishlist.refresh_from_db()
        assert guest_wishlist.customer == customer
        assert _skus(guest_wishlist) == {"SKU-1", "SKU-2"}

    def test_merge_into_the_callers_wishlist(self, channel, customer, guest_wishlist, products):
        own = Wishlist.objects.create(customer=customer, channel=channel)
        WishlistProduct.objects.create(wishlist=own, product=products[1])

        resp = _merge(channel, guest_wishlist.uid, customer)

        assert resp.status_code == 200
        assert resp.json()["data"]["uid"] == str(own.uid)
        assert _skus(own) == {"SKU-1", "SKU-2"}
        assert not Wishlist.objects.filter(pk=guest_wishlist.pk).exists()
