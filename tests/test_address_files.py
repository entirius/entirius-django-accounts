# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Address files (customer/<uid>/addresses/files/) are served to their owner."""

import pytest
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from rest_framework_simplejwt.tokens import RefreshToken

from django_accounts import settings as accounts_settings
from django_accounts.models import AddressFile, Customer

User = get_user_model()


def _url(customer, address, file):
    base = f"/{accounts_settings.PUBLIC_BASE_URL}/accounts/v1/{customer.source_channel.idx}"
    return f"{base}/customer/{customer.uid}/addresses/files/?id={address.pk}&file_id={file.pk}"


def _bearer(user):
    return f"Bearer {RefreshToken.for_user(user).access_token}"


@pytest.fixture(autouse=True)
def _jwt_auth(settings):
    settings.AUTHENTICATION_BACKENDS = ["django_accounts.backends.JWTAccessBackend"]


@pytest.fixture
def address_file(address):
    file = AddressFile(address=address, customer=address.customer)
    file.upload.save("invoice.pdf", ContentFile(b"%PDF-1.4 test"), save=False)
    file.save()
    yield file
    file.upload.delete(save=False)


@pytest.fixture
def other_customer(channel):
    user = User.objects.create_user(username="other@example.com", email="other@example.com", password="Other-Pass-11")
    return Customer.objects.create(user=user, source_channel=channel)


@pytest.mark.django_db
class TestAddressFileDownload:
    def test_without_token_returns_401(self, api_client, customer, address, address_file):
        response = api_client.get(_url(customer, address, address_file))

        assert response.status_code == 401

    def test_other_customer_gets_403(self, api_client, customer, other_customer, address, address_file):
        api_client.credentials(HTTP_AUTHORIZATION=_bearer(other_customer.user))

        response = api_client.get(_url(customer, address, address_file))

        assert response.status_code == 403

    def test_owner_downloads_the_file(self, api_client, customer, address, address_file):
        api_client.credentials(HTTP_AUTHORIZATION=_bearer(customer.user))

        response = api_client.get(_url(customer, address, address_file))

        assert response.status_code == 200
        assert response.content == b"%PDF-1.4 test"
