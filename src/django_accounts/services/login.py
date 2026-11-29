# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Who may sign in: the account checks of the password login, shared with the social login."""

import logging

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.db import transaction
from django_utils.api.exceptions import Forbidden

from django_accounts import settings
from django_accounts.models import Channel, Customer
from django_accounts.services.accounts_service import random_password

logger = logging.getLogger(__name__)

User = get_user_model()


def check_if_active(customer: Customer) -> None:
    if settings.IS_ACTIVE_REQUIRED and not customer.is_active:
        w = "User is not active."
        logger.debug(w)
        raise Forbidden(message=w, status="user_not_active")


def check_if_verified(customer: Customer) -> None:
    if settings.IS_VERIFY_REQUIRED and not customer.is_verified:
        w = "User is not verified."
        logger.debug(w)
        raise Forbidden(message=w, status="user_not_verified")


def check_channel_acl(channel: Channel, customer: Customer) -> None:
    if channel in customer.blacklist_channels.all():
        w = "User is not allowed to login to this channel."
        logger.debug(w)
        raise Forbidden(message=w, status="user_not_allowed_in_channel")


def check_customer_login(channel: Channel, customer: Customer, customer_flags: bool = True) -> None:
    """Raise ``Forbidden`` when the customer may not sign in to the channel.

    Always the channel blacklist; with ``customer_flags`` also ``Customer.is_active`` / ``is_verified`` (the
    ``IS_ACTIVE_REQUIRED`` / ``IS_VERIFY_REQUIRED`` settings). The social login passes ``False``: a customer it
    creates is stored inactive and unverified, so the flags would refuse every returning social customer.
    """
    check_channel_acl(channel, customer)
    if customer_flags:
        check_if_active(customer)
        check_if_verified(customer)


def _check_existing_account(email: str, channel: Channel) -> None:
    """An existing account signs in socially only with an active Django user and a channel it is not barred from."""
    user = User.objects.filter(email=email).first()
    if user is None:
        return
    if not user.is_active:
        raise Forbidden(message="User is not active.", status="user_not_active")
    customer = Customer.objects.filter(user=user).first()
    if customer is not None:
        check_customer_login(channel, customer, customer_flags=False)


@transaction.atomic
def social_login_customer(email: str | None, channel: Channel) -> Customer:
    """The customer the provider's e-mail signs in; a new one is created as before, an existing one is checked.

    Raises ``Forbidden`` (``status`` = the refusal code) when the profile has no e-mail or the account may not sign in.
    """
    if not email:
        raise Forbidden(message="The provider returned no e-mail address.", status="email_missing")
    _check_existing_account(email, channel)
    user, is_created_user = User.objects.update_or_create(email=email, defaults={"username": email})
    EmailAddress.objects.update_or_create(user=user, email=email)
    customer, _ = Customer.objects.update_or_create(user=user)
    if is_created_user:
        user.set_password(random_password())
        user.save()
    return customer
