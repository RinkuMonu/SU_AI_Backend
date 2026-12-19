import pytest
from unittest.mock import patch, AsyncMock
from httpx import AsyncClient, ASGITransport
from datetime import datetime, timezone

from app.main import app
from app.core.database import connect_to_mongo, get_database, close_mongo_connection
from app.core.security import create_access_token
from app.services.cashfree_service import CashfreeService

def test_cashfree_return_url_uses_generated_subscription_id(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "CASHFREE_ENV", "TEST")
    subscription_id = "SUB_2CBCBB0D9D73"

    return_url = CashfreeService._build_return_url(
        "http://localhost:3000/payment/success?order_id={subscription_id}&sub_id={link_id}",
        subscription_id,
    )

    assert return_url == (
        "http://localhost:3000/payment/success"
        f"?order_id={subscription_id}&sub_id={subscription_id}"
    )
    assert "{" not in return_url

@pytest.fixture(autouse=True)
async def setup_test_user():
    connect_to_mongo()
    db = get_database()
    user = await db["users"].find_one({"email": "subscriber@example.com"})
    if not user:
        insert_res = await db["users"].insert_one({
            "name": "Cashfree Subscriber",
            "email": "subscriber@example.com",
            "phone_number": "9876543210",
            "role": "user",
            "current_plan": "FREE",
            "plan_id": "FREE",
            "created_at": datetime.now(timezone.utc)
        })
        user_id = str(insert_res.inserted_id)
    else:
        user_id = str(user["_id"])

    # Clean up any leftover test data for this user
    await db["credit_transactions"].delete_many({"user_id": user_id})
    await db["subscription_history"].delete_many({"user_id": user_id})
    await db["subscriptions"].delete_many({"user_id": user_id})
    await db["payment_subscriptions"].delete_many({"user_id": user_id})
    await db["payment_transactions"].delete_many({"user_id": user_id})

    token = create_access_token(user_id)
    yield {"user_id": user_id, "token": token, "db": db}

