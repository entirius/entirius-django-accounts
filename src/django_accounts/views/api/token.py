# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import json
import logging

from django.views.decorators.csrf import csrf_exempt
from django_utils.api.decorators import (
    api_view,
    authenticate,
    require_authentication,
    require_http_method,
    save_ip_and_country,
)
from django_utils.api.exceptions import BadRequest, Forbidden
from django_utils.api.responses import Response
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
    TokenVerifySerializer,
)
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from django_accounts.models import Customer
from django_accounts.services.login import check_customer_login
from django_accounts.utils.api_keys import access_installed
from django_accounts.utils.decorators import channel_view, require_native_auth
from django_accounts.utils.throttling import LoginIPThrottle, throttle, throttled_response

logger = logging.getLogger(__name__)


def _json_object(request) -> dict:
    try:
        data = json.loads(request.body)
    except ValueError as e:
        raise BadRequest(message="Invalid JSON") from e
    if not isinstance(data, dict):
        raise BadRequest(message="JSON object expected")
    return data


def _login_guard():
    """access' failed-login guard (``django_access.services.login_guard``); None without access — no limit."""
    if not access_installed():
        return None
    from django_access.services import login_guard

    return login_guard


def _obtain_pair(request, data: dict) -> TokenObtainPairSerializer:
    """The checked token pair; with access, a blocked login raises ``Throttled`` before the password is checked."""
    username, guard = str(data.get("email") or "").strip(), _login_guard()
    if guard:
        guard.refuse_when_blocked(request, username)
    serializer = TokenObtainPairSerializer(data=dict(username=data.get("email"), password=data.get("password")))
    try:
        serializer.is_valid(raise_exception=True)
    except AuthenticationFailed as e:
        logger.exception(e)
        if guard:
            guard.record_failure(request, username)
        raise Forbidden(message="Incorrect username or password", status=e.get_full_details()["code"])
    except Exception as e:
        logger.exception(e)
        raise Forbidden(message="Got undefined error")
    if guard:
        guard.clear(request, username)
    return serializer


@api_view
@require_native_auth
@channel_view
@csrf_exempt
@require_http_method("POST")
@throttle(LoginIPThrottle)
@save_ip_and_country
def token_create(request, *args, **kwargs):
    try:
        serializer = _obtain_pair(request, _json_object(request))
    except Throttled as exc:
        return throttled_response(request, exc.wait, str(exc.detail))

    customer = getattr(serializer.user, "customer", None)
    if customer is None:  # valid login without a Customer profile (e.g. a staff-only account)
        raise Forbidden(message="Account has no customer profile.", status="user_not_customer")
    check_customer_login(kwargs["channel"], customer)

    tokens = serializer.validated_data
    uid = customer.uid
    request.customer = customer
    res_body = dict(customer_id=uid, **tokens)
    return Response(res_body, status="CREATED", message="token created successfully")


def _token_customer(access: str) -> Customer:
    """The customer an access token belongs to; Forbidden when its user is gone, inactive or not a customer."""
    authentication = JWTAuthentication()
    try:
        return authentication.get_user(authentication.get_validated_token(access)).customer
    except (AuthenticationFailed, Customer.DoesNotExist) as e:
        raise Forbidden(message="Token has no active customer") from e


@api_view
@channel_view
@csrf_exempt
@require_http_method("POST")
@save_ip_and_country
def token_refresh(request, *args, **kwargs):
    data = _json_object(request)

    serializer_data = dict(refresh=data.get("refresh"))
    serializer = TokenRefreshSerializer(data=serializer_data)
    try:
        is_valid = serializer.is_valid(raise_exception=False)
    except Exception as e:
        raise Forbidden(message=str(e))
    if not is_valid:
        raise Forbidden(message="Refresh token is missing or invalid")
    tokens = serializer.validated_data
    customer = _token_customer(tokens["access"])
    check_customer_login(kwargs["channel"], customer)
    uid = customer.uid
    request.customer = customer
    res_body = dict(customer_id=uid, **tokens)
    return Response(res_body)


@csrf_exempt
@api_view
@authenticate
@require_authentication
@require_http_method("POST")
def token_blacklist(request, *args, **kwargs):
    data = _json_object(request)
    refresh_token = data.get("refresh")
    try:
        token = RefreshToken(refresh_token)
        token.blacklist()
        return Response(data={}, message="Refresh token blacklisted", status="BLACKLISTED")
    except TokenError as e:
        return Response(data={}, message=str(e), status="BLACKLISTED")


@api_view
@csrf_exempt
@require_http_method("POST")
def token_validate(request, *args, **kwargs):
    data = _json_object(request)
    try:
        # This rises exceptions if token is invalid
        token_obj = AccessToken(data.get("access"))
        serializer_data = dict(token=data.get("access"))
        serializer = TokenVerifySerializer(data=serializer_data)
        is_valid = serializer.is_valid()
        reason = serializer.errors
    except Exception as e:
        is_valid = False
        reason = {"access": str(e)}
    result = dict(is_valid=is_valid, reason=reason)
    return Response(result, status="VALIDATED", message="token validated successfully")
