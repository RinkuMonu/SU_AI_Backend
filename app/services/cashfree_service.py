import asyncio
import hmac
import hashlib
import base64
import uuid
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional
import httpx
from fastapi import HTTPException
from app.core.config import settings
from app.core.billing_config import PLANS, calculate_plan_gst
from app.services.subscription_service import SubscriptionService
from app.services.credit_service import CreditService

logger = logging.getLogger(__name__)

class CashfreeService:
    @classmethod
    def _build_return_url(cls, return_url: Optional[str], subscription_id: str) -> str:
        url = (return_url or "").strip()
        if not url:
            base_frontend = getattr(settings, "CASHFREE_RETURN_URL", None) or getattr(settings, "FRONTEND_URL", "https://dhandagrow.com")
            base_frontend = str(base_frontend or "https://dhandagrow.com").strip().rstrip("/")
            url = f"{base_frontend}/payment/success?order_id={subscription_id}&sub_id={subscription_id}"
        else:
            url = (
                url.replace("{subscription_id}", subscription_id)
                .replace("{order_id}", subscription_id)
                .replace("{link_id}", subscription_id)
            )
        if str(getattr(settings, "CASHFREE_ENV", "PROD") or "PROD").upper() not in {"SANDBOX", "TEST"} and url.lower().startswith("http://"):
            url = "https://" + url[7:]
        return url

        is_prod = (settings.CASHFREE_ENV or "TEST").upper() == "PROD"

        if "localhost" in url.lower() or "127.0.0.1" in url:
            if url.startswith("https://localhost"):
                url = "http://" + url[len("https://"):]
            elif url.startswith("https://127.0.0.1"):
                url = "http://" + url[len("https://"):]
            elif not url.startswith("http://"):
                url = f"http://{url.lstrip('/')}"
        elif is_prod:
            # Cashfree Subscriptions and Orders APIs strictly mandate HTTPS for all public URLs in production
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            elif not url.startswith("https://"):
                url = f"https://{url.lstrip('/')}"
        else:
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            elif not url.startswith("https://"):
                url = f"https://{url.lstrip('/')}"

        return url

    @classmethod
    def _build_notify_url(cls, notify_url: Optional[str] = None) -> str:
        url = (
            notify_url
            or getattr(settings, "CASHFREE_WEBHOOK_URL", None)
            or f"{(settings.BACKEND_URL or 'https://api.dhandagrow.com').rstrip('/')}/api/v1/payments/cashfree/webhook"
        ).strip()
        is_prod = (settings.CASHFREE_ENV or "TEST").upper() == "PROD"
        if is_prod:
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            elif not url.startswith("https://"):
                url = f"https://{url.lstrip('/')}"
        return url

    @classmethod
    async def _create_payment_link(
        cls,
        link_id: str,
        amount: float,
        currency: str,
        purpose: str,
        customer_details: Dict[str, Any],
        return_url: str,
        notify_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Creates a Cashfree Hosted Payment Link via POST /pg/links.
        Returns link_url (e.g. https://payments.cashfree.com/links/...) and cf_link_id.
        """
        base_url = cls.get_base_url()
        headers = cls.get_headers(
            request_id=uuid.uuid4().hex,
            idempotency_key=f"cflink_{uuid.uuid4().hex[:12]}",
        )
        expiry_time = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec="seconds")
        link_payload = {
            "link_id": link_id,
            "link_amount": float(round(amount, 2)),
            "link_currency": currency or "INR",
            "link_purpose": (purpose or f"Payment - {link_id}")[:500],
            "customer_details": {
                "customer_name": customer_details.get("customer_name") or "Subscriber",
                "customer_email": customer_details.get("customer_email") or "user@dhandagrow.com",
                "customer_phone": customer_details.get("customer_phone") or "9999999999",
            },
            "link_meta": {
                "notify_url": cls._build_notify_url(notify_url),
                "return_url": return_url,
                "upi_intent": False,
                "payment_methods": "cc,dc,upi,nb,app,paylater",
            },
            "link_expiry_time": expiry_time,
            "link_partial_payments": False,
            "link_notify": {
                "send_sms": False,
                "send_email": False,
            },
        }

        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                res = await client.post(f"{base_url}/links", json=link_payload, headers=headers)
                cf_data = res.json() if "application/json" in res.headers.get("content-type", "") else {}
                if res.status_code in [200, 201] and cf_data.get("link_url"):
                    return {
                        "ok": True,
                        "link_url": cf_data["link_url"],
                        "cf_link_id": str(cf_data.get("cf_link_id") or ""),
                        "data": cf_data,
                        "error": None,
                    }
                err_msg = cf_data.get("message") or res.text or f"HTTP {res.status_code}"
                logger.warning("Cashfree Payment Link create returned %s: %s", res.status_code, res.text)
                return {"ok": False, "link_url": None, "cf_link_id": None, "data": cf_data, "error": err_msg}
        except Exception as err:
            logger.error("Cashfree Payment Link creation exception: %s", err)
            return {"ok": False, "link_url": None, "cf_link_id": None, "data": {}, "error": str(err)}

    @classmethod
    def get_base_url(cls) -> str:
        if (settings.CASHFREE_ENV or "TEST").upper() == "PROD":
            return "https://api.cashfree.com/pg"
        return "https://sandbox.cashfree.com/pg"

    @classmethod
    def get_headers(cls, request_id: Optional[str] = None, idempotency_key: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "x-client-id": settings.CASHFREE_APP_ID,
            "x-client-secret": settings.CASHFREE_SECRET_KEY,
            "x-api-version": settings.CASHFREE_API_VERSION or "2023-08-01",
            "Content-Type": "application/json"
        }
        if request_id:
            headers["x-request-id"] = request_id
        if idempotency_key:
            headers["x-idempotency-key"] = idempotency_key
        return headers

    @classmethod
    async def ensure_cashfree_plan(cls, plan_id: str, cycle: str, plan_data: dict, recurring_amount: float) -> str:
        """
        Creates or retrieves the Cashfree recurring plan corresponding to local plan + billing cycle.
        """
        cf_plan_id = f"{plan_id.upper()}_{cycle.upper()}"
        base_url = cls.get_base_url()
        headers = cls.get_headers()

        # Map interval and type
        if cycle == "monthly":
            interval_type = "MONTH"
            intervals = 1
            max_cycles = 60  # up to 5 years
        elif cycle == "quarterly":
            interval_type = "MONTH"
            intervals = 3
            max_cycles = 20
        elif cycle == "yearly":
            interval_type = "YEAR"
            intervals = 1
            max_cycles = 5
        else:
            interval_type = "MONTH"
            intervals = 1
            max_cycles = 12

        clean_name = f"{plan_data.get('name', plan_id)} {cycle.capitalize()}".replace("(", "").replace(")", "").strip()[:50]
        rec_amt_float = float(recurring_amount)

        # NPCI & RBI rules for recurring mandates:
        # UPI AutoPay and Cards Standing Instructions (SI) are strictly limited to ₹15,000 maximum mandate limit.
        # If recurring_amount <= 15,000, we must keep plan_max_amount <= 15,000 so Cashfree enables UPI and Cards!
        if rec_amt_float <= 15000.0:
            plan_max_amount = rec_amt_float
        else:
            plan_max_amount = rec_amt_float

        plan_payload = {
            "plan_id": cf_plan_id,
            "plan_name": clean_name,
            "plan_type": "PERIODIC",
            "plan_currency": plan_data.get("currency", "INR"),
            "plan_recurring_amount": rec_amt_float,
            "plan_max_amount": plan_max_amount,
            "plan_max_cycles": max_cycles,
            "plan_intervals": intervals,
            "plan_interval_type": interval_type
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            # Check if plan exists
            get_res = await client.get(f"{base_url}/plans/{cf_plan_id}", headers=headers)
            if get_res.status_code == 200:
                p_data = get_res.json() if get_res.headers.get("content-type", "").startswith("application/json") else {}
                existing_amt = float(p_data.get("plan_recurring_amount") or 0)
                existing_max = float(p_data.get("plan_max_amount") or 0)

                # Amount matches AND (if amount <= 15k, existing_max must also be <= 15k so UPI & Cards are not hidden)
                is_max_compliant = (rec_amt_float > 15000.0) or (existing_max <= 15000.0)
                if abs(existing_amt - rec_amt_float) < 0.05 and is_max_compliant:
                    return cf_plan_id

                # If existing plan has max_amount > 15000 (which broke UPI/Cards) or amount mismatch, use V2 plan ID
                cf_plan_id = f"{cf_plan_id}_V2"
                plan_payload["plan_id"] = cf_plan_id
                plan_payload["plan_max_amount"] = plan_max_amount
                get_res2 = await client.get(f"{base_url}/plans/{cf_plan_id}", headers=headers)
                if get_res2.status_code == 200:
                    p_data2 = get_res2.json() if get_res2.headers.get("content-type", "").startswith("application/json") else {}
                    existing_max2 = float(p_data2.get("plan_max_amount") or 0)
                    if (rec_amt_float > 15000.0) or (existing_max2 <= 15000.0):
                        return cf_plan_id

            # Create plan
            create_res = await client.post(f"{base_url}/plans", json=plan_payload, headers=headers)
            if create_res.status_code in [200, 201]:
                return cf_plan_id
            
            # If already exists error
            err_data = create_res.json() if create_res.headers.get("content-type", "").startswith("application/json") else {}
            if create_res.status_code == 400 and "already exists" in str(err_data).lower():
                return cf_plan_id

            logger.error("Failed to create Cashfree plan %s: %s %s", cf_plan_id, create_res.status_code, create_res.text)
            raise HTTPException(status_code=502, detail=f"Failed to register billing plan with Cashfree: {create_res.text}")

    @classmethod
    async def create_order(
        cls,
        db,
        user_id: str,
        user_email: str,
        plan_id: str,
        billing_cycle: str = "monthly",
        user_name: Optional[str] = None,
        user_phone: Optional[str] = None,
        return_url: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Creates an official Cashfree PG Order (Cards, UPI, NetBanking, Wallets)
        following Cashfree API version 2023-08-01.
        Returns unique order_id, transaction_id, and payment_session_id for checkout.
        """
        if not settings.CASHFREE_APP_ID or not settings.CASHFREE_SECRET_KEY:
            raise HTTPException(status_code=500, detail="Cashfree payment gateway configuration missing")

        normalized_plan = (plan_id or "").upper().strip()
        if normalized_plan not in PLANS:
            raise HTTPException(status_code=400, detail="Invalid plan selected")

        if normalized_plan == "INFLUENCER_ONBOARDING":
            from bson import ObjectId
            existing_paid_tx = await db["payment_transactions"].find_one(
                {"user_id": str(user_id), "plan_id": "INFLUENCER_ONBOARDING", "status": "success"}
            )
            u_doc = await db["users"].find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(str(user_id)) else None
            if existing_paid_tx or (u_doc and u_doc.get("onboarding_payment_status") == "paid"):
                raise HTTPException(
                    status_code=409,
                    detail="Influencer onboarding fee (₹199) has already been paid.",
                )

        plan = PLANS[normalized_plan]
        if plan.get("price", 0) == 0:
            raise HTTPException(status_code=400, detail="Cannot create payment for FREE plan")

        cycle = (billing_cycle or "monthly").lower().strip()
        if cycle not in ["monthly", "quarterly", "yearly"]:
            raise HTTPException(status_code=400, detail="Invalid billing cycle. Must be monthly, quarterly, or yearly")

        # Determine pricing
        cycle_pricing = plan.get("billing_cycles", {}).get(cycle)
        if cycle_pricing and "price" in cycle_pricing:
            base_amount = float(cycle_pricing["price"])
        else:
            base_amount = float(plan.get("base_price", plan["price"]))

        if plan.get("gst_inclusive"):
            gst_rate = 0.0
            gst_percentage = 0.0
            gst_amount = 0.0
            total_amount = float(plan["price"])
        else:
            # Decimal-safe 18% GST calculation
            gst_info = calculate_plan_gst(base_amount)
            gst_rate = gst_info["gst_rate"]
            gst_percentage = gst_info["gst_percentage"]
            gst_amount = gst_info["gst_amount"]
            total_amount = gst_info["total_payable"]

        # Clean customer phone (Cashfree requires valid phone, fallback to default 10-digit if absent)
        phone = "".join(filter(str.isdigit, str(user_phone or "")))
        if len(phone) < 10:
            phone = "9999999999"
        else:
            phone = phone[-10:]

        clean_email = (user_email or "").strip()
        if not clean_email or "@" not in clean_email:
            clean_email = f"user_{user_id[:12]}@dhandagrow.com"

        customer_details = {
            "customer_id": f"CUST_{user_id[:20]}",
            "customer_name": (user_name or "Subscriber").strip()[:50],
            "customer_email": clean_email,
            "customer_phone": phone
        }

        order_id = f"ORDER_CF_{uuid.uuid4().hex[:12].upper()}"
        default_return_url = cls._build_return_url(return_url, order_id)
        notify_url = getattr(settings, "CASHFREE_WEBHOOK_URL", None) or f"{(settings.BACKEND_URL or 'https://api.dhandagrow.com').rstrip('/')}/api/v1/payments/cashfree/webhook"

        order_payload = {
            "order_id": order_id,
            "order_amount": float(total_amount),
            "order_currency": plan.get("currency", "INR"),
            "customer_details": customer_details,
            "order_meta": {
                "return_url": default_return_url,
                "notify_url": notify_url,
                "payment_methods": "cc,dc,upi,nb,app,paylater"
            },
            "order_note": f"DhandaGrow {plan.get('name', normalized_plan)} Plan ({cycle.capitalize()})"
        }

        base_url = cls.get_base_url()
        headers = cls.get_headers()

        async with httpx.AsyncClient(timeout=25.0) as client:
            res = await client.post(f"{base_url}/orders", json=order_payload, headers=headers)
            if res.status_code not in [200, 201]:
                logger.error("Cashfree order create failed %s: %s", res.status_code, res.text)
                err_msg = res.text
                try:
                    err_json = res.json()
                    err_msg = err_json.get("message") or res.text
                except Exception:
                    pass
                raise HTTPException(status_code=502, detail=f"Cashfree order creation failed: {err_msg}")

            cf_data = res.json()

        session_id = cf_data.get("payment_session_id")
        cf_order_id = str(cf_data.get("cf_order_id") or "")
        payment_url = cf_data.get("payment_link") or cf_data.get("payment_url")
        order_status = cf_data.get("order_status", "ACTIVE")

        cycle_multiplier = 3 if cycle == "quarterly" else (12 if cycle == "yearly" else 1)
        credits_included = int(plan.get("credits", 0) or 0) * cycle_multiplier

        now = datetime.now(timezone.utc)
        from app.services.payin_service import PayinService
        try:
            tx_seq_id = await PayinService.generate_transaction_id(db)
        except Exception:
            tx_seq_id = f"GROWG{uuid.uuid4().hex[:6].upper()}"

        tx_record = {
            "transaction_id": tx_seq_id,
            "order_id": order_id,
            "cf_order_id": cf_order_id,
            "payment_session_id": session_id,
            "gateway_flow": "order",
            "user_id": user_id,
            "user_email": clean_email,
            "user_name": user_name or "Subscriber",
            "user_phone": phone,
            "plan_id": normalized_plan,
            "plan_name": plan.get("name", normalized_plan),
            "billing_cycle": cycle,
            "amount": total_amount,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "gst_percentage": gst_percentage,
            "total_payable": total_amount,
            "currency": "INR",
            "purchased_credits": credits_included,
            "credits_included": credits_included,
            "payment_mode": "Cards / UPI / NetBanking",
            "payment_gateway": "Cashfree Payment Gateway",
            "payment_provider": "cashfree",
            "status": "pending",
            "payment_url": payment_url,
            "created_at": now,
            "updated_at": now
        }
        await db["payment_transactions"].insert_one(tx_record)

        sub_record = {
            "user_id": user_id,
            "customer_email": clean_email,
            "subscription_id": order_id,
            "order_id": order_id,
            "cf_order_id": cf_order_id,
            "payment_session_id": session_id,
            "gateway_flow": "order",
            "payment_url": payment_url,
            "plan_id": normalized_plan,
            "plan_name": plan.get("name"),
            "billing_cycle": cycle,
            "amount": total_amount,
            "auth_amount": total_amount,
            "recurring_amount": total_amount,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "gst_percentage": gst_percentage,
            "total_payable": total_amount,
            "currency": plan.get("currency", "INR"),
            "status": "INITIALIZED",
            "created_at": now,
            "updated_at": now,
            "raw_init_response": cf_data
        }
        await db["payment_subscriptions"].insert_one(sub_record)

        # Dispatch non-blocking payment initiated notification email
        try:
            from app.services.msg91_email_service import Msg91EmailService
            asyncio.create_task(Msg91EmailService.send_auto_debit_initiated_email(db, tx_record))
        except Exception as mail_err:
            logger.warning("Could not queue payment initiated email: %s", mail_err)

        return {
            "success": True,
            "order_id": order_id,
            "cf_order_id": cf_order_id,
            "transaction_id": tx_seq_id,
            "payment_session_id": session_id,
            "payment_url": payment_url,
            "status": "PAID" if str(order_status or "").upper() == "PAID" else "pending",
            "amount": total_amount,
            "base_amount": base_amount,
            "gst_rate": gst_rate,
            "gst_percentage": gst_percentage,
            "gst_amount": gst_amount,
            "total_payable": total_amount,
            "currency": "INR",
            "plan_id": normalized_plan,
            "plan_name": plan.get("name", normalized_plan),
            "billing_cycle": cycle,
            "environment": "production" if (settings.CASHFREE_ENV or "TEST").upper() == "PROD" else "sandbox"
        }

    @classmethod
    async def verify_order(cls, db, order_id: str, current_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Verifies Cashfree order status with Cashfree PG API, updates DB records,
        activates plan upon verified payment success, generates tax invoice, and returns verification details.
        """
        clean_order_id = str(order_id or "").strip()
        tx = await db["payment_transactions"].find_one({
            "$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]
        })
        sub = await db["payment_subscriptions"].find_one({
            "$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]
        })
        if not tx and not sub:
            raise HTTPException(status_code=404, detail="Order not found")

        record = tx or sub
        if current_user_id and str(record.get("user_id")) != str(current_user_id):
            raise HTTPException(status_code=403, detail="Not authorized to verify this order")

        # If already success, return immediately
        if tx and tx.get("status") == "success":
            return {
                "success": True,
                "status": "success",
                "order_id": clean_order_id,
                "transaction_id": tx.get("transaction_id"),
                "verified": True,
                "message": "Payment verified and subscription is active",
                "plan_id": tx.get("plan_id"),
                "amount": tx.get("amount"),
                "base_amount": tx.get("base_amount"),
                "gst_rate": tx.get("gst_rate"),
                "gst_percentage": tx.get("gst_percentage"),
                "gst_amount": tx.get("gst_amount"),
                "total_payable": tx.get("total_payable") or tx.get("amount"),
                "payment_mode": tx.get("payment_mode", "Cards / UPI / NetBanking"),
                "provider_reference": tx.get("provider_reference")
            }

        # Query Cashfree PG API
        base_url = cls.get_base_url()
        headers = cls.get_headers()
        now = datetime.now(timezone.utc)

        cf_order_status = None
        payment_details = None
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res_ord = await client.get(f"{base_url}/orders/{clean_order_id}", headers=headers)
                if res_ord.status_code == 200:
                    cf_data = res_ord.json()
                    cf_order_status = (cf_data.get("order_status") or "").upper()
                    
                    # Fetch payments list for mode and reference
                    res_pay = await client.get(f"{base_url}/orders/{clean_order_id}/payments", headers=headers)
                    if res_pay.status_code == 200:
                        pay_list = res_pay.json()
                        if isinstance(pay_list, list) and pay_list:
                            payment_details = next(
                                (p for p in pay_list if (p.get("payment_status") or "").upper() == "SUCCESS"),
                                pay_list[0]
                            )
        except Exception as api_err:
            logger.warning("Cashfree order verification API error for %s: %s", clean_order_id, api_err)

        user_id = record.get("user_id")
        plan_id = record.get("plan_id")
        cycle = record.get("billing_cycle", "monthly")
        amount = record.get("amount") or record.get("auth_amount") or 0.0

        if cf_order_status == "PAID" or (payment_details and (payment_details.get("payment_status") or "").upper() == "SUCCESS"):
            # Verified successful payment!
            if str(plan_id or "").upper() == "INFLUENCER_ONBOARDING":
                from bson import ObjectId
                if ObjectId.is_valid(str(user_id)):
                    await db["users"].update_one(
                        {"_id": ObjectId(str(user_id))},
                        {
                            "$set": {
                                "onboarding_payment_status": "paid",
                                "onboarding_payment_amount": 199.0,
                                "onboarding_payment_order_id": clean_order_id,
                                "onboarding_paid_at": now,
                                "updated_at": now,
                            }
                        },
                    )
                await db["influencer_profiles"].update_one(
                    {"user_id": str(user_id)},
                    {
                        "$set": {
                            "onboarding_payment_status": "paid",
                            "onboarding_payment_order_id": clean_order_id,
                            "onboarding_paid_at": now,
                            "updated_at": now,
                        }
                    },
                )
            else:
                # 1. Activate plan
                await SubscriptionService.upgrade_plan(
                    db,
                    user_id,
                    plan_id,
                    billing_cycle=cycle,
                    reference_id=clean_order_id,
                    transaction_id=(tx.get("transaction_id") if tx else clean_order_id),
                    amount=amount,
                    payment_provider="cashfree"
                )

            # 2. Extract payment details
            pay_mode = "Cards / UPI / NetBanking"
            prov_ref = None
            if payment_details:
                pg_group = payment_details.get("payment_group")
                if pg_group:
                    pay_mode = pg_group.replace("_", " ").title()
                prov_ref = payment_details.get("bank_reference") or str(payment_details.get("cf_payment_id") or "")

            # 3. Update DB records
            await db["payment_subscriptions"].update_one(
                {"$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]},
                {"$set": {"status": "PAID", "activated_at": now, "updated_at": now}}
            )
            await db["payment_transactions"].update_one(
                {"$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]},
                {"$set": {
                    "status": "success",
                    "payment_mode": pay_mode,
                    "provider_reference": prov_ref or (tx.get("provider_reference") if tx else None),
                    "completed_at": now,
                    "verified_at": now,
                    "updated_at": now
                }}
            )

            # 4. Generate invoice and dispatch invoice email
            updated_tx = await db["payment_transactions"].find_one({
                "$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]
            })
            if updated_tx and not updated_tx.get("invoice_email_sent"):
                from app.services.invoice_service import InvoiceService
                await InvoiceService.send_invoice_email(db, updated_tx)

            return {
                "success": True,
                "status": "success",
                "order_id": clean_order_id,
                "transaction_id": (tx.get("transaction_id") if tx else None),
                "verified": True,
                "message": "Payment verified and subscription activated successfully",
                "plan_id": plan_id,
                "amount": amount,
                "base_amount": record.get("base_amount"),
                "gst_rate": record.get("gst_rate"),
                "gst_percentage": record.get("gst_percentage"),
                "gst_amount": record.get("gst_amount"),
                "total_payable": record.get("total_payable") or amount,
                "payment_mode": pay_mode,
                "provider_reference": prov_ref
            }

        elif cf_order_status in ["EXPIRED", "TERMINATED", "FAILED"] or (payment_details and (payment_details.get("payment_status") or "").upper() in ["FAILED", "USER_DROPPED", "CANCELLED"]):
            fail_reason = (
                payment_details.get("payment_message") if payment_details else None
            ) or f"Payment order is {cf_order_status.lower() if cf_order_status else 'failed'}"

            await db["payment_subscriptions"].update_one(
                {"$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]},
                {"$set": {"status": "FAILED", "failure_reason": fail_reason, "updated_at": now}}
            )
            await db["payment_transactions"].update_one(
                {"$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}], "status": {"$ne": "success"}},
                {"$set": {"status": "failed", "failure_reason": fail_reason, "updated_at": now}}
            )

            updated_tx = await db["payment_transactions"].find_one({
                "$or": [{"order_id": clean_order_id}, {"subscription_id": clean_order_id}]
            })
            if updated_tx and not updated_tx.get("payment_failed_email_sent"):
                from app.services.invoice_service import InvoiceService
                await InvoiceService.send_payment_failed_email(db, updated_tx, failure_reason=fail_reason)

            return {
                "success": False,
                "status": "failed",
                "order_id": clean_order_id,
                "transaction_id": (tx.get("transaction_id") if tx else None),
                "verified": False,
                "message": fail_reason,
                "plan_id": plan_id,
                "amount": amount,
                "base_amount": record.get("base_amount"),
                "gst_rate": record.get("gst_rate"),
                "gst_percentage": record.get("gst_percentage"),
                "gst_amount": record.get("gst_amount"),
                "total_payable": record.get("total_payable") or amount,
                "payment_mode": record.get("payment_mode", "Unknown"),
                "provider_reference": record.get("provider_reference")
            }

        # Otherwise pending
        return {
            "success": False,
            "status": "pending",
            "order_id": clean_order_id,
            "transaction_id": (tx.get("transaction_id") if tx else None),
            "verified": False,
            "message": "Payment is pending completion",
            "plan_id": plan_id,
            "amount": amount,
            "base_amount": record.get("base_amount"),
            "gst_rate": record.get("gst_rate"),
            "gst_percentage": record.get("gst_percentage"),
            "gst_amount": record.get("gst_amount"),
            "total_payable": record.get("total_payable") or amount,
            "payment_mode": record.get("payment_mode", "Unknown"),
            "provider_reference": record.get("provider_reference")
        }

    @classmethod
    async def get_order_status(cls, db, order_id: str, current_user_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Retrieves order status from DB and syncs with Cashfree if needed.
        """
        return await cls.verify_order(db, order_id, current_user_id)

    @classmethod
    async def create_subscription(
        cls,
        db,
        user_id: str,
        user_email: str,
        user_name: Optional[str],
        user_phone: Optional[str],
        plan_id: str,
        billing_cycle: str = "monthly",
        return_url: Optional[str] = None,
        payment_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Creates Cashfree recurring subscription mandate with ₹1 initial auth amount.
        """
        normalized_plan = (plan_id or "").upper().strip()
        if normalized_plan not in PLANS:
            raise HTTPException(status_code=400, detail="Invalid plan selected")

        plan = PLANS[normalized_plan]
        if plan.get("price", 0) == 0:
            raise HTTPException(status_code=400, detail="Cannot create subscription for FREE plan")

        cycle = (billing_cycle or "monthly").lower().strip()
        if cycle not in ["monthly", "quarterly", "yearly"]:
            raise HTTPException(status_code=400, detail="Invalid billing cycle. Must be monthly, quarterly, or yearly")

        # Determine pricing
        cycle_pricing = plan.get("billing_cycles", {}).get(cycle)
        if cycle_pricing and "price" in cycle_pricing:
            base_amount = float(cycle_pricing["price"])
        else:
            base_amount = float(plan.get("base_price", plan["price"]))

        # Decimal-safe 18% GST calculation
        gst_info = calculate_plan_gst(base_amount)
        gst_rate = gst_info["gst_rate"]
        gst_percentage = gst_info["gst_percentage"]
        gst_amount = gst_info["gst_amount"]
        recurring_total = gst_info["total_payable"]

        # Cashfree credentials verification
        if not settings.CASHFREE_APP_ID or not settings.CASHFREE_SECRET_KEY:
            raise HTTPException(status_code=500, detail="Cashfree payment gateway configuration missing")

        # Clean customer phone (Cashfree requires valid phone, fallback to default 10-digit if absent)
        phone = "".join(filter(str.isdigit, str(user_phone or "")))
        if len(phone) < 10:
            phone = "9999999999"
        else:
            phone = phone[-10:]

        customer_details = {
            "customer_id": f"CUST_{user_id[:20]}",
            "customer_name": user_name or "Subscriber",
            "customer_email": user_email or "user@example.com",
            "customer_phone": phone
        }

        subscription_id = f"SUB_{uuid.uuid4().hex[:12].upper()}"
        default_return_url = cls._build_return_url(return_url, subscription_id)

        # 1. Primary Flow: Official Cashfree Subscriptions & AutoPay (Recurring Mandates)
        # Sets up recurring UPI AutoPay, Cards Standing Instructions, and eNACH mandates.
        # Cashfree Orders API is kept strictly as a fallback if subscriptions mandate fails.
        payment_url = None
        session_id = None
        cf_sub_id = None
        cf_link_id = None
        cf_data = {}
        last_error_detail = None
        gateway_flow = "payment_link"

        if settings.CASHFREE_APP_ID and settings.CASHFREE_SECRET_KEY:
            base_url = cls.get_base_url()
            is_prod = (settings.CASHFREE_ENV or "TEST").upper() == "PROD"
            req_mode = (payment_mode or "").upper().strip()

            # Only use Cashfree Subscriptions Mandate API if explicitly requested via AUTOPAY/MANDATE
            run_subscription_mandate = req_mode in ["AUTOPAY", "MANDATE"]

            if run_subscription_mandate:
                # AutoPay recurring mandate flow (UPI AutoPay, Cards SI, and eNACH Mandates)
                if cycle == "monthly":
                    interval_type = "MONTH"
                    intervals = 1
                    max_cycles = 60
                elif cycle == "quarterly":
                    interval_type = "MONTH"
                    intervals = 3
                    max_cycles = 20
                elif cycle == "yearly":
                    interval_type = "YEAR"
                    intervals = 1
                    max_cycles = 5
                else:
                    interval_type = "MONTH"
                    intervals = 1
                    max_cycles = 12

                plan_display_name = f"{plan.get('name', normalized_plan)} {cycle.capitalize()}"
                rec_amount_float = float(round(recurring_total, 2))

                sub_payload = {
                    "subscription_id": subscription_id,
                    "customer_details": customer_details,
                    "plan_details": {
                        "plan_name": plan_display_name,
                        "plan_type": "PERIODIC",
                        "plan_amount": rec_amount_float,
                        "plan_max_amount": rec_amount_float,
                        "plan_max_cycles": max_cycles,
                        "plan_intervals": intervals,
                        "plan_currency": plan.get("currency", "INR"),
                        "plan_interval_type": interval_type,
                        "plan_note": f"DhandaGrow {plan_display_name} AutoPay"
                    },
                    "authorization_details": {
                        "authorization_amount": rec_amount_float,
                        "authorization_amount_refund": False,
                        "payment_methods": ["enach", "upi", "card"]
                    },
                    "subscription_meta": {
                        "return_url": default_return_url,
                        "notification_channel": ["EMAIL", "SMS"]
                    },
                    "subscription_note": f"AutoPay - {subscription_id}"
                }
                sub_headers = cls.get_headers(
                    request_id=str(uuid.uuid4()),
                    idempotency_key=f"cf_{uuid.uuid4().hex[:12]}"
                )
                sub_headers["Accept"] = "application/json"
                try:
                    async with httpx.AsyncClient(timeout=25.0) as client:
                        res = await client.post(f"{base_url}/subscriptions", json=sub_payload, headers=sub_headers)
                        if res.status_code in [200, 201]:
                            cf_data = res.json()
                            session_id = cf_data.get("subscription_session_id")
                            cf_sub_id = cf_data.get("cf_subscription_id")
                            gateway_flow = "subscription"
                            cf_link = cf_data.get("payment_link") or cf_data.get("payment_url")
                            payment_url = cf_link or (f"https://api.cashfree.com/checkout/subscriptions?pt={session_id}" if is_prod else f"https://sandbox.cashfree.com/checkout/subscriptions?pt={session_id}")
                            logger.info("Created Cashfree AutoPay subscription %s with UPI, Card, and Bank Account (session %s)", subscription_id, session_id)
                        else:
                            last_error_detail = res.text
                            logger.warning("Cashfree subscriptions API returned %s: %s; falling back to Payment Links API", res.status_code, res.text)
                except Exception as sub_err:
                    last_error_detail = str(sub_err)
                    logger.error("Cashfree subscriptions API exception: %s", sub_err)

            # Primary Flow: Cashfree Hosted Payment Links (https://payments.cashfree.com/links/...)
            if not payment_url and req_mode not in ["ORDER", "ONE_TIME"]:
                link_res = await cls._create_payment_link(
                    link_id=subscription_id,
                    amount=float(recurring_total),
                    currency=plan.get("currency", "INR"),
                    purpose=f"DhandaGrow {plan.get('name', normalized_plan)} Plan ({cycle.capitalize()})",
                    customer_details=customer_details,
                    return_url=default_return_url,
                )
                if link_res.get("ok"):
                    payment_url = link_res["link_url"]
                    cf_link_id = link_res.get("cf_link_id")
                    cf_data = link_res.get("data") or {}
                    gateway_flow = "payment_link"
                    logger.info("Successfully created Cashfree Payment Link %s: %s", subscription_id, payment_url)
                elif link_res.get("error"):
                    last_error_detail = link_res["error"]

            # Fallback Flow: Cashfree PG Orders (Cards + UPI + NetBanking + Wallets enabled)
            if not payment_url and not session_id:
                order_payload = {
                    "order_id": subscription_id,
                    "order_amount": float(recurring_total),
                    "order_currency": plan.get("currency", "INR"),
                    "customer_details": customer_details,
                    "order_meta": {
                        "return_url": default_return_url,
                        "notify_url": cls._build_notify_url(),
                        "payment_methods": "cc,dc,upi,nb,app,paylater"
                    },
                    "order_note": f"DhandaGrow {plan.get('name', normalized_plan)} Plan ({cycle.capitalize()})"
                }
                order_headers = cls.get_headers(
                    request_id=uuid.uuid4().hex,
                    idempotency_key=f"cf_{uuid.uuid4().hex[:12]}"
                )
                try:
                    async with httpx.AsyncClient(timeout=25.0) as client:
                        res = await client.post(f"{base_url}/orders", json=order_payload, headers=order_headers)
                        if res.status_code in [200, 201]:
                            cf_data = res.json()
                            session_id = cf_data.get("payment_session_id")
                            cf_sub_id = str(cf_data.get("cf_order_id") or "")
                            gateway_flow = "order"
                            cf_link = cf_data.get("payment_link") or cf_data.get("payment_url")
                            payment_url = cf_link or (f"https://payments.cashfree.com/order/#{session_id}" if is_prod else f"https://payments-test.cashfree.com/order/#{session_id}")
                            logger.info("Successfully created Cashfree PG Order %s with all payment methods: Cards, UPI, Netbanking (session %s)", subscription_id, session_id)
                        else:
                            logger.error("Cashfree order create returned %s: %s", res.status_code, res.text)
                            try:
                                last_error_detail = res.json().get("message") or res.text
                            except Exception:
                                last_error_detail = res.text
                except Exception as ord_err:
                    logger.error("Cashfree order creation exception: %s", ord_err)
                    last_error_detail = str(ord_err)

        # 2. Resilient Fallback: If Cashfree PG failed or returned no payment_url, try Finunique Payin
        if not payment_url and not session_id and getattr(settings, "PAYIN_URL", None) and getattr(settings, "PAYIN_TOKEN", None):
            try:
                from app.services.payin_service import PayinService
                payin_res = await PayinService.create_payment(
                    db=db,
                    user_id=user_id,
                    user_email=user_email,
                    plan_id=normalized_plan,
                    billing_cycle=cycle,
                    user_name=user_name,
                    user_mobile=phone,
                    frontend_url=getattr(settings, "FRONTEND_URL", "https://dhandagrow.com")
                )
                if payin_res.get("payment_url"):
                    return {
                        "success": True,
                        "subscription_id": payin_res.get("order_id") or subscription_id,
                        "order_id": payin_res.get("order_id") or subscription_id,
                        "payment_url": payin_res.get("payment_url"),
                        "status": "INITIALIZED",
                        "auth_amount": recurring_total,
                        "recurring_amount": recurring_total,
                        "amount": recurring_total,
                        "base_amount": base_amount,
                        "gst_amount": gst_amount,
                        "gst_rate": gst_rate,
                        "plan_id": normalized_plan,
                        "plan_name": plan.get("name", normalized_plan),
                        "billing_cycle": cycle,
                        "currency": "INR"
                    }
            except Exception as payin_err:
                logger.error("Finunique Payin fallback failed: %s", payin_err)

        if not payment_url and not session_id:
            detail_msg = last_error_detail or "Payment gateway temporarily unavailable. Please retry shortly."
            raise HTTPException(status_code=502, detail=f"Payment gateway error: {detail_msg}")

        # Ensure payment_url points directly to the authentic Cashfree hosted checkout page
        if not payment_url and session_id:
            if str(session_id).startswith("sub_session_"):
                payment_url = f"https://api.cashfree.com/checkout/subscriptions?pt={session_id}" if is_prod else f"https://sandbox.cashfree.com/checkout/subscriptions?pt={session_id}"
            else:
                payment_url = f"https://payments.cashfree.com/order/#{session_id}" if is_prod else f"https://payments-test.cashfree.com/order/#{session_id}"

        cycle_multiplier = 3 if cycle == "quarterly" else (12 if cycle == "yearly" else 1)
        credits_included = int(plan.get("credits", 0) or 0) * cycle_multiplier

        now = datetime.now(timezone.utc)
        record = {
            "user_id": user_id,
            "customer_email": user_email,
            "subscription_id": subscription_id,
            "order_id": subscription_id,
            "cf_subscription_id": cf_sub_id,
            "cf_link_id": cf_link_id,
            "subscription_session_id": session_id,
            "payment_session_id": session_id,
            "gateway_flow": gateway_flow,
            "payment_url": payment_url,
            "plan_id": normalized_plan,
            "plan_name": plan.get("name"),
            "billing_cycle": cycle,
            "auth_amount": recurring_total,
            "recurring_amount": recurring_total,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "currency": plan.get("currency", "INR"),
            "status": "INITIALIZED",
            "created_at": now,
            "updated_at": now,
            "raw_init_response": cf_data
        }

        await db["payment_subscriptions"].insert_one(record)

        # Record initial pending transaction for user billing history
        from app.services.payin_service import PayinService
        try:
            tx_seq_id = await PayinService.generate_transaction_id(db)
        except Exception:
            tx_seq_id = f"GROWG{uuid.uuid4().hex[:6].upper()}"

        tx_record = {
            "transaction_id": tx_seq_id,
            "order_id": subscription_id,
            "subscription_id": subscription_id,
            "cf_subscription_id": cf_sub_id,
            "cf_link_id": cf_link_id,
            "gateway_flow": gateway_flow,
            "user_id": user_id,
            "user_email": user_email,
            "user_name": user_name,
            "user_phone": phone,
            "plan_id": normalized_plan,
            "plan_name": plan.get("name", normalized_plan),
            "billing_cycle": cycle,
            "amount": recurring_total,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "currency": "INR",
            "purchased_credits": credits_included,
            "credits_included": credits_included,
            "payment_mode": "Cards / UPI / NetBanking" if gateway_flow in ["order", "payment_link"] else "AutoPay Mandate",
            "payment_gateway": (
                "Cashfree Payment Links" if gateway_flow == "payment_link"
                else ("Cashfree Payment Gateway" if gateway_flow == "order" else "Cashfree Subscriptions & AutoPay")
            ),
            "payment_provider": "cashfree",
            "status": "pending",
            "payment_url": payment_url,
            "created_at": now,
            "updated_at": now
        }
        try:
            await db["payment_transactions"].insert_one(tx_record)
        except Exception as tx_err:
            logger.warning("Failed to insert initial payment_transactions record: %s", tx_err)

        # Dispatch MSG91 auto-debit initiated notification email (non-blocking)
        try:
            from app.services.msg91_email_service import Msg91EmailService
            asyncio.create_task(Msg91EmailService.send_auto_debit_initiated_email(db, tx_record))
        except Exception as mail_err:
            logger.warning("Could not queue auto-debit initiated email: %s", mail_err)

        return {
            "success": True,
            "message": "Cashfree PayIn Initiated Successfully",
            "subscription_id": subscription_id,
            "order_id": subscription_id,
            "reference": subscription_id,
            "cf_subscription_id": cf_sub_id,
            "subscription_session_id": session_id,
            "payment_session_id": session_id,
            "payment_link": payment_url,
            "environment": "production" if (settings.CASHFREE_ENV or "TEST").upper() == "PROD" else "sandbox",
            "payment_url": payment_url,
            "status": "INITIALIZED",
            "auth_amount": recurring_total,
            "recurring_amount": recurring_total,
            "amount": recurring_total,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "plan_id": normalized_plan,
            "plan_name": plan.get("name", normalized_plan),
            "billing_cycle": cycle,
            "currency": "INR"
        }

    @classmethod
    async def create_payin(
        cls,
        db,
        user: dict,
        data: dict
    ) -> Dict[str, Any]:
        """
        Direct Cashfree PayIn (Orders API) matching the PHP cashfreePayin($data, $user) flow.
        Creates a Cashfree PG order with all payment methods (Cards, UPI, NetBanking).
        """
        client_id = settings.CASHFREE_APP_ID
        client_secret = settings.CASHFREE_SECRET_KEY
        api_version = settings.CASHFREE_API_VERSION or "2023-08-01"
        is_sandbox = (settings.CASHFREE_ENV or "TEST").upper() != "PROD"

        url = "https://sandbox.cashfree.com/pg/orders" if is_sandbox else "https://api.cashfree.com/pg/orders"

        # Order ID (same purpose as HZTPay orderId / Cashfree reference)
        order_id = data.get("reference") or f"CF_{int(datetime.now().timestamp())}_{uuid.uuid4().hex[:4].upper()}"
        amount = float(data.get("amount", 0))
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Amount must be greater than zero")

        user_id = str(user.get("id") or user.get("_id") or "")
        customer_email = data.get("email") or user.get("email") or "user@dhandagrow.com"
        customer_name = data.get("name") or user.get("name") or user.get("fullName") or "Subscriber"
        raw_phone = data.get("mobile") or data.get("phone") or user.get("phone_number") or user.get("phone") or "9999999999"
        phone = "".join(filter(str.isdigit, str(raw_phone)))
        if len(phone) < 10:
            phone = "9999999999"
        else:
            phone = phone[-10:]

        default_return_url = cls._build_return_url(data.get("return_url"), order_id)
        notify_url = cls._build_notify_url(data.get("notify_url"))

        customer_details = {
            "customer_id": f"CUST_{user_id[:20]}" if user_id else f"CUST_{phone}",
            "customer_email": customer_email,
            "customer_name": customer_name,
            "customer_phone": phone,
        }

        # Primary: Cashfree Hosted Payment Link (https://payments.cashfree.com/links/...)
        link_res = await cls._create_payment_link(
            link_id=order_id,
            amount=amount,
            currency="INR",
            purpose=data.get("note") or f"PayIn - {order_id}",
            customer_details=customer_details,
            return_url=default_return_url,
            notify_url=notify_url,
        )

        result = link_res.get("data") or {}
        payment_session_id = link_res.get("cf_link_id") or order_id
        payment_link = link_res.get("link_url")
        cf_link_id = link_res.get("cf_link_id")
        gateway_flow = "payment_link"

        # Fallback: Cashfree PG Orders API if Payment Links failed
        if not payment_link:
            payload = {
                "order_id": order_id,
                "order_amount": amount,
                "order_currency": "INR",
                "order_note": data.get("note") or f"PayIn - {order_id}",
                "customer_details": customer_details,
                "order_meta": {
                    "return_url": default_return_url,
                    "notify_url": notify_url
                }
            }

            req_id = uuid.uuid4().hex
            idemp_key = f"cf_{uuid.uuid4().hex[:12]}"
            headers = {
                "Content-Type": "application/json",
                "x-api-version": api_version,
                "x-client-id": client_id,
                "x-client-secret": client_secret,
                "x-request-id": req_id,
                "x-idempotency-key": idemp_key
            }

            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.post(url, json=payload, headers=headers)
            except Exception as e:
                logger.error("Cashfree API Error: %s", e)
                raise HTTPException(status_code=502, detail=f"Cashfree API Error: {str(e)}")

            result = response.json() if "application/json" in response.headers.get("content-type", "") else {}
            payment_session_id = result.get("payment_session_id")
            if not payment_session_id:
                err_msg = result.get("message") or link_res.get("error") or response.text or "Cashfree order failed"
                raise HTTPException(status_code=502, detail=f"Cashfree order failed: {err_msg}")
            gateway_flow = "order"
            frontend_base = getattr(settings, "FRONTEND_URL", "https://dhandagrow.com").rstrip("/")
            payment_link = f"{frontend_base}/checkout?session_id={payment_session_id}&order_id={order_id}&amount={amount}"

        # Save to database (payment_transactions & payment_subscriptions)
        now = datetime.now(timezone.utc)
        plan_id = data.get("plan_id") or "CUSTOM"
        billing_cycle = data.get("billing_cycle") or "monthly"

        # Calculate charges / GST
        gst_info = calculate_plan_gst(amount)
        base_amount = gst_info["base_amount"]
        gst_amount = gst_info["gst_amount"]
        gst_rate = gst_info["gst_rate"]

        tx_record = {
            "transaction_id": f"GROWG{uuid.uuid4().hex[:6].upper()}",
            "order_id": order_id,
            "subscription_id": order_id,
            "cf_link_id": cf_link_id,
            "gateway_flow": gateway_flow,
            "api_transaction_no": order_id,
            "user_id": user_id,
            "customer_id": user_id,
            "user_email": customer_email,
            "user_name": customer_name,
            "user_phone": phone,
            "amount": amount,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "plan_id": plan_id,
            "plan_name": data.get("plan_name", plan_id),
            "billing_cycle": billing_cycle,
            "currency": "INR",
            "payment_mode": "Cards / UPI / NetBanking",
            "payment_gateway": "Cashfree Payment Links" if gateway_flow == "payment_link" else "Cashfree Payment Gateway",
            "payment_provider": "cashfree",
            "api_partner": "cashfree",
            "status": "pending",
            "payment_url": payment_link,
            "payment_session_id": payment_session_id,
            "created_at": now,
            "updated_at": now
        }
        try:
            await db["payment_transactions"].insert_one(tx_record)
        except Exception as tx_err:
            logger.warning("Failed to insert payment_transactions record: %s", tx_err)

        sub_record = {
            "user_id": user_id,
            "customer_email": customer_email,
            "subscription_id": order_id,
            "order_id": order_id,
            "cf_link_id": cf_link_id,
            "payment_session_id": payment_session_id,
            "gateway_flow": gateway_flow,
            "payment_url": payment_link,
            "plan_id": plan_id,
            "plan_name": data.get("plan_name", plan_id),
            "billing_cycle": billing_cycle,
            "auth_amount": amount,
            "recurring_amount": amount,
            "base_amount": base_amount,
            "gst_amount": gst_amount,
            "gst_rate": gst_rate,
            "currency": "INR",
            "status": "INITIALIZED",
            "created_at": now,
            "updated_at": now,
            "raw_init_response": result
        }
        try:
            await db["payment_subscriptions"].insert_one(sub_record)
        except Exception as sub_err:
            logger.warning("Failed to insert payment_subscriptions record: %s", sub_err)

        return {
            "success": True,
            "message": "Cashfree PayIn Initiated Successfully",
            "payment_session_id": payment_session_id,
            "payment_link": payment_link,
            "reference": order_id,
            "order_id": order_id,
            "amount": amount
        }

    @classmethod
    def verify_webhook_signature(cls, raw_body: bytes, timestamp: str, signature: str) -> bool:
        """
        Verifies Cashfree webhook signature using HMAC-SHA256.
        """
        if not signature or not timestamp or not settings.CASHFREE_SECRET_KEY:
            return False
        try:
            signature_data = f"{timestamp}".encode("utf-8") + raw_body
            computed = base64.b64encode(
                hmac.new(
                    settings.CASHFREE_SECRET_KEY.encode("utf-8"),
                    signature_data,
                    hashlib.sha256
                ).digest()
            ).decode("utf-8")
            return hmac.compare_digest(computed, signature)
        except Exception as e:
            logger.error("Error verifying Cashfree webhook signature: %s", e)
            return False

    @classmethod
    async def process_webhook(cls, db, payload: Dict[str, Any], raw_body: bytes = b"", headers: Dict[str, str] = None) -> Dict[str, Any]:
        """
        Handles Cashfree webhook events for Payment Links, Orders (Payment Gateway), and Subscriptions (AutoPay).
        """
        # Event type
        event_type = (payload.get("type") or payload.get("event") or "").upper()
        data = payload.get("data") or {}
        sub_data = data.get("subscription_details") or data.get("subscription") or {}
        order_data = data.get("order") or {}
        payment_data = data.get("payment") or {}

        # Extract order / link / subscription ID flexibly from any Cashfree event schema
        # Note: For PAYMENT_LINK_EVENT, data.link_id is our subscription/order ID, while order.order_id is Cashfree's CFPay_* ID.
        sub_id = (
            sub_data.get("subscription_id")
            or data.get("link_id")
            or payload.get("link_id")
            or order_data.get("order_id")
            or payload.get("order_id")
            or data.get("order_id")
            or payload.get("subscription_id")
        )
        cf_link_id = str(data.get("cf_link_id") or payload.get("cf_link_id") or "").strip()
        if not sub_id and not cf_link_id:
            logger.warning("Cashfree webhook missing subscription_id / link_id / order_id in payload: %s", payload)
            return {"success": False, "message": "Missing subscription_id / order_id"}

        or_filters = []
        if sub_id:
            or_filters.extend([{"subscription_id": sub_id}, {"order_id": sub_id}])
        if cf_link_id:
            or_filters.append({"cf_link_id": cf_link_id})

        subscription = await db["payment_subscriptions"].find_one({"$or": or_filters})
        canonical_id = (
            (subscription.get("subscription_id") or subscription.get("order_id"))
            if subscription
            else sub_id
        )

        # Prevent duplicate webhook processing (idempotency)
        tx_filters = [{"order_id": canonical_id}, {"subscription_id": canonical_id}]
        if not subscription and cf_link_id:
            tx_filters.append({"cf_link_id": cf_link_id})
        existing_tx = await db["payment_transactions"].find_one({"$or": tx_filters})
        if existing_tx and existing_tx.get("status") == "success":
            logger.info("Cashfree webhook received for already verified successful transaction %s. Idempotent skip.", canonical_id)
            return {"success": True, "message": "Order already processed (idempotent)"}

        if not subscription and not existing_tx:
            logger.warning("Subscription / Order %s (cf_link_id=%s) not found in database", sub_id, cf_link_id)
            return {"success": False, "message": "Subscription / Order not found"}

        record = subscription or existing_tx
        user_id = record.get("user_id")
        plan_id = record.get("plan_id")
        cycle = record.get("billing_cycle", "monthly")
        amount = (
            (subscription.get("auth_amount") or subscription.get("recurring_amount") or subscription.get("amount"))
            if subscription
            else existing_tx.get("amount")
        )
        tx_id = (existing_tx.get("transaction_id") if existing_tx else None) or canonical_id
        now = datetime.now(timezone.utc)
        auth_details = sub_data.get("authorization_details") or data.get("authorization_details") or {}
        sub_status = (
            sub_data.get("subscription_status")
            or sub_data.get("status")
            or payload.get("status")
            or ""
        ).upper()
        payment_status = (payment_data.get("payment_status") or "").upper()
        link_status = (data.get("link_status") or payload.get("link_status") or "").upper()
        order_tx_status = (order_data.get("transaction_status") or "").upper()
        order_status = (order_data.get("order_status") or "").upper()

        is_success = (
            event_type in ["PAYMENT_SUCCESS_WEBHOOK", "SUBSCRIPTION_ACTIVE", "SUBSCRIPTION_ACTIVATED", "ORDER_PAID"]
            or payment_status == "SUCCESS"
            or order_status == "PAID"
            or sub_status in ["ACTIVE", "AUTHENTICATED", "PAID", "SUCCESS"]
            or link_status == "PAID"
            or (event_type == "PAYMENT_LINK_EVENT" and order_tx_status == "SUCCESS" and link_status in ["PAID", ""])
        )

        # Activate plan if payment confirmed
        if is_success:
            plan_id_norm = (plan_id or "").upper().strip()
            if plan_id_norm in PLANS:
                await SubscriptionService.upgrade_plan(
                    db,
                    user_id,
                    plan_id_norm,
                    billing_cycle=cycle,
                    reference_id=canonical_id,
                    transaction_id=tx_id,
                    amount=amount,
                    payment_provider="cashfree",
                )
            if subscription:
                sub_flow = str(subscription.get("gateway_flow") or "").lower()
                paid_sub_status = "ACTIVE" if sub_flow == "subscription" else "PAID"
                await db["payment_subscriptions"].update_one(
                    {"$or": [{"subscription_id": canonical_id}, {"order_id": canonical_id}]},
                    {
                        "$set": {
                            "status": paid_sub_status,
                            "auth_status": auth_details.get("authorization_status", "SUCCESS"),
                            "cf_subscription_id": sub_data.get("cf_subscription_id") or str(payment_data.get("cf_payment_id") or subscription.get("cf_subscription_id") or ""),
                            "cf_link_id": cf_link_id or subscription.get("cf_link_id"),
                            "activated_at": subscription.get("activated_at") or now,
                            "updated_at": now,
                            "last_webhook_payload": payload,
                        }
                    },
                )
            pay_group = payment_data.get("payment_group")
            pay_mode = pay_group.replace("_", " ").title() if pay_group else "Cards / UPI / NetBanking"
            prov_ref = (
                payment_data.get("bank_reference")
                or str(payment_data.get("cf_payment_id") or order_data.get("transaction_id") or cf_link_id or "")
            )
            await db["payment_transactions"].update_one(
                {"$or": [{"order_id": canonical_id}, {"subscription_id": canonical_id}]},
                {"$set": {
                    "status": "success",
                    "payment_mode": pay_mode,
                    "provider_reference": prov_ref,
                    "completed_at": now,
                    "verified_at": now,
                    "updated_at": now
                }}
            )
            cf_tx = await db["payment_transactions"].find_one({"$or": [{"order_id": canonical_id}, {"subscription_id": canonical_id}]})
            if cf_tx and not cf_tx.get("invoice_email_sent"):
                from app.services.invoice_service import InvoiceService
                await InvoiceService.send_invoice_email(db, cf_tx)
            logger.info("Activated subscription/order %s for user %s with plan %s via webhook", canonical_id, user_id, plan_id)
            return {"success": True, "message": "Subscription / Order activated successfully"}

        elif (
            event_type in ["PAYMENT_FAILED_WEBHOOK", "SUBSCRIPTION_FAILED", "SUBSCRIPTION_CANCELLED", "SUBSCRIPTION_TERMINATED"]
            or payment_status in ["FAILED", "USER_DROPPED", "CANCELLED"]
            or sub_status in ["FAILED", "CANCELLED", "TERMINATED", "REJECTED", "EXPIRED"]
            or link_status in ["EXPIRED", "CANCELLED"]
            or (event_type == "PAYMENT_LINK_EVENT" and order_tx_status in ["FAILED", "CANCELLED", "USER_DROPPED"])
        ):
            fail_reason = (
                payment_data.get("payment_message")
                or payload.get("message")
                or (f"Payment link {link_status.lower()}" if link_status in ["EXPIRED", "CANCELLED"] else None)
                or "Payment authorization failed or cancelled"
            )
            await db["payment_subscriptions"].update_one(
                {"$or": [{"subscription_id": canonical_id}, {"order_id": canonical_id}]},
                {
                    "$set": {
                        "status": link_status or sub_status or payment_status or "FAILED",
                        "failure_reason": fail_reason,
                        "updated_at": now,
                        "last_webhook_payload": payload
                    }
                }
            )
            # Update payment_transactions and dispatch MSG91 payment failed email
            try:
                await db["payment_transactions"].update_one(
                    {"$or": [{"order_id": canonical_id}, {"subscription_id": canonical_id}], "status": {"$ne": "success"}},
                    {
                        "$set": {
                            "status": "failed",
                            "failure_reason": fail_reason,
                            "updated_at": now
                        }
                    }
                )
                from app.services.invoice_service import InvoiceService
                cf_tx = await db["payment_transactions"].find_one({"$or": [{"order_id": canonical_id}, {"subscription_id": canonical_id}]})
                if cf_tx and not cf_tx.get("payment_failed_email_sent"):
                    await InvoiceService.send_payment_failed_email(db, cf_tx, failure_reason=fail_reason)
            except Exception as mail_ex:
                logger.warning("Failed to dispatch payment failed email for Cashfree subscription %s: %s", canonical_id, mail_ex)

            return {"success": True, "message": "Order / Subscription marked as failed"}

        # Save generic webhook payload
        await db["payment_subscriptions"].update_one(
            {"$or": [{"subscription_id": canonical_id}, {"order_id": canonical_id}]},
            {
                "$set": {
                    "last_webhook_payload": payload,
                    "updated_at": now
                }
            }
        )
        return {"success": True, "message": "Webhook recorded"}

    @classmethod
    async def get_subscription_status(cls, db, subscription_id: str, current_user_id: str) -> Dict[str, Any]:
        """
        Fetches subscription / order / payment-link status from DB and syncs with Cashfree live API.
        Strictly prevents unpaid Cashfree Orders/Payment Links ("ACTIVE" state) from marking transactions as paid.
        """
        record = await db["payment_subscriptions"].find_one({
            "$or": [{"subscription_id": subscription_id}, {"order_id": subscription_id}]
        })
        if not record:
            tx_fallback = await db["payment_transactions"].find_one({
                "$or": [{"order_id": subscription_id}, {"subscription_id": subscription_id}]
            })
            if not tx_fallback:
                raise HTTPException(status_code=404, detail="Subscription or Order not found")
            if str(tx_fallback.get("user_id")) != str(current_user_id):
                raise HTTPException(status_code=403, detail="Not authorized to view this transaction")

            # If transaction was created via Finunique Payin fallback, verify with Finunique instead of Cashfree
            if str(tx_fallback.get("payment_provider") or "").lower() == "finunique":
                from app.services.payin_service import PayinService
                v_res = await PayinService.verify_payment_with_provider(db, subscription_id)
                refreshed_tx = await db["payment_transactions"].find_one({"order_id": subscription_id}) or tx_fallback
                is_paid_fin = bool(v_res.get("verified") or refreshed_tx.get("status") == "success")
                return {
                    "success": is_paid_fin,
                    "subscription_id": subscription_id,
                    "order_id": subscription_id,
                    "status": "ACTIVE" if is_paid_fin else str(refreshed_tx.get("status", "PENDING")).upper(),
                    "auth_amount": refreshed_tx.get("amount", 0.0),
                    "recurring_amount": refreshed_tx.get("amount", 0.0),
                    "amount": refreshed_tx.get("amount", 0.0),
                    "base_amount": refreshed_tx.get("base_amount"),
                    "gst_amount": refreshed_tx.get("gst_amount"),
                    "gst_rate": refreshed_tx.get("gst_rate"),
                    "plan_id": refreshed_tx.get("plan_id"),
                    "plan_name": refreshed_tx.get("plan_name"),
                    "billing_cycle": refreshed_tx.get("billing_cycle"),
                    "customer_email": refreshed_tx.get("user_email"),
                    "verified": is_paid_fin,
                    "message": v_res.get("message", "Synced Finunique payment status"),
                }

            inferred_flow = str(tx_fallback.get("gateway_flow") or "").lower()
            if not inferred_flow:
                gw_text = str(tx_fallback.get("payment_gateway") or "").lower()
                if tx_fallback.get("cf_link_id") or "link" in gw_text:
                    inferred_flow = "payment_link"
                elif tx_fallback.get("cf_order_id") or "payment gateway" in gw_text:
                    inferred_flow = "order"

            record = {
                "user_id": tx_fallback["user_id"],
                "subscription_id": subscription_id,
                "order_id": subscription_id,
                "cf_link_id": tx_fallback.get("cf_link_id"),
                "cf_subscription_id": tx_fallback.get("cf_subscription_id"),
                "gateway_flow": inferred_flow,
                "plan_id": tx_fallback.get("plan_id"),
                "plan_name": tx_fallback.get("plan_name"),
                "billing_cycle": tx_fallback.get("billing_cycle", "monthly"),
                "auth_amount": tx_fallback.get("amount", 0.0),
                "recurring_amount": tx_fallback.get("amount", 0.0),
                "base_amount": tx_fallback.get("base_amount"),
                "gst_amount": tx_fallback.get("gst_amount"),
                "gst_rate": tx_fallback.get("gst_rate"),
                "status": str(tx_fallback.get("status", "pending")).upper(),
                "customer_email": tx_fallback.get("user_email"),
            }

        if str(record.get("user_id")) != str(current_user_id):
            raise HTTPException(status_code=403, detail="Not authorized to view this subscription")

        flow = str(record.get("gateway_flow") or "").lower()
        is_link_flow = flow == "payment_link" or bool(record.get("cf_link_id"))
        is_order_flow = flow == "order"
        is_sub_flow = (
            not is_link_flow
            and not is_order_flow
            and (
                flow == "subscription"
                or bool(record.get("cf_subscription_id"))
                or str(subscription_id).startswith("SUB_")
            )
        )

        # Sync with Cashfree live API
        base_url = cls.get_base_url()
        headers = cls.get_headers()
        cf_payment_details = None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                cf_status = None

                # 1. Check Payment Links API when flow is payment_link
                if is_link_flow:
                    res_link = await client.get(f"{base_url}/links/{subscription_id}", headers=headers)
                    if res_link.status_code == 200:
                        cf_data_link = res_link.json()
                        link_stat = (cf_data_link.get("link_status") or "").upper()
                        if link_stat == "PAID":
                            cf_status = "PAID"
                            try:
                                link_orders_res = await client.get(f"{base_url}/links/{subscription_id}/orders", headers=headers)
                                if link_orders_res.status_code == 200:
                                    orders_list = link_orders_res.json()
                                    if isinstance(orders_list, list) and orders_list:
                                        paid_ord = next(
                                            (o for o in orders_list if (o.get("order_status") or "").upper() == "PAID"),
                                            orders_list[0],
                                        )
                                        cf_order_id = paid_ord.get("order_id")
                                        if cf_order_id:
                                            pay_res = await client.get(f"{base_url}/orders/{cf_order_id}/payments", headers=headers)
                                            if pay_res.status_code == 200:
                                                payments_list = pay_res.json()
                                                if isinstance(payments_list, list) and payments_list:
                                                    cf_payment_details = next(
                                                        (p for p in payments_list if (p.get("payment_status") or "").upper() == "SUCCESS"),
                                                        payments_list[0],
                                                    )
                            except Exception as link_pay_err:
                                logger.warning("Could not fetch detailed payments for link %s: %s", subscription_id, link_pay_err)
                        elif link_stat in ["EXPIRED", "CANCELLED"]:
                            cf_status = "FAILED"
                        else:
                            # Cashfree Payment Links return "ACTIVE" while still UNPAID — keep it PENDING!
                            cf_status = "PENDING"

                # 2. Check Subscriptions API ONLY when flow is truly a recurring mandate
                if not cf_status and is_sub_flow:
                    res_sub = await client.get(f"{base_url}/subscriptions/{subscription_id}", headers=headers)
                    if res_sub.status_code == 200:
                        cf_data_sub = res_sub.json()
                        sub_details = cf_data_sub.get("subscription_details") or cf_data_sub
                        sub_stat = (sub_details.get("subscription_status") or sub_details.get("status") or "").upper()
                        auth_det = sub_details.get("authorization_details") or {}
                        auth_stat = (auth_det.get("authorization_status") or "").upper()

                        if (
                            (sub_stat in ["ACTIVE", "AUTHENTICATED", "PAID", "SUCCESS"] and auth_stat not in ["PENDING", "INITIALIZED", "FAILED", "USER_DROPPED"])
                            or auth_stat in ["SUCCESS", "ACTIVE", "AUTHORIZED"]
                        ):
                            cf_status = "ACTIVE"
                        elif sub_stat in ["FAILED", "CANCELLED", "TERMINATED", "REJECTED", "EXPIRED"] or auth_stat in ["FAILED", "USER_DROPPED"]:
                            cf_status = "FAILED"
                        else:
                            cf_status = "PENDING"

                        if cf_status == "ACTIVE" and auth_det:
                            pay_method = auth_det.get("payment_method") or "AutoPay Mandate"
                            bank_ref = (
                                auth_det.get("authorization_reference")
                                or auth_det.get("payment_id")
                                or str(sub_details.get("cf_subscription_id") or "")
                            )
                            cf_payment_details = {
                                "payment_group": f"AutoPay ({pay_method.upper()})" if pay_method else "AutoPay Mandate",
                                "bank_reference": bank_ref,
                                "cf_payment_id": auth_det.get("payment_id") or sub_details.get("cf_subscription_id")
                            }

                # 3. Check Orders API (Cashfree returns order_status == "ACTIVE" while UNPAID!)
                if not cf_status:
                    res_ord = await client.get(f"{base_url}/orders/{subscription_id}", headers=headers)
                    if res_ord.status_code == 200:
                        cf_data_ord = res_ord.json()
                        order_status = (cf_data_ord.get("order_status") or "").upper()
                        if order_status == "PAID":
                            cf_status = "PAID"
                            try:
                                pay_res = await client.get(f"{base_url}/orders/{subscription_id}/payments", headers=headers)
                                if pay_res.status_code == 200:
                                    payments_list = pay_res.json()
                                    if isinstance(payments_list, list) and payments_list:
                                        cf_payment_details = next(
                                            (p for p in payments_list if (p.get("payment_status") or "").upper() == "SUCCESS"),
                                            payments_list[0]
                                        )
                            except Exception as pay_err:
                                logger.warning("Could not fetch detailed payments for order %s: %s", subscription_id, pay_err)
                        elif order_status in ["EXPIRED", "TERMINATED", "FAILED", "CANCELLED"]:
                            cf_status = "FAILED"
                        else:
                            cf_status = "PENDING"

                prev_status = record.get("status")
                if cf_status:
                    if cf_status != prev_status:
                        await db["payment_subscriptions"].update_one(
                            {"$or": [{"subscription_id": subscription_id}, {"order_id": subscription_id}]},
                            {"$set": {"status": cf_status, "updated_at": datetime.now(timezone.utc)}}
                        )
                        record["status"] = cf_status

                    paid_states = ["ACTIVE", "AUTHENTICATED", "PAID", "SUCCESS"] if is_sub_flow else ["PAID", "SUCCESS"]
                    if cf_status in paid_states:
                        plan_id_val = (record.get("plan_id") or "").upper().strip()
                        if plan_id_val in PLANS:
                            await SubscriptionService.upgrade_plan(
                                db,
                                record["user_id"],
                                plan_id_val,
                                billing_cycle=record.get("billing_cycle", "monthly"),
                                reference_id=subscription_id,
                                transaction_id=subscription_id,
                                amount=record.get("auth_amount") or record.get("recurring_amount"),
                                payment_provider="cashfree",
                            )
                            logger.info("Upgraded user %s to plan %s via Cashfree sync", record["user_id"], plan_id_val)
        except Exception as e:
            logger.warning("Could not sync live Cashfree subscription status: %s", e)

        final_paid_states = ["ACTIVE", "AUTHENTICATED", "PAID", "SUCCESS"] if is_sub_flow else ["PAID", "SUCCESS"]
        is_active = (record.get("status") in final_paid_states)
        now = datetime.now(timezone.utc)
        if is_active:
            try:
                update_fields = {
                    "status": "success",
                    "completed_at": now,
                    "verified_at": now,
                    "updated_at": now
                }
                if cf_payment_details:
                    pay_group = cf_payment_details.get("payment_group")
                    if pay_group:
                        update_fields["payment_mode"] = pay_group.replace("_", " ").title()
                    bank_ref = cf_payment_details.get("bank_reference") or str(cf_payment_details.get("cf_payment_id") or "")
                    if bank_ref:
                        update_fields["provider_reference"] = bank_ref
                    update_fields["raw_payment_details"] = cf_payment_details

                await db["payment_transactions"].update_one(
                    {"$or": [{"order_id": subscription_id}, {"subscription_id": subscription_id}]},
                    {"$set": update_fields}
                )
                cf_tx = await db["payment_transactions"].find_one({"$or": [{"order_id": subscription_id}, {"subscription_id": subscription_id}]})
                if cf_tx and not cf_tx.get("invoice_email_sent"):
                    from app.services.invoice_service import InvoiceService
                    await InvoiceService.send_invoice_email(db, cf_tx)
            except Exception as e:
                logger.warning("Could not dispatch invoice email during subscription status sync: %s", e)
        elif record.get("status") in ["FAILED", "CANCELLED", "TERMINATED", "REJECTED", "EXPIRED"]:
            try:
                fail_reason = record.get("failure_reason") or f"Payment {record.get('status', 'FAILED').lower()}"
                await db["payment_transactions"].update_one(
                    {"$or": [{"order_id": subscription_id}, {"subscription_id": subscription_id}], "status": {"$ne": "success"}},
                    {"$set": {"status": "failed", "failure_reason": fail_reason, "updated_at": now}}
                )
                from app.services.invoice_service import InvoiceService
                cf_tx = await db["payment_transactions"].find_one({"$or": [{"order_id": subscription_id}, {"subscription_id": subscription_id}]})
                if cf_tx and not cf_tx.get("payment_failed_email_sent"):
                    await InvoiceService.send_payment_failed_email(db, cf_tx, failure_reason=fail_reason)
            except Exception as e:
                logger.warning("Could not dispatch payment failed email during subscription status sync: %s", e)

        return {
            "success": is_active,
            "subscription_id": subscription_id,
            "order_id": subscription_id,
            "cf_subscription_id": record.get("cf_subscription_id"),
            "status": "ACTIVE" if is_active else record.get("status", "PENDING"),
            "auth_amount": record.get("auth_amount", record.get("recurring_amount", 0.0)),
            "recurring_amount": record.get("recurring_amount", 0.0),
            "amount": record.get("recurring_amount", record.get("auth_amount", 0.0)),
            "base_amount": record.get("base_amount"),
            "gst_rate": record.get("gst_rate"),
            "gst_percentage": record.get("gst_percentage"),
            "gst_amount": record.get("gst_amount"),
            "total_payable": record.get("total_payable") or record.get("recurring_amount"),
            "plan_id": record.get("plan_id"),
            "plan_name": record.get("plan_name"),
            "billing_cycle": record.get("billing_cycle"),
            "customer_email": record.get("customer_email"),
            "auth_status": record.get("auth_status"),
            "verified": is_active,
            "message": "Subscription is active" if is_active else f"Payment status: {record.get('status', 'PENDING')}"
        }