@pytest.mark.asyncio
async def test_create_and_verify_cashfree_subscription(setup_test_user):
    user_info = setup_test_user
    token = user_info["token"]
    headers = {"Authorization": f"Bearer {token}"}
    db = user_info["db"]

    # 1. Test POST /api/v1/payments/subscription/create
    mock_cf_res = {
        "success": True,
        "subscription_id": "SUB_TEST12345678",
        "order_id": "SUB_TEST12345678",
        "cf_subscription_id": "CF_SUB_888999",
        "subscription_session_id": "sub_session_mock_123",
        "payment_url": "https://payments-test.cashfree.com/subs-checkout/checkout/mock_token",
        "status": "INITIALIZED",
        "auth_amount": 799.0,
        "recurring_amount": 799.0,
        "amount": 799.0,
        "plan_id": "STARTER",
        "plan_name": "Starter Plan",
        "billing_cycle": "monthly",
        "currency": "INR"
    }

    with patch("app.services.cashfree_service.CashfreeService.create_subscription", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_cf_res

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            res = await ac.post(
                "/api/v1/payments/subscription/create",
                json={
                    "plan_id": "STARTER",
                    "billing_cycle": "monthly",
                    "customer_phone": "9876543210"
                },
                headers=headers
            )
            assert res.status_code == 200
            data = res.json()
            assert data["success"] is True
            assert data["subscription_id"] == "SUB_TEST12345678"
            assert data["payment_url"] == "https://payments-test.cashfree.com/subs-checkout/checkout/mock_token"
            assert data["auth_amount"] == 799.0
            assert data["recurring_amount"] == 799.0

    # 2. Test GET /api/v1/payments/subscription/status/{subscription_id}
    mock_status_res = {
        "subscription_id": "SUB_TEST12345678",
        "order_id": "SUB_TEST12345678",
        "cf_subscription_id": "CF_SUB_888999",
        "status": "ACTIVE",
        "auth_amount": 799.0,
        "recurring_amount": 799.0,
        "amount": 799.0,
        "plan_id": "STARTER",
        "plan_name": "Starter Plan",
        "billing_cycle": "monthly",
        "customer_email": "subscriber@example.com",
        "auth_status": "SUCCESS",
        "next_schedule_date": "2026-11-30",
        "verified": True,
        "message": "Subscription is active"
    }

    with patch("app.services.cashfree_service.CashfreeService.get_subscription_status", new_callable=AsyncMock) as mock_status:
        mock_status.return_value = mock_status_res

        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            res = await ac.get(
                "/api/v1/payments/subscription/status/SUB_TEST12345678",
                headers=headers
            )
            assert res.status_code == 200
            data = res.json()
            assert data["subscription_id"] == "SUB_TEST12345678"
            assert data["status"] == "ACTIVE"
            assert data["verified"] is True
            assert data["recurring_amount"] == 799.0

    # 3. Test POST /api/v1/payments/subscription/verify
    with patch("app.services.cashfree_service.CashfreeService.get_subscription_status", new_callable=AsyncMock) as mock_verify:
        mock_verify.return_value = mock_status_res

        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            res = await ac.post(
                "/api/v1/payments/subscription/verify",
                json={"subscription_id": "SUB_TEST12345678"},
                headers=headers
            )
            assert res.status_code == 200
            data = res.json()
            assert data["verified"] is True
            assert data["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_cashfree_status_changed_webhook_activates_plan_once(setup_test_user):
    user_info = setup_test_user
    db = user_info["db"]
    user_id = user_info["user_id"]
    subscription_id = f"SUB_WEBHOOK_{user_id[-8:]}"

    await db["credit_transactions"].delete_many({"user_id": user_id})
    await db["subscriptions"].delete_many({"user_id": user_id})
    await db["payment_subscriptions"].delete_many({"user_id": user_id})
    await db["payment_transactions"].delete_many({"user_id": user_id})

    await db["payment_subscriptions"].insert_one({
        "user_id": user_id,
        "subscription_id": subscription_id,
        "cf_subscription_id": "CF_SUB_WEBHOOK",
        "plan_id": "STARTER",
        "billing_cycle": "monthly",
        "auth_amount": 942.82,
        "recurring_amount": 942.82,
        "status": "INITIALIZED",
    })
    await db["payment_transactions"].insert_one({
        "user_id": user_id,
        "subscription_id": subscription_id,
        "order_id": subscription_id,
        "plan_id": "STARTER",
        "status": "pending",
        "amount": 942.82,
    })

    payload = {
        "type": "SUBSCRIPTION_STATUS_CHANGED",
        "data": {
            "subscription_details": {
                "subscription_id": subscription_id,
                "cf_subscription_id": "CF_SUB_WEBHOOK",
                "subscription_status": "ACTIVE",
            },
            "authorization_details": {"authorization_status": "SUCCESS"},
        },
    }

    result = await CashfreeService.process_webhook(db, payload)
    assert result["success"] is True

    sub = await db["subscriptions"].find_one({"user_id": user_id})
    assert sub["plan_id"] == "STARTER"
    assert sub["credits_remaining"] == 350
    tx_count = await db["credit_transactions"].count_documents({
        "user_id": user_id,
        "reference_id": subscription_id,
    })
    assert tx_count == 2

    await CashfreeService.process_webhook(db, payload)
    sub_after_retry = await db["subscriptions"].find_one({"user_id": user_id})
    assert sub_after_retry["credits_remaining"] == 350
    assert await db["credit_transactions"].count_documents({
        "user_id": user_id,
        "reference_id": subscription_id,
    }) == 2


@pytest.mark.asyncio
async def test_cashfree_payment_link_creation_webhook_and_callback(setup_test_user, monkeypatch):
    import hmac
    import hashlib
    import base64
    import json
    import httpx
    from unittest.mock import MagicMock
    from app.core.config import settings

    user_info = setup_test_user
    db = user_info["db"]
    user_id = user_info["user_id"]
    token = user_info["token"]
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setattr(settings, "CASHFREE_APP_ID", "test_app_id")
    monkeypatch.setattr(settings, "CASHFREE_SECRET_KEY", "test_secret_key_123456")
    monkeypatch.setattr(settings, "CASHFREE_ENV", "PROD")

    import uuid
    fake_cf_link_id = f"1996567_{uuid.uuid4().hex[:6]}"
    fake_link_url = "https://payments.cashfree.com/links/Bbbbomluqj1g_AAAAAAAWqB0"

    orig_post = httpx.AsyncClient.post
    orig_get = httpx.AsyncClient.get

    async def fake_post(self, url, json=None, headers=None, **kwargs):
        if "cashfree.com" not in str(url):
            return await orig_post(self, url, json=json, headers=headers, **kwargs)
        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"content-type": "application/json"}
        resp.json.return_value = {
            "cf_link_id": fake_cf_link_id,
            "link_id": json["link_id"],
            "link_status": "ACTIVE",
            "link_url": fake_link_url,
            "link_amount": json["link_amount"],
            "link_currency": "INR",
        }
        resp.text = ""
        return resp

    with patch("httpx.AsyncClient.post", new=fake_post):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            res = await ac.post(
                "/api/v1/payments/subscription/create",
                json={
                    "plan_id": "STARTER",
                    "billing_cycle": "monthly",
                    "customer_phone": "9876543210",
                    "payment_mode": "PAYMENT_LINK",
                },
                headers=headers,
            )
            assert res.status_code == 200
            data = res.json()
            assert data["success"] is True
            assert data["payment_url"] == fake_link_url
            assert data["payment_link"] == fake_link_url
            sub_id = data["subscription_id"]

    # Verify DB saved payment_link flow
    sub_doc = await db["payment_subscriptions"].find_one({"subscription_id": sub_id})
    assert sub_doc is not None
    assert sub_doc["gateway_flow"] == "payment_link"
    assert sub_doc["cf_link_id"] == fake_cf_link_id

    # Simulate PAYMENT_LINK_EVENT webhook with valid HMAC signature
    webhook_payload = {
        "type": "PAYMENT_LINK_EVENT",
        "data": {
            "cf_link_id": fake_cf_link_id,
            "link_id": sub_id,
            "link_status": "PAID",
            "link_amount": "942.82",
            "link_amount_paid": "942.82",
            "order": {
                "order_id": "CFPay_internal_order_999",
                "order_amount": "942.82",
                "transaction_id": 1021206,
                "transaction_status": "SUCCESS",
            },
        },
    }
    raw_body = json.dumps(webhook_payload).encode("utf-8")
    ts = "1700000000"
    sig = base64.b64encode(
        hmac.new(b"test_secret_key_123456", ts.encode("utf-8") + raw_body, hashlib.sha256).digest()
    ).decode("utf-8")

    async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
        wh_res = await ac.post(
            "/api/v1/payments/cashfree/webhook",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "x-webhook-timestamp": ts,
                "x-webhook-signature": sig,
            },
        )
        assert wh_res.status_code == 200
        assert wh_res.json()["success"] is True

    updated_sub_doc = await db["payment_subscriptions"].find_one({"subscription_id": sub_id})
    assert updated_sub_doc["status"] == "ACTIVE"
    updated_tx = await db["payment_transactions"].find_one({"order_id": sub_id})
    assert updated_tx["status"] == "success"
    user_sub = await db["subscriptions"].find_one({"user_id": user_id})
    assert user_sub["plan_id"] == "STARTER"
    assert user_sub["status"] == "active"

    # Also verify GET /api/v1/payments/cashfree/callback syncs with GET /pg/links/{link_id}
    async def fake_get(self, url, headers=None, **kwargs):
        if "cashfree.com" not in str(url):
            return await orig_get(self, url, headers=headers, **kwargs)
        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"content-type": "application/json"}
        if url.endswith(f"/links/{sub_id}"):
            resp.json.return_value = {"link_id": sub_id, "link_status": "PAID", "cf_link_id": "1996567"}
        elif url.endswith(f"/links/{sub_id}/orders"):
            resp.json.return_value = [{"order_id": "CFPay_internal_order_999", "order_status": "PAID"}]
        else:
            resp.json.return_value = [{"payment_status": "SUCCESS", "payment_group": "upi", "bank_reference": "UTR12345"}]
        return resp

    with patch("httpx.AsyncClient.get", new=fake_get):
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            cb_res = await ac.get(f"/api/v1/payments/cashfree/callback?order_id={sub_id}")
            assert cb_res.status_code == 200
            cb_data = cb_res.json()
            assert cb_data["status"] == "ACTIVE"
            assert cb_data["verified"] is True


