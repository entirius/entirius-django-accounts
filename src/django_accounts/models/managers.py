# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from typing import TYPE_CHECKING, Optional

from django.core.exceptions import ValidationError
from django.db import models
from django_utils.api.exceptions import BadRequest

if TYPE_CHECKING:
    from django_accounts.models.wishlist import Wishlist


# The answer to a wishlist of another customer (the GET wishlist/ message).
NOT_OWNER_MESSAGE = "Authorize to view customer wishlist"


def _check_owner(record: "Wishlist", customer) -> None:
    """A guest wishlist (no customer) serves whoever holds its uid; a customer's wishlist only that customer."""
    if record.customer_id is not None and (customer is None or record.customer_id != customer.pk):
        raise BadRequest(message=NOT_OWNER_MESSAGE)


class WishlistManager(models.Manager):
    def get_record(
        self, request, customer=None, wishlist_uid=None, channel=None, create_if_no_exists=False
    ) -> Optional["Wishlist"]:
        # No uid and no customer: a new guest wishlist
        if not wishlist_uid and not customer:
            if create_if_no_exists:
                return self.create(customer=customer, channel=channel)
            raise BadRequest(message="You need to specify wishlist_uid or authorize")

        if wishlist_uid:
            return self._usable_by_uid(wishlist_uid, customer)

        record = self.filter(customer=customer, channel=channel).first()
        if create_if_no_exists and not record:
            try:
                record = self.create(customer=customer, channel=channel)
            except:
                raise BadRequest(message="This customer have already wishlist, no this UID")
        return record

    def _by_uid(self, wishlist_uid) -> "Wishlist":
        """The wishlist of the uid, created when new."""
        try:
            record, created = self.get_or_create(uid=wishlist_uid)
        except ValidationError:
            raise BadRequest(message="Incorrect UUID")
        return record

    def _usable_by_uid(self, wishlist_uid, customer) -> "Wishlist":
        """The caller's wishlist of the uid; a guest wishlist used by a customer becomes theirs."""
        record = self._by_uid(wishlist_uid)
        _check_owner(record, customer)
        if customer and record.customer_id is None:
            record = record.add_customer(customer)
        return record

    def guest_wishlist_to_customer(self, request, params):
        customer = request.user.customer if (request.user is not None and request.user.is_customer) else None
        if not customer or not params.uid:
            raise BadRequest(message="You need to provide guest wishlist uid and authorize")
        record_quest = self._by_uid(params.uid)
        _check_owner(record_quest, customer)
        record_logged, created = self.get_or_create(customer=customer, channel=request.channel)
        if record_quest.uid != record_logged.uid:
            record_logged.product.add(*record_quest.product.all())
            record_quest.delete()
        return record_logged
