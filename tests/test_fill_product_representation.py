# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import sys
import types
from types import SimpleNamespace

import pytest

from django_accounts.models import Channel, ProductRepresentation
from django_accounts.workers.fill_accounts_product_representation import fill_accounts_product_representation_from_pim

PIM_PRODUCTS = {"shop-a": ["SKU-A1", "SKU-A2"], "shop-b": ["SKU-B1"]}


class _FakeQuerySet(list):
    def values_list(self, field, flat=False):
        return [getattr(item, field) for item in self]


class _FakeManager:
    def __init__(self, items_for):
        self._items_for = items_for

    def all(self):
        return _FakeQuerySet(self._items_for(None))

    def filter(self, **kwargs):
        return _FakeQuerySet(self._items_for(kwargs.get("shop__idx")))


def _shops(_):
    return [SimpleNamespace(idx=idx) for idx in PIM_PRODUCTS]


def _products(shop_idx):
    return [SimpleNamespace(sku=sku, name_t9n_json={"en": sku}) for sku in PIM_PRODUCTS[shop_idx]]


@pytest.fixture
def fake_pim(monkeypatch):
    models = types.ModuleType("django_pim.models")
    models.Shop = SimpleNamespace(objects=_FakeManager(_shops))
    models.Product = SimpleNamespace(objects=_FakeManager(_products))
    models.ConfigurableLink = models.RealProduct = object
    package = types.ModuleType("django_pim")
    package.models = models
    monkeypatch.setitem(sys.modules, "django_pim", package)
    monkeypatch.setitem(sys.modules, "django_pim.models", models)


@pytest.mark.django_db
def test_every_shop_gets_only_its_own_products(fake_pim, language):
    for idx in PIM_PRODUCTS:
        Channel.objects.create(idx=idx, label=idx, language=language)

    fill_accounts_product_representation_from_pim(pim_shop_idx=None)

    for idx, skus in PIM_PRODUCTS.items():
        stored = ProductRepresentation.objects.filter(channel__idx=idx).values_list("sku", flat=True)
        assert sorted(stored) == sorted(skus)
