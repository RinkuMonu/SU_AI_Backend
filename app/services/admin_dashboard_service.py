import asyncio
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional
from bson import ObjectId

from app.core.database import get_database
from app.core.config import settings
from app.core.billing_config import PLANS


def _safe_iso(val: Any) -> Optional[str]:
    if isinstance(val, datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if val is None:
        return None
    return str(val)


def _normalize_plan_key(raw: Optional[str]) -> str:
    if not raw:
        return "FREE"
    key = str(raw).upper().strip()
    aliases = {
        "STARTER": "PRO_STARTER",
        "BASIC": "PRO_STARTER",
        "PRO_MONTHLY": "PRO_STARTER",
        "PRO": "PRO_PLUS",
        "GROWTH": "PRO_PLUS",
        "PRO_ANNUAL": "PRO_PLUS",
        "INFLUENCER": "BUSINESS_PREMIUM",
        "ENTERPRISE": "BUSINESS_PREMIUM",
        "BUSINESS_PRO": "BUSINESS",
        "TEST": "TEST_PLAN",
    }
    return aliases.get(key, key)


def _format_plan_display(raw: Optional[str]) -> str:
    if not raw:
        return "Free"
    raw_up = str(raw).upper().strip()
    if raw_up in ("", "NONE", "NULL", "FREE"):
        return "Free"
    if raw_up in ("PRO_STARTER", "STARTER", "BASIC", "PRO_MONTHLY"):
        return "Pro"
    if raw_up in ("PRO_PLUS", "GROWTH", "PRO", "PRO_ANNUAL"):
        return "Pro Plus"
    if raw_up in ("BUSINESS", "BUSINESS_PRO"):
        return "Business"
    if raw_up in ("BUSINESS_PREMIUM", "ENTERPRISE", "INFLUENCER"):
        return "Business Premium"
    if raw_up in ("TEST_PLAN", "TEST"):
        return "Test Plan"
    if raw_up == "HIRE_INFLUENCER":
        return "Marketplace"
    norm = _normalize_plan_key(raw_up)
    if norm in PLANS:
        return str(PLANS[norm].get("name", raw))
    return str(raw).replace("_", " ").title()


def _get_plan_price(raw_plan: Optional[str], billing_cycle: Optional[str] = "monthly") -> float:
    norm = _normalize_plan_key(raw_plan)
    if norm == "FREE" or norm not in PLANS:
        return 0.0
    cycle = str(billing_cycle or "monthly").lower().strip()
    cycles = PLANS[norm].get("billing_cycles", {})
    if cycle in cycles:
        return float(cycles[cycle].get("price", 0) or 0)
    return float(PLANS[norm].get("price", 0) or 0)


def _classify_plan_tier(raw_plan: Optional[str]) -> str:
    up = str(raw_plan or "").upper().strip()
    if up in ("PRO_STARTER", "STARTER", "BASIC", "PRO_MONTHLY"):
        return "Starter & Pro Plans"
    if up in ("PRO_PLUS", "GROWTH", "PRO", "PRO_ANNUAL"):
        return "Growth & Pro Plus"
    if up in ("BUSINESS", "BUSINESS_PRO", "BUSINESS_PREMIUM", "ENTERPRISE", "INFLUENCER"):
        return "Business & Enterprise"
    return "Marketplace & Other"


def _classify_gateway(tx: Dict[str, Any]) -> str:
    provider = str(tx.get("payment_provider") or "").lower()
    gateway = str(tx.get("payment_gateway") or "").lower()
    if "cashfree" in provider or "cashfree" in gateway:
        return "Cashfree Gateway"
    if "finunique" in provider or "finunique" in gateway:
        return "Finunique Payin"
    return "Direct PG / Recorded"


def _pick_best_business(existing: Optional[Dict[str, Any]], candidate: Dict[str, Any]) -> Dict[str, Any]:
    if not existing:
        return candidate
    existing_has_name = bool(existing.get("name") or existing.get("business_name") or existing.get("businessName"))
    candidate_has_name = bool(candidate.get("name") or candidate.get("business_name") or candidate.get("businessName"))
    if candidate_has_name and not existing_has_name:
        return candidate
    if existing_has_name and not candidate_has_name:
        return existing
    if str(candidate.get("_id", "")) > str(existing.get("_id", "")):
        return candidate
    return existing


class AdminDashboardService:
    @staticmethod
    async def get_total_users() -> int:
        db = get_database()
        return await db["users"].count_documents({})

    @staticmethod
    async def get_total_businesses() -> int:
        db = get_database()
        return await db["businesses"].count_documents({})

    @staticmethod
    async def get_recent_users(limit: int = 8) -> List[Dict[str, Any]]:
        enriched = await AdminDashboardService.get_enriched_users()
        non_admins = [u for u in enriched if u.get("role") != "admin"]
        target = non_admins[:limit] if non_admins else enriched[:limit]
        return [
            {
                "id": u["id"],
                "name": u.get("name") or u.get("business_name") or "Unknown",
                "email": u.get("email") or "",
                "role": u.get("role") or "businessman",
                "plan": u.get("subscription_plan") or "Free",
                "revenue": float(u.get("revenue") or 0),
                "status": "suspended" if u.get("is_active") is False else "active",
                "created_at": u.get("created_at"),
            }
            for u in target
        ]

    @staticmethod
    async def get_recent_businesses(
        limit: int = 8,
        enriched_users: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        db = get_database()
        if enriched_users is None:
            enriched_users = await AdminDashboardService.get_enriched_users()
        user_by_id = {u["id"]: u for u in enriched_users}

        cursor = db["businesses"].find(
            {"name": {"$nin": [None, "", "Unknown"]}}
        ).sort("_id", -1).limit(limit)
        named_businesses = await cursor.to_list(length=limit)

        if len(named_businesses) < limit:
            fallback_cursor = db["businesses"].find({}).sort("_id", -1).limit(limit * 2)
            extra = await fallback_cursor.to_list(length=limit * 2)
            seen_ids = {str(b["_id"]) for b in named_businesses}
            for b in extra:
                if str(b["_id"]) not in seen_ids:
                    named_businesses.append(b)
                if len(named_businesses) >= limit:
                    break

        results: List[Dict[str, Any]] = []
        for doc in named_businesses[:limit]:
            owner_id = str(
                doc.get("owner_id")
                or doc.get("ownerId")
                or doc.get("user_id")
                or doc.get("userId")
                or ""
            )
            owner = user_by_id.get(owner_id, {})
            resolved_name = (
                doc.get("name")
                or doc.get("business_name")
                or owner.get("business_name")
                or owner.get("name")
                or "Merchant Account"
            )
            raw_plan = doc.get("active_plan_id") or owner.get("raw_plan_id") or "FREE"
            results.append({
                "id": str(doc["_id"]),
                "name": resolved_name,
                "owner_id": owner_id,
                "owner_name": owner.get("fullName") or owner.get("name") or "Business Owner",
                "category": doc.get("category") or owner.get("business_category") or "General",
                "location": doc.get("location") or doc.get("city") or owner.get("city") or "India",
                "plan": _format_plan_display(raw_plan),
                "status": "suspended" if owner.get("is_active") is False else "active",
                "revenue": float(owner.get("revenue") or 0),
                "created_at": doc.get("created_at") or doc.get("updated_at") or owner.get("created_at"),
            })
        return results

    @staticmethod
    async def get_enriched_users() -> List[Dict[str, Any]]:
        db = get_database()

        users_task = db["users"].find({}, {"hashed_password": 0}).sort("_id", -1).to_list(length=1000)
        biz_task = db["businesses"].find(
            {},
            {
                "owner_id": 1,
                "ownerId": 1,
                "user_id": 1,
                "userId": 1,
                "name": 1,
                "business_name": 1,
                "businessName": 1,
                "category": 1,
                "location": 1,
                "website": 1,
                "active_plan_id": 1,
                "billing_cycle": 1,
            },
        ).to_list(length=2000)
        subs_task = db["subscriptions"].find({}).sort("_id", -1).to_list(length=5000)
        paid_tx_task = db["payment_transactions"].aggregate([
            {"$match": {"status": "success"}},
            {
                "$group": {
                    "_id": "$user_id",
                    "total_revenue": {"$sum": {"$ifNull": ["$amount", 0]}},
                    "tx_count": {"$sum": 1},
                    "last_plan_id": {"$last": "$plan_id"},
                    "last_payment_at": {"$max": "$created_at"},
                }
            },
        ]).to_list(length=2000)
        credit_deduct_task = db["credit_transactions"].aggregate([
            {"$match": {"transaction_type": "deduction"}},
            {
                "$group": {
                    "_id": "$user_id",
                    "credits_deducted": {"$sum": {"$abs": {"$ifNull": ["$amount", 0]}}},
                }
            },
        ]).to_list(length=2000)

        users, businesses, subs, paid_aggs, credit_aggs = await asyncio.gather(
            users_task, biz_task, subs_task, paid_tx_task, credit_deduct_task
        )

        biz_by_owner: Dict[str, Dict[str, Any]] = {}
        for b in businesses:
            for fk in ("owner_id", "ownerId", "user_id", "userId"):
                oid = b.get(fk)
                if oid:
                    key = str(oid)
                    biz_by_owner[key] = _pick_best_business(biz_by_owner.get(key), b)

        sub_by_user: Dict[str, Dict[str, Any]] = {}
        for s in subs:
            uid = s.get("user_id")
            if uid and str(uid) not in sub_by_user:
                sub_by_user[str(uid)] = s

        revenue_by_user: Dict[str, Dict[str, Any]] = {
            str(item["_id"]): item for item in paid_aggs if item.get("_id")
        }
        credits_deducted_by_user: Dict[str, int] = {
            str(item["_id"]): int(item.get("credits_deducted") or 0)
            for item in credit_aggs
            if item.get("_id")
        }

        enriched: List[Dict[str, Any]] = []
        for u in users:
            uid = str(u["_id"])
            doc = dict(u)
            doc["id"] = uid
            doc.pop("_id", None)

            biz = biz_by_owner.get(uid, {})
            sub = sub_by_user.get(uid, {})
            rev = revenue_by_user.get(uid, {})

            raw_plan_id = (
                sub.get("plan_id")
                or sub.get("plan")
                or biz.get("active_plan_id")
                or doc.get("plan")
                or doc.get("subscription_plan")
                or "FREE"
            )
            billing_cycle = (
                sub.get("billing_cycle")
                or biz.get("billing_cycle")
                or doc.get("billing_cycle")
                or "monthly"
            )
            credits_total = sub.get("credits_total")
            credits_remaining = sub.get("credits_remaining")
            deducted = credits_deducted_by_user.get(uid, 0)

            if credits_total is None:
                norm_key = _normalize_plan_key(raw_plan_id)
                credits_total = int(PLANS.get(norm_key, PLANS["FREE"]).get("credits", 50))
            if credits_remaining is None:
                credits_remaining = max(0, int(credits_total) - deducted)

            credits_used = max(0, int(credits_total) - int(credits_remaining), deducted)
            plan_display = _format_plan_display(raw_plan_id)
            plan_amount = _get_plan_price(raw_plan_id, billing_cycle)
            actual_revenue = round(float(rev.get("total_revenue") or 0.0), 2)

            if not doc.get("business_name") and (biz.get("name") or biz.get("business_name")):
                doc["business_name"] = biz.get("name") or biz.get("business_name")
            if not doc.get("business_category") and biz.get("category"):
                doc["business_category"] = biz.get("category")
            if not doc.get("website") and biz.get("website"):
                doc["website"] = biz.get("website")

            doc["raw_plan_id"] = str(raw_plan_id)
            doc["subscription_plan"] = plan_display
            doc["plan"] = plan_display
            doc["billing_cycle"] = str(billing_cycle).title()
            doc["plan_amount"] = plan_amount
            doc["credits_total"] = int(credits_total)
            doc["credits_remaining"] = int(credits_remaining)
            doc["credits_used"] = int(credits_used)
            doc["revenue"] = actual_revenue
            doc["paid_transactions_count"] = int(rev.get("tx_count") or 0)
            doc["subscription_status"] = sub.get("status") or "active"
            doc["created_at"] = _safe_iso(doc.get("created_at"))
            doc["updated_at"] = _safe_iso(doc.get("updated_at"))
            doc["last_login_at"] = _safe_iso(doc.get("last_login_at"))

            raw_history = doc.get("login_history")
            clean_history: List[Dict[str, Any]] = []
            if isinstance(raw_history, list):
                for entry in raw_history:
                    if isinstance(entry, dict):
                        item = dict(entry)
                        if item.get("loggedInAt") is not None:
                            item["loggedInAt"] = _safe_iso(item.get("loggedInAt"))
                        clean_history.append(item)
            doc["login_history"] = clean_history

            raw_active_dev = doc.get("active_device")
            if isinstance(raw_active_dev, dict):
                dev_copy = dict(raw_active_dev)
                if dev_copy.get("loggedInAt") is not None:
                    dev_copy["loggedInAt"] = _safe_iso(dev_copy.get("loggedInAt"))
                doc["active_device"] = dev_copy
            elif clean_history:
                doc["active_device"] = clean_history[0]
            else:
                doc["active_device"] = None

            enriched.append(doc)

        return enriched

    @staticmethod
    async def get_enriched_user_detail(user_id: str) -> Optional[Dict[str, Any]]:
        db = get_database()
        all_users = await AdminDashboardService.get_enriched_users()
        user = next((u for u in all_users if u["id"] == str(user_id)), None)
        if not user:
            return None

        txs_task = db["payment_transactions"].find({"user_id": str(user_id)}).sort("_id", -1).limit(20).to_list(length=20)
        credit_tx_task = db["credit_transactions"].find({"user_id": str(user_id)}).sort("_id", -1).limit(20).to_list(length=20)
        biz_task = db["businesses"].find(
            {"$or": [{"owner_id": str(user_id)}, {"ownerId": str(user_id)}, {"user_id": str(user_id)}]}
        ).to_list(length=10)
        ig_cnt_task = db["instagram_connections"].count_documents({"user_id": str(user_id)})
        fb_cnt_task = db["facebook_connections"].count_documents({"user_id": str(user_id)})
        li_cnt_task = db["linkedin_connections"].count_documents({"user_id": str(user_id)})

        txs, credit_txs, businesses, ig_cnt, fb_cnt, li_cnt = await asyncio.gather(
            txs_task, credit_tx_task, biz_task, ig_cnt_task, fb_cnt_task, li_cnt_task
        )

        for t in txs:
            t["id"] = str(t.pop("_id"))
            t["created_at"] = _safe_iso(t.get("created_at"))
        for ct in credit_txs:
            ct["id"] = str(ct.pop("_id"))
            ct["created_at"] = _safe_iso(ct.get("created_at"))
        for b in businesses:
            b["id"] = str(b.pop("_id"))
            b["created_at"] = _safe_iso(b.get("created_at"))

        social_connected = ig_cnt + fb_cnt + li_cnt
        if social_connected > 0:
            user["social_connections_count"] = social_connected
        user["payment_history"] = txs
        user["credit_history"] = credit_txs
        user["businesses"] = businesses
        return user

    @staticmethod
    async def get_subscription_stats() -> int:
        db = get_database()
        return await db["subscriptions"].count_documents({
            "status": "active",
            "plan_id": {"$nin": [None, "", "FREE", "free"]},
        })

    @staticmethod
    async def get_credit_stats() -> int:
        db = get_database()
        pipeline = [
            {"$match": {"transaction_type": "deduction"}},
            {"$group": {"_id": None, "total": {"$sum": {"$abs": {"$ifNull": ["$amount", 0]}}}}},
        ]
        result = await db["credit_transactions"].aggregate(pipeline).to_list(length=1)
        return int(result[0]["total"]) if result else 0

    @staticmethod
    async def get_revenue_analytics() -> Dict[str, Any]:
        db = get_database()

        status_agg_task = db["payment_transactions"].aggregate([
            {
                "$group": {
                    "_id": "$status",
                    "count": {"$sum": 1},
                    "amount": {"$sum": {"$ifNull": ["$amount", 0]}},
                    "base": {"$sum": {"$ifNull": ["$base_amount", "$amount"]}},
                    "gst": {"$sum": {"$ifNull": ["$gst_amount", 0]}},
                }
            }
        ]).to_list(length=20)

        success_txs_task = db["payment_transactions"].find(
            {"status": "success"},
            {
                "amount": 1,
                "base_amount": 1,
                "gst_amount": 1,
                "plan_id": 1,
                "payment_provider": 1,
                "payment_gateway": 1,
                "created_at": 1,
                "user_id": 1,
            },
        ).to_list(length=5000)

        users_by_month_task = db["users"].aggregate([
            {"$match": {"created_at": {"$type": "date"}}},
            {
                "$group": {
                    "_id": {"$dateToString": {"format": "%Y-%m", "date": "$created_at"}},
                    "new_users": {"$sum": 1},
                }
            },
        ]).to_list(length=36)

        ai_by_month_task = db["ai_generations"].aggregate([
            {"$match": {"created_at": {"$type": "date"}}},
            {
                "$group": {
                    "_id": {"$dateToString": {"format": "%Y-%m", "date": "$created_at"}},
                    "generations": {"$sum": 1},
                }
            },
        ]).to_list(length=36)

        sub_by_plan_task = db["subscriptions"].aggregate([
            {
                "$group": {
                    "_id": "$plan_id",
                    "count": {"$sum": 1},
                    "credits_total": {"$sum": {"$ifNull": ["$credits_total", 0]}},
                    "credits_remaining": {"$sum": {"$ifNull": ["$credits_remaining", 0]}},
                }
            }
        ]).to_list(length=30)

        status_aggs, success_txs, users_months, ai_months, sub_by_plan = await asyncio.gather(
            status_agg_task, success_txs_task, users_by_month_task, ai_by_month_task, sub_by_plan_task
        )

        status_map = {
            str(item.get("_id") or "unknown").lower(): item for item in status_aggs
        }
        total_tx = sum(int(v.get("count", 0)) for v in status_aggs)
        success_cnt = int(status_map.get("success", {}).get("count", 0))
        failed_cnt = int(status_map.get("failed", {}).get("count", 0))
        pending_cnt = int(status_map.get("pending", {}).get("count", 0))
        settled_attempts = success_cnt + failed_cnt
        payment_success_rate = round((success_cnt / settled_attempts * 100), 1) if settled_attempts > 0 else 100.0

        gross_revenue = 0.0
        base_revenue = 0.0
        gst_collected = 0.0

        tier_stats: Dict[str, Dict[str, Any]] = {}
        gw_totals: Dict[str, float] = {}
        pair_src_gw: Dict[tuple, float] = {}
        gw_to_base: Dict[str, float] = {}
        gw_to_gst: Dict[str, float] = {}
        monthly_map: Dict[str, Dict[str, Any]] = {}

        for tx in success_txs:
            amt = float(tx.get("amount") or 0.0)
            gst = float(tx.get("gst_amount") or 0.0)
            base = float(tx["base_amount"]) if tx.get("base_amount") is not None else max(0.0, amt - gst)
            # Ensure exact numerical conservation (amt = base + gst)
            if abs((base + gst) - amt) > 0.05:
                base = max(0.0, amt - gst)

            gross_revenue += amt
            base_revenue += base
            gst_collected += gst

            tier = _classify_plan_tier(tx.get("plan_id"))
            gateway = _classify_gateway(tx)

            if tier not in tier_stats:
                tier_stats[tier] = {"amount": 0.0, "count": 0}
            tier_stats[tier]["amount"] += amt
            tier_stats[tier]["count"] += 1

            gw_totals[gateway] = gw_totals.get(gateway, 0.0) + amt
            pair_src_gw[(tier, gateway)] = pair_src_gw.get((tier, gateway), 0.0) + amt
            gw_to_base[gateway] = gw_to_base.get(gateway, 0.0) + base
            gw_to_gst[gateway] = gw_to_gst.get(gateway, 0.0) + gst

            created = tx.get("created_at")
            if isinstance(created, datetime):
                mkey = created.strftime("%Y-%m")
                if mkey not in monthly_map:
                    monthly_map[mkey] = {"revenue": 0.0, "base": 0.0, "gst": 0.0, "txCount": 0, "payers": set()}
                monthly_map[mkey]["revenue"] += amt
                monthly_map[mkey]["base"] += base
                monthly_map[mkey]["gst"] += gst
                monthly_map[mkey]["txCount"] += 1
                if tx.get("user_id"):
                    monthly_map[mkey]["payers"].add(str(tx["user_id"]))

        # Build chronological monthly trend merging revenue + users + AI generations
        users_m_map = {str(u["_id"]): int(u.get("new_users", 0)) for u in users_months if u.get("_id")}
        ai_m_map = {str(a["_id"]): int(a.get("generations", 0)) for a in ai_months if a.get("_id")}
        all_months = sorted(set(monthly_map.keys()) | set(users_m_map.keys()) | set(ai_m_map.keys()))

        monthly_trend: List[Dict[str, Any]] = []
        for mkey in all_months[-12:]:
            try:
                label = datetime.strptime(mkey, "%Y-%m").strftime("%b '%y")
            except Exception:
                label = mkey
            m_data = monthly_map.get(mkey, {})
            monthly_trend.append({
                "monthKey": mkey,
                "month": label,
                "revenue": round(float(m_data.get("revenue", 0.0)), 2),
                "baseRevenue": round(float(m_data.get("base", 0.0)), 2),
                "gst": round(float(m_data.get("gst", 0.0)), 2),
                "transactions": int(m_data.get("txCount", 0)),
                "payingUsers": len(m_data.get("payers", set())),
                "users": users_m_map.get(mkey, 0),
                "aiJobs": ai_m_map.get(mkey, 0),
            })

        # Build balanced 3-stage Sankey flow from real paid transactions
        tier_colors = {
            "Starter & Pro Plans": "#8B5CF6",
            "Growth & Pro Plus": "#C084FC",
            "Business & Enterprise": "#38BDF8",
            "Marketplace & Other": "#F472B6",
        }
        gw_colors = {
            "Cashfree Gateway": "#A78BFA",
            "Finunique Payin": "#60A5FA",
            "Direct PG / Recorded": "#818CF8",
        }

        sankey_nodes: List[Dict[str, Any]] = []
        sankey_links: List[Dict[str, Any]] = []

        active_tiers = [k for k, v in tier_stats.items() if v["amount"] > 0]
        active_gws = [k for k, v in gw_totals.items() if v > 0]

        for t in active_tiers:
            sankey_nodes.append({
                "id": t,
                "label": t,
                "sub": f"{tier_stats[t]['count']} paid txns",
                "color": tier_colors.get(t, "#8B5CF6"),
            })
        for g in active_gws:
            sankey_nodes.append({
                "id": g,
                "label": g,
                "sub": "Verified settlements",
                "color": gw_colors.get(g, "#A78BFA"),
            })
        if base_revenue > 0:
            sankey_nodes.append({
                "id": "Net Base Revenue",
                "label": "Net Base Revenue",
                "sub": "Excl. GST",
                "color": "#10B981",
            })
        if gst_collected > 0:
            sankey_nodes.append({
                "id": "GST Collected",
                "label": "GST Collected (18%)",
                "sub": "Tax ledger",
                "color": "#FBBF24",
            })

        for (t, g), val in pair_src_gw.items():
            if val > 0:
                sankey_links.append({"source": t, "target": g, "value": round(val, 2)})
        for g in active_gws:
            b_val = round(gw_to_base.get(g, 0.0), 2)
            g_val = round(gw_to_gst.get(g, 0.0), 2)
            if b_val > 0:
                sankey_links.append({"source": g, "target": "Net Base Revenue", "value": b_val})
            if g_val > 0:
                sankey_links.append({"source": g, "target": "GST Collected", "value": g_val})

        paid_subs_count = sum(
            int(s.get("count", 0))
            for s in sub_by_plan
            if str(s.get("_id") or "").upper() not in ("", "FREE")
        )
        avg_order_value = round(gross_revenue / success_cnt, 2) if success_cnt > 0 else 0.0

        return {
            "gross_revenue": round(gross_revenue, 2),
            "base_revenue": round(base_revenue, 2),
            "gst_collected": round(gst_collected, 2),
            "successful_transactions": success_cnt,
            "failed_transactions": failed_cnt,
            "pending_transactions": pending_cnt,
            "total_transactions": total_tx,
            "payment_success_rate": payment_success_rate,
            "avg_order_value": avg_order_value,
            "paid_subscriptions": paid_subs_count,
            "monthly_trend": monthly_trend,
            "revenue_flow": {
                "totalRevenue": round(gross_revenue, 2),
                "netRevenue": round(base_revenue, 2),
                "gstCollected": round(gst_collected, 2),
                "nodes": sankey_nodes,
                "links": sankey_links,
            },
        }

    @staticmethod
    async def get_ai_analytics() -> Dict[str, Any]:
        db = get_database()
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        last_24h = now - timedelta(hours=24)

        (
            contents_total,
            contents_24h,
            photoshoot_total,
            photoshoot_images_total,
            photoshoot_24h,
            web_analysis_total,
            web_analysis_24h,
            web_projects_total,
            reel_jobs_total,
            reel_jobs_24h,
            ai_gen_total,
            ai_gen_24h,
            first_post_total,
            gmaps_jobs_total,
            credit_by_feature,
            ai_gen_types,
        ) = await asyncio.gather(
            db["contents"].count_documents({}),
            db["contents"].count_documents({"created_at": {"$gte": last_24h}}),
            db["photoshoot_jobs"].count_documents({}),
            db["photoshoot_images"].count_documents({}),
            db["photoshoot_jobs"].count_documents({"created_at": {"$gte": last_24h}}),
            db["website_analysis_jobs"].count_documents({}),
            db["website_analysis_jobs"].count_documents({"created_at": {"$gte": last_24h}}),
            db["website_projects"].count_documents({}),
            db["reel_jobs"].count_documents({}),
            db["reel_jobs"].count_documents({"created_at": {"$gte": last_24h}}),
            db["ai_generations"].count_documents({}),
            db["ai_generations"].count_documents({"created_at": {"$gte": last_24h}}),
            db["first_post_jobs"].count_documents({}),
            db["google_maps_onboarding_jobs"].count_documents({}),
            db["credit_transactions"].aggregate([
                {"$match": {"transaction_type": "deduction"}},
                {"$group": {"_id": "$feature", "calls": {"$sum": 1}, "credits": {"$sum": {"$abs": {"$ifNull": ["$amount", 0]}}}}},
            ]).to_list(length=50),
            db["ai_generations"].aggregate([
                {"$group": {"_id": "$generation_type", "count": {"$sum": 1}}}
            ]).to_list(length=30),
        )

        # Count items created strictly today UTC as well
        contents_today = await db["contents"].count_documents({"created_at": {"$gte": today_start}})
        credit_deduct_24h = await db["credit_transactions"].count_documents({
            "transaction_type": "deduction",
            "created_at": {"$gte": last_24h},
        })

        credit_map = {str(c["_id"]): {"calls": int(c.get("calls", 0)), "credits": int(c.get("credits", 0))} for c in credit_by_feature if c.get("_id")}
        gen_type_map = {str(g["_id"]): int(g.get("count", 0)) for g in ai_gen_types if g.get("_id")}

        total_credits_consumed = sum(v["credits"] for v in credit_map.values())

        content_credits = (
            credit_map.get("post_generation", {}).get("credits", 0)
            + credit_map.get("ai_post", {}).get("credits", 0)
            + credit_map.get("post_caption", {}).get("credits", 0)
            + credit_map.get("ai_caption", {}).get("credits", 0)
            + credit_map.get("ai_image", {}).get("credits", 0)
        )
        photoshoot_credits = (
            credit_map.get("ai_photoshoot", {}).get("credits", 0)
            + credit_map.get("ai_photoshop", {}).get("credits", 0)
        )
        reel_credits = credit_map.get("ai_reel", {}).get("credits", 0)

        website_total = web_analysis_total + web_projects_total
        onboarding_ai_total = first_post_total + gmaps_jobs_total
        total_executions = contents_total + photoshoot_total + website_total + reel_jobs_total + onboarding_ai_total
        requests_24h = max(contents_24h + photoshoot_24h + web_analysis_24h + reel_jobs_24h, credit_deduct_24h)
        max_tool_count = max(1, contents_total, photoshoot_total, website_total, reel_jobs_total, onboarding_ai_total)

        text_model = getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini")
        image_model = getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1-mini")

        tools_breakdown = [
            {
                "id": "ai-website",
                "toolName": "AI Website Builder & Brand Analyzer",
                "category": "Web & Onboarding",
                "model": text_model,
                "requestsTotal": website_total,
                "requests24h": web_analysis_24h,
                "creditsUsed": 0,
                "subMetricLabel": f"{web_projects_total} sites built",
                "status": "operational",
                "percentage": max(8, round((website_total / max_tool_count) * 100)),
            },
            {
                "id": "ai-content",
                "toolName": "AI Post, Copy & Ad Studio",
                "category": "Text & Copy",
                "model": text_model,
                "requestsTotal": contents_total,
                "requests24h": contents_24h,
                "creditsUsed": content_credits,
                "subMetricLabel": f"{ai_gen_total} tracked runs",
                "status": "operational",
                "percentage": max(8, round((contents_total / max_tool_count) * 100)),
            },
            {
                "id": "ai-photoshoot",
                "toolName": "Product Photoshoot Studio",
                "category": "Vision AI",
                "model": image_model,
                "requestsTotal": photoshoot_total,
                "requests24h": photoshoot_24h,
                "creditsUsed": photoshoot_credits,
                "subMetricLabel": f"{photoshoot_images_total:,} images",
                "status": "operational",
                "percentage": max(8, round((photoshoot_total / max_tool_count) * 100)),
            },
            {
                "id": "ai-onboarding",
                "toolName": "Google Maps & First-Post AI",
                "category": "Automation",
                "model": text_model,
                "requestsTotal": onboarding_ai_total,
                "requests24h": 0,
                "creditsUsed": 0,
                "subMetricLabel": f"{gmaps_jobs_total} GMB scans",
                "status": "operational",
                "percentage": max(8, round((onboarding_ai_total / max_tool_count) * 100)),
            },
            {
                "id": "ai-reels",
                "toolName": "Instagram Reels & Video Engine",
                "category": "Video AI",
                "model": text_model,
                "requestsTotal": reel_jobs_total,
                "requests24h": reel_jobs_24h,
                "creditsUsed": reel_credits,
                "subMetricLabel": f"{reel_credits} credits",
                "status": "operational",
                "percentage": max(5, round((reel_jobs_total / max_tool_count) * 100)),
            },
        ]

        return {
            "usage": {
                "posts_generated": gen_type_map.get("post", 0) + gen_type_map.get("caption", 0),
                "reels_generated": reel_jobs_total,
                "images_generated": photoshoot_images_total + gen_type_map.get("image", 0),
                "photoshoots_generated": photoshoot_total,
                "website_projects": web_projects_total,
                "website_analyses": web_analysis_total,
                "total_generations": ai_gen_total,
                "total_executions": total_executions,
                "requests_today": max(contents_today, credit_deduct_24h if now.hour < 12 else contents_today),
                "requests_24h": requests_24h,
                "credits_consumed": total_credits_consumed,
            },
            "tools_breakdown": tools_breakdown,
            "generation_types": gen_type_map,
            "credit_features": credit_map,
        }

    @staticmethod
    async def get_ai_usage() -> Dict[str, Any]:
        analytics = await AdminDashboardService.get_ai_analytics()
        return analytics["usage"]

    @staticmethod
    async def get_security_and_activity(limit: int = 12) -> Dict[str, Any]:
        db = get_database()

        (
            total_sessions,
            active_sessions,
            revoked_sessions,
            recent_sessions,
            failed_txs,
            role_audits,
            admin_logs,
            suspended_users,
            users_list,
        ) = await asyncio.gather(
            db["refresh_sessions"].count_documents({}),
            db["refresh_sessions"].count_documents({"isRevoked": {"$ne": True}}),
            db["refresh_sessions"].count_documents({"isRevoked": True}),
            db["refresh_sessions"].find({}).sort("_id", -1).limit(8).to_list(length=8),
            db["payment_transactions"].find({"status": "failed"}).sort("_id", -1).limit(6).to_list(length=6),
            db["role_migration_audit"].find({}).sort("_id", -1).limit(5).to_list(length=5),
            db["admin_audit_logs"].find({}).sort("_id", -1).limit(10).to_list(length=10),
            db["users"].count_documents({"is_active": False}),
            db["users"].find({}, {"name": 1, "email": 1, "active_device": 1}).to_list(length=500),
        )

        user_map = {str(u["_id"]): u for u in users_list}
        events: List[Dict[str, Any]] = []

        for log in admin_logs:
            events.append({
                "id": str(log.get("_id")),
                "timestamp": _safe_iso(log.get("timestamp") or log.get("created_at")),
                "adminName": log.get("adminName", "Admin"),
                "action": log.get("action", "Admin Security Event"),
                "category": log.get("category", "SECURITY"),
                "severity": log.get("severity", "INFO"),
                "ipAddress": log.get("ipAddress", "127.0.0.1"),
                "details": log.get("details", ""),
            })

        for tx in failed_txs:
            uid = str(tx.get("user_id") or "")
            u = user_map.get(uid, {})
            events.append({
                "id": f"tx-{tx['_id']}",
                "timestamp": _safe_iso(tx.get("created_at") or tx.get("updated_at")),
                "adminName": tx.get("user_name") or u.get("name") or u.get("email") or "Merchant",
                "action": f"Failed Payment: ₹{float(tx.get('amount') or 0):,.0f} ({tx.get('plan_name') or tx.get('plan_id') or 'Plan'})",
                "category": "BILLING",
                "severity": "WARNING",
                "ipAddress": tx.get("payment_provider") or tx.get("payment_gateway") or "Gateway",
                "details": f"Order {tx.get('order_id') or 'N/A'}",
            })

        for rs in recent_sessions:
            uid = str(rs.get("userId") or "")
            u = user_map.get(uid, {})
            is_revoked = bool(rs.get("isRevoked"))
            dev = u.get("active_device") or {}
            events.append({
                "id": f"sess-{rs['_id']}",
                "timestamp": _safe_iso(rs.get("updated_at") or rs.get("created_at")),
                "adminName": u.get("name") or u.get("email") or f"User {uid[-4:]}",
                "action": f"Session Revoked ({rs.get('revokedReason') or 'logout'})" if is_revoked else "Authenticated Refresh Session Issued",
                "category": "AUTH",
                "severity": "INFO",
                "ipAddress": dev.get("ip") or "127.0.0.1",
                "details": dev.get("device") or "Web Session",
            })

        for ra in role_audits:
            events.append({
                "id": f"audit-{ra['_id']}",
                "timestamp": _safe_iso(ra.get("migrated_at")),
                "adminName": "System Migration",
                "action": f"Role Migration: {ra.get('old_role')} -> {ra.get('new_role')}",
                "category": "USER_MANAGEMENT",
                "severity": "WARNING",
                "ipAddress": "MongoDB Audit",
                "details": f"User {ra.get('user_id')}",
            })

        events.sort(key=lambda e: str(e.get("timestamp") or ""), reverse=True)
        flagged_count = len(failed_txs) + suspended_users + len([e for e in admin_logs if e.get("severity") in ("WARNING", "CRITICAL")])

        return {
            "total_sessions": total_sessions,
            "active_sessions": active_sessions,
            "revoked_sessions": revoked_sessions,
            "suspended_users": suspended_users,
            "flagged_events_count": flagged_count,
            "events": events[:limit],
        }

    @staticmethod
    async def get_full_dashboard_overview() -> Dict[str, Any]:
        (
            enriched_users,
            total_businesses,
            active_subscriptions,
            credits_used,
            revenue_analytics,
            ai_analytics,
            security_activity,
        ) = await asyncio.gather(
            AdminDashboardService.get_enriched_users(),
            AdminDashboardService.get_total_businesses(),
            AdminDashboardService.get_subscription_stats(),
            AdminDashboardService.get_credit_stats(),
            AdminDashboardService.get_revenue_analytics(),
            AdminDashboardService.get_ai_analytics(),
            AdminDashboardService.get_security_and_activity(),
        )

        recent_businesses = await AdminDashboardService.get_recent_businesses(
            limit=10,
            enriched_users=enriched_users,
        )

        total_users = len(enriched_users)
        active_users = sum(1 for u in enriched_users if u.get("is_active") is not False)
        non_admin_users = [u for u in enriched_users if u.get("role") != "admin"]
        recent_registrations = [
            {
                "id": u["id"],
                "name": u.get("name") or u.get("business_name") or "Unknown",
                "email": u.get("email") or "",
                "role": u.get("role") or "businessman",
                "plan": u.get("subscription_plan") or "Free",
                "revenue": float(u.get("revenue") or 0),
                "status": "suspended" if u.get("is_active") is False else "active",
                "created_at": u.get("created_at"),
            }
            for u in non_admin_users[:6]
        ]

        return {
            "stats": {
                "total_users": total_users,
                "active_users": active_users,
                "total_businesses": total_businesses,
                "active_businesses": active_users,
                "active_subscriptions": active_subscriptions,
                "paid_subscriptions": revenue_analytics["paid_subscriptions"],
                "credits_used": credits_used,
                "total_revenue": revenue_analytics["gross_revenue"],
                "total_base_revenue": revenue_analytics["base_revenue"],
                "total_gst_collected": revenue_analytics["gst_collected"],
                "successful_transactions": revenue_analytics["successful_transactions"],
                "total_transactions": revenue_analytics["total_transactions"],
                "payment_success_rate": revenue_analytics["payment_success_rate"],
                "avg_order_value": revenue_analytics["avg_order_value"],
                "active_sessions": security_activity["active_sessions"],
                "flagged_events_count": security_activity["flagged_events_count"],
            },
            "ai_usage": ai_analytics["usage"],
            "recent_registrations": recent_registrations,
            "recent_businesses": recent_businesses,
            "revenue_trend": revenue_analytics["monthly_trend"],
            "revenue_flow": revenue_analytics["revenue_flow"],
            "ai_tools_breakdown": ai_analytics["tools_breakdown"],
            "security_events": security_activity["events"],
            "credit_analytics": {
                "total_credits_consumed": ai_analytics["usage"]["credits_consumed"],
                "features": ai_analytics["credit_features"],
            },
        }

    @staticmethod
    async def get_billing_overview(limit: int = 200) -> Dict[str, Any]:
        db = get_database()
        revenue_analytics, txs_docs, subs_by_plan, users_docs = await asyncio.gather(
            AdminDashboardService.get_revenue_analytics(),
            db["payment_transactions"].find({}).sort("_id", -1).limit(limit).to_list(length=limit),
            db["subscriptions"].aggregate([
                {"$match": {"status": "active"}},
                {"$group": {"_id": "$plan_id", "count": {"$sum": 1}}},
            ]).to_list(length=30),
            db["users"].find({}, {"name": 1, "email": 1, "business_name": 1}).to_list(length=1000),
        )

        user_map = {str(u["_id"]): u for u in users_docs}
        sub_count_by_norm: Dict[str, int] = {}
        for row in subs_by_plan:
            norm = _normalize_plan_key(row.get("_id"))
            sub_count_by_norm[norm] = sub_count_by_norm.get(norm, 0) + int(row.get("count", 0))

        plans_list: List[Dict[str, Any]] = []
        for idx, plan_key in enumerate(["PRO_STARTER", "PRO_PLUS", "BUSINESS", "BUSINESS_PREMIUM"], start=1):
            p = PLANS.get(plan_key, {})
            plans_list.append({
                "id": f"plan-{plan_key.lower().replace('_', '-')}",
                "planKey": plan_key,
                "planNumber": p.get("plan_tier") or f"PLAN {idx}",
                "bonusBadge": p.get("credits_badge") or "",
                "name": p.get("name") or plan_key,
                "price": float(p.get("price") or 0),
                "period": "/month",
                "description": p.get("description") or "",
                "features": p.get("highlights") or p.get("features") or [],
                "highlighted": plan_key == "PRO_PLUS",
                "activeSubscribers": sub_count_by_norm.get(plan_key, 0),
            })

        transactions: List[Dict[str, Any]] = []
        for t in txs_docs:
            uid = str(t.get("user_id") or "")
            u = user_map.get(uid, {})
            raw_status = str(t.get("status") or "pending").lower()
            mapped_status = "paid" if raw_status == "success" else (
                "refunded" if raw_status == "refunded" else (
                    "failed" if raw_status in ("failed", "cancelled", "expired") else "pending"
                )
            )
            amt = float(t.get("amount") or 0.0)
            gst = float(t.get("gst_amount") or 0.0)
            base = float(t["base_amount"]) if t.get("base_amount") is not None else max(0.0, amt - gst)
            created_dt = t.get("created_at")
            date_str = created_dt.isoformat() if isinstance(created_dt, datetime) else str(created_dt or "")
            transactions.append({
                "id": str(t["_id"]),
                "orderId": t.get("order_id") or "",
                "invoiceNumber": t.get("invoice_number") or t.get("order_id") or f"ORD-{str(t['_id'])[-6:].upper()}",
                "userId": uid,
                "userName": t.get("user_name") or u.get("business_name") or u.get("name") or "DhandaGrow Merchant",
                "userEmail": t.get("user_email") or t.get("invoice_email_recipient") or u.get("email") or "billing@dhandagrow.com",
                "planName": _format_plan_display(t.get("plan_id") or t.get("plan_name")),
                "amount": round(amt, 2),
                "baseAmount": round(base, 2),
                "tax": round(gst, 2),
                "status": mapped_status,
                "rawStatus": raw_status,
                "paymentMethod": t.get("payment_mode") or _classify_gateway(t),
                "paymentGateway": t.get("payment_gateway") or t.get("payment_provider") or "Direct PG",
                "date": date_str,
            })

        paid_subs = revenue_analytics["paid_subscriptions"]
        gross_rev = revenue_analytics["gross_revenue"]
        trend = revenue_analytics["monthly_trend"]
        latest_month_rev = trend[-1]["revenue"] if trend else gross_rev

        return {
            "plans": plans_list,
            "transactions": transactions,
            "metrics": {
                "monthlyRecurringRevenue": round(latest_month_rev, 2),
                "totalRevenue": round(gross_rev, 2),
                "totalBaseRevenue": round(revenue_analytics["base_revenue"], 2),
                "totalTax": round(revenue_analytics["gst_collected"], 2),
                "activePaidSubscribers": paid_subs,
                "successfulTransactions": revenue_analytics["successful_transactions"],
                "failedTransactions": revenue_analytics["failed_transactions"],
                "pendingTransactions": revenue_analytics["pending_transactions"],
                "paymentSuccessRate": revenue_analytics["payment_success_rate"],
                "averageRevenuePerUser": round(gross_rev / paid_subs, 2) if paid_subs > 0 else 0.0,
            },
        }

    @staticmethod
    async def record_admin_audit(payload: Dict[str, Any]) -> Dict[str, Any]:
        db = get_database()
        doc = {
            "timestamp": datetime.now(timezone.utc),
            "adminName": payload.get("adminName") or "Super Admin",
            "adminEmail": payload.get("adminEmail") or "admin@dhandagrow.com",
            "action": payload.get("action") or "Admin Action",
            "category": payload.get("category") or "SECURITY",
            "severity": payload.get("severity") or "INFO",
            "ipAddress": payload.get("ipAddress") or "127.0.0.1",
            "userAgent": payload.get("userAgent") or "Admin Console",
            "details": payload.get("details") or "",
        }
        res = await db["admin_audit_logs"].insert_one(doc)
        doc["id"] = str(res.inserted_id)
        doc.pop("_id", None)
        doc["timestamp"] = _safe_iso(doc["timestamp"])
        return doc