@pytest.mark.asyncio
async def test_default_subscription_create_uses_cashfree_subscriptions_not_pg(setup_test_user, monkeypatch):
    import httpx
    from unittest.mock import MagicMock
    from app.core.config import settings

    user_info = setup_test_user
    db = user_info["db"]
    token = user_info["token"]
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setattr(settings, "CASHFREE_APP_ID", "test_app_id")
    monkeypatch.setattr(settings, "CASHFREE_SECRET_KEY", "test_secret_key_123456")
    monkeypatch.setattr(settings, "CASHFREE_ENV", "PROD")
    monkeypatch.setattr(settings, "CASHFREE_FLOW", "SUBSCRIPTION")

    called_urls = []
    orig_post = httpx.AsyncClient.post

    async def fake_post(self, url, json=None, headers=None, **kwargs):
        if "cashfree.com" not in str(url):
            return await orig_post(self, url, json=json, headers=headers, **kwargs)
        called_urls.append(str(url))
        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"content-type": "application/json"}
        resp.json.return_value = {
            "cf_subscription_id": "CF_SUB_PROD_123",
            "subscription_id": json["subscription_id"],
            "subscription_session_id": "sub_session_prod_mock_xyz",
            "subscription_status": "INITIALIZED",
        }
        resp.text = ""
        return resp

    with patch("httpx.AsyncClient.post", new=fake_post):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            res = await ac.post(
                "/api/v1/payments/subscription/create",
                json={"plan_id": "PRO_PLUS", "billing_cycle": "monthly", "customer_phone": "9876543210"},
                headers=headers,
            )
            assert res.status_code == 200
            data = res.json()
            assert data["success"] is True
            assert data["subscription_session_id"] == "sub_session_prod_mock_xyz"
            assert data["payment_url"] == "https://api.cashfree.com/checkout/subscriptions?pt=sub_session_prod_mock_xyz"
            assert "/pg/view/sessions/checkout" not in (data["payment_url"] or "")
            assert any(u.endswith("/subscriptions") for u in called_urls)
            assert not any(u.endswith("/orders") or u.endswith("/links") for u in called_urls)

            sub_doc = await db["payment_subscriptions"].find_one({"subscription_id": data["subscription_id"]})
            assert sub_doc is not None
            assert sub_doc["gateway_flow"] == "subscription"
