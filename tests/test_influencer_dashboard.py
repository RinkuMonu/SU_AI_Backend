import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient

from app.core.database import close_mongo_connection, connect_to_mongo, get_database
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.services.influencer_dashboard_service import InfluencerDashboardService

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
async def setup_db():
    connect_to_mongo()
    yield
    close_mongo_connection()


async def _create_test_user(db, cleanup: dict, role: str = "influencer", name: str = "Test Creator", username: str = ""):
    uid = ObjectId()
    uid_str = str(uid)
    user_doc = {
        "_id": uid,
        "name": name,
        "fullName": name,
        "username": username,
        "email": f"test_inf_{uuid.uuid4().hex[:10]}@example.com",
        "phone_number": f"+919{random.randint(10000000, 99999999)}",
        "hashed_password": get_password_hash("TestPass@123"),
        "role": role,
        "phone_verified": True,
        "email_verified": True,
        "created_at": datetime.now(timezone.utc),
    }
    await db["users"].insert_one(user_doc)
    cleanup["user_oids"].append(uid)
    cleanup["user_strs"].append(uid_str)
    token = create_access_token(subject=uid_str)
    return uid_str, token, user_doc


async def _cleanup_records(db, cleanup: dict):
    user_strs = cleanup.get("user_strs", [])
    user_oids = cleanup.get("user_oids", [])
    biz_oids = cleanup.get("biz_oids", [])
    biz_strs = [str(b) for b in biz_oids]
    camp_oids = cleanup.get("camp_oids", [])

    if user_oids:
        await db["users"].delete_many({"_id": {"$in": user_oids}})
    if user_strs:
        await db["influencer_profiles"].delete_many({"user_id": {"$in": user_strs}})
        await db["influencer_social_connections"].delete_many({"user_id": {"$in": user_strs}})
        await db["influencer_saved_businesses"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["influencer_activities"].delete_many({"user_id": {"$in": user_strs}})
        await db["user_notifications"].delete_many({"user_id": {"$in": user_strs}})
        await db["collaborations"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["campaign_applications"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["hiring_requests"].delete_many(
            {"$or": [{"influencer_user_id": {"$in": user_strs}}, {"influencer_id": {"$in": user_strs}}]}
        )
        await db["influencer_earnings"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["marketplace_payouts"].delete_many({"influencer_id": {"$in": user_strs}})
    if biz_oids:
        await db["businesses"].delete_many({"_id": {"$in": biz_oids}})
        await db["brand_kits"].delete_many({"business_id": {"$in": biz_strs}})
    if camp_oids:
        await db["campaigns"].delete_many({"_id": {"$in": camp_oids}})
        await db["influencer_campaigns"].delete_many({"_id": {"$in": camp_oids}})


async def test_auth_and_role_enforcement():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        _, biz_token, _ = await _create_test_user(db, cleanup, role="businessman", name="Business Owner")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # Unauthenticated requests -> 401
            for path in [
                "/api/v1/influencer/dashboard",
                "/api/v1/influencer/dashboard/summary",
                "/api/v1/influencer/profile/me",
                "/api/v1/influencer/saved-businesses",
                "/api/v1/influencer/notifications",
                "/api/v1/influencer/activity",
                "/api/v1/influencer/earnings",
            ]:
                res = await ac.get(path)
                assert res.status_code == 401, f"{path} should return 401 unauthenticated, got {res.status_code}"

            # Business role calling influencer-only endpoints -> 403
            headers = {"Authorization": f"Bearer {biz_token}"}
            for path in [
                "/api/v1/influencer/dashboard",
                "/api/v1/influencer/dashboard/summary",
                "/api/v1/influencer/profile/me",
                "/api/v1/influencer/saved-businesses",
                "/api/v1/influencer/notifications",
                "/api/v1/influencer/earnings",
            ]:
                res = await ac.get(path, headers=headers)
                assert res.status_code == 403, f"{path} should reject non-influencer with 403, got {res.status_code}"
    finally:
        await _cleanup_records(db, cleanup)


async def test_new_influencer_empty_dashboard_and_zero_stats():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        _, token, _ = await _create_test_user(db, cleanup, role="influencer", name="Fresh Creator")
        headers = {"Authorization": f"Bearer {token}"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            dash_res = await ac.get("/api/v1/influencer/dashboard", headers=headers)
            assert dash_res.status_code == 200, dash_res.text
            dash_data = dash_res.json()["data"]

            assert dash_data["verification_status"] == "UNVERIFIED"
            assert dash_data["active_collaborations_count"] == 0
            assert dash_data["collaboration_requests_count"] == 0
            assert dash_data["earnings"]["total_earnings"] == 0.0
            assert dash_data["earnings"]["pending_payout"] == 0.0
            assert dash_data["statistics"]["active_collaborations"] == 0
            assert dash_data["statistics"]["collaboration_requests"] == 0
            assert dash_data["statistics"]["total_earnings"] == 0.0
            assert dash_data["recent_activity"] == []
            assert dash_data["unread_notifications_count"] == 0
            # No fake 25000 followers or 4.2 engagement or fake brand opportunities
            assert dash_data["performance_metrics"]["total_reach"] == 0
            assert dash_data["performance_metrics"]["engagement_rate"] == 0.0
            for offer in dash_data["available_brand_offers"]:
                assert not str(offer["id"]).startswith("plat_opp_")

            sum_res = await ac.get("/api/v1/influencers/dashboard/summary", headers=headers)
            assert sum_res.status_code == 200, sum_res.text
            summary = sum_res.json()
            assert summary["profile"]["name"] == "Fresh Creator"
            assert summary["profile"]["verification_status"] == "UNVERIFIED"
            assert summary["statistics"]["active_collaborations"] == 0
            assert summary["statistics"]["total_earnings"] == 0
    finally:
        await _cleanup_records(db, cleanup)


async def test_profile_updates_partial_preservation_username_uniqueness_and_portfolio():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        handle1 = f"creator_one_{uuid.uuid4().hex[:6]}"
        handle2 = f"creator_two_{uuid.uuid4().hex[:6]}"
        uid1, token1, _ = await _create_test_user(db, cleanup, role="influencer", name="Creator One", username=handle1)
        _, token2, _ = await _create_test_user(db, cleanup, role="influencer", name="Creator Two", username=handle2)

        h1 = {"Authorization": f"Bearer {token1}"}
        h2 = {"Authorization": f"Bearer {token2}"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # 1. Update Creator One's full details
            update_res = await ac.put(
                "/api/v1/influencer/profile/me",
                headers=h1,
                json={
                    "name": "Aarav Sharma",
                    "username": handle1,
                    "bio": "Lifestyle and cafe reviewer in Jaipur.",
                    "location": "Jaipur, Rajasthan",
                    "niches": ["Cafés and Restaurants", "Travel"],
                    "profile_image": "https://cdn.example.com/aarav.jpg",
                    "banner_image": "https://cdn.example.com/aarav-banner.jpg",
                },
            )
            assert update_res.status_code == 200, update_res.text
            prof = update_res.json()["data"]
            assert prof["full_name"] == "Aarav Sharma"
            assert prof["username"] == handle1
            assert prof["location"] == "Jaipur, Rajasthan"
            assert prof["niches"] == ["Cafés and Restaurants", "Travel"]
            assert prof["profile_image"] == "https://cdn.example.com/aarav.jpg"
            assert prof["banner_image"] == "https://cdn.example.com/aarav-banner.jpg"

            # 2. Partial update with empty/None fields must NOT wipe saved bio/location/niches
            partial_res = await ac.patch(
                "/api/v1/influencer/profile/me",
                headers=h1,
                json={"bio": "", "location": None, "niches": [], "gender": "Male"},
            )
            assert partial_res.status_code == 200, partial_res.text
            p2 = partial_res.json()["data"]
            assert p2["bio"] == "Lifestyle and cafe reviewer in Jaipur."
            assert p2["location"] == "Jaipur, Rajasthan"
            assert p2["niches"] == ["Cafés and Restaurants", "Travel"]
            assert p2["gender"] == "Male"

            # 3. Username uniqueness enforcement across users
            conflict_res = await ac.put(
                "/api/v1/influencer/profile/me",
                headers=h2,
                json={"username": handle1},
            )
            assert conflict_res.status_code == 400

            # 4. Completion endpoint before & after adding portfolio + OAuth verification
            comp1 = (await ac.get("/api/v1/influencer/profile/completion", headers=h1)).json()
            assert comp1["breakdown"]["bio"] is True
            assert comp1["breakdown"]["location"] is True
            assert comp1["breakdown"]["selected_niches"] is True
            assert comp1["breakdown"]["portfolio"] is False
            assert comp1["breakdown"]["social_account_connection_status"] is False
            assert comp1["completion_percentage"] == 75  # 6/8 fields

            # Add portfolio item
            port_res = await ac.post(
                "/api/v1/influencer/me/portfolio",
                headers=h1,
                json={"title": "Cafe Reel", "url": "https://cdn.example.com/reel1.mp4", "type": "reel"},
            )
            assert port_res.status_code == 200, port_res.text
            item_id = port_res.json()["item"]["id"]
            assert port_res.json()["completion_percentage"] == 88  # 7/8 fields

            # GET portfolio
            list_port = await ac.get("/api/v1/influencer/me/portfolio", headers=h1)
            assert list_port.status_code == 200
            assert list_port.json()["total"] == 1

            # OAuth connection -> VERIFIED & 100% completion
            await db["influencer_social_connections"].insert_one(
                {
                    "user_id": uid1,
                    "platform": "instagram",
                    "status": "VERIFIED",
                    "platform_username": handle1,
                    "connected_at": datetime.now(timezone.utc),
                }
            )
            ver_res = (await ac.get("/api/v1/influencer/profile/verification-status", headers=h1)).json()
            assert ver_res["verification_status"] == "VERIFIED"
            assert ver_res["is_social_verified"] is True
            assert "instagram" in ver_res["connected_platforms"]

            comp2 = (await ac.get("/api/v1/influencer/profile/completion", headers=h1)).json()
            assert comp2["completion_percentage"] == 100

            # Delete portfolio item & verify recalculation + persistence
            del_port = await ac.delete(f"/api/v1/influencer/me/portfolio/{item_id}", headers=h1)
            assert del_port.status_code == 200
            assert del_port.json()["completion_percentage"] == 88

            # Update banner image endpoint + clear
            ban_res = await ac.post(
                "/api/v1/influencer/profile/banner",
                headers=h1,
                json={"banner_image": "https://cdn.example.com/new-banner.jpg"},
            )
            assert ban_res.status_code == 200
            assert ban_res.json()["data"]["banner_image"] == "https://cdn.example.com/new-banner.jpg"

            clear_ban = await ac.delete("/api/v1/influencer/profile/banner", headers=h1)
            assert clear_ban.status_code == 200
            assert clear_ban.json()["data"]["banner_image"] is None

            # Persistence re-fetch
            refetch = (await ac.get("/api/v1/influencer/profile/me", headers=h1)).json()["data"]
            assert refetch["full_name"] == "Aarav Sharma"
            assert refetch["bio"] == "Lifestyle and cafe reviewer in Jaipur."
            assert refetch["verification_status"] == "VERIFIED"
    finally:
        await _cleanup_records(db, cleanup)


async def test_dashboard_statistics_earnings_and_deduplication():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        uid, token, _ = await _create_test_user(db, cleanup, role="influencer", name="Stats Creator")
        headers = {"Authorization": f"Bearer {token}"}
        now = datetime.now(timezone.utc)

        # Create real collaborations with mixed statuses
        await db["collaborations"].insert_many(
            [
                # Active collaborations (count = 2)
                {"influencer_id": uid, "status": "active", "agreed_price": 5000, "title": "Active 1", "created_at": now},
                {"influencer_id": uid, "status": "in_progress", "agreed_price": 7500, "title": "Active 2", "created_at": now},
                # Excluded from active (pending, declined, cancelled)
                {"influencer_id": uid, "status": "pending", "agreed_price": 4000, "title": "Pending 1", "created_at": now},
                {"influencer_id": uid, "status": "declined", "agreed_price": 3000, "title": "Declined 1", "created_at": now},
                {"influencer_id": uid, "status": "cancelled", "agreed_price": 2000, "title": "Cancelled 1", "payment_status": "cancelled", "created_at": now},
                # Completed & paid (count as earnings = 12000)
                {"influencer_id": uid, "status": "completed", "agreed_price": 12000, "payment_status": "paid", "title": "Done Paid", "created_at": now},
                # Completed but payment failed -> must NOT count toward earnings
                {"influencer_id": uid, "status": "completed", "agreed_price": 9000, "payment_status": "failed", "title": "Done Failed", "created_at": now},
            ]
        )

        # Additional verified earning & pending/failed earnings
        await db["influencer_earnings"].insert_many(
            [
                {"influencer_id": uid, "amount": 8000, "status": "paid", "created_at": now},
                {"influencer_id": uid, "amount": 3500, "status": "pending", "created_at": now},
                {"influencer_id": uid, "amount": 1500, "status": "failed", "created_at": now},
            ]
        )

        # Collaboration requests awaiting influencer response + duplicate campaign request
        camp_id_dup = str(ObjectId())
        await db["hiring_requests"].insert_many(
            [
                {"influencer_user_id": uid, "status": "pending_influencer_response", "title": "Invite 1", "created_at": now},
                {"influencer_id": uid, "status": "invited", "title": "Invite 2", "created_at": now},
                # Cancelled hiring request must NOT count
                {"influencer_user_id": uid, "status": "cancelled", "title": "Cancelled Invite", "created_at": now},
            ]
        )
        await db["campaign_applications"].insert_many(
            [
                {"influencer_id": uid, "campaign_id": camp_id_dup, "business_id": "biz_x", "status": "invited", "created_at": now},
                {"influencer_id": uid, "campaign_id": camp_id_dup, "business_id": "biz_x", "status": "invited", "created_at": now},
            ]
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            dash_res = await ac.get("/api/v1/influencer/dashboard", headers=headers)
            assert dash_res.status_code == 200, dash_res.text
            d = dash_res.json()["data"]

            assert d["active_collaborations_count"] == 2
            assert d["statistics"]["active_collaborations"] == 2
            # 2 hiring requests + 1 deduplicated campaign invitation = 3
            assert d["collaboration_requests_count"] == 3
            assert d["statistics"]["collaboration_requests"] == 3
            # 12000 (completed paid collab) + 8000 (paid influencer_earnings) = 20000
            assert d["earnings"]["total_earnings"] == 20000.0
            assert d["statistics"]["total_earnings"] == 20000.0

            # Also verify fixed /influencer/earnings endpoint never adds pending to total_earned
            earn_res = await ac.get("/api/v1/influencer/earnings", headers=headers)
            assert earn_res.status_code == 200, earn_res.text
            summary = earn_res.json()["data"]["summary"]
            assert summary["total_paid"] == 20000.0
            assert summary["total_earned"] == 20000.0
    finally:
        await _cleanup_records(db, cleanup)


async def test_recommended_and_saved_businesses_lifecycle():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        uid, token, _ = await _create_test_user(db, cleanup, role="influencer", name="Biz Browser")
        headers = {"Authorization": f"Bearer {token}"}
        marker = uuid.uuid4().hex[:6]

        cafe_oid = ObjectId()
        fashion_oid = ObjectId()
        deleted_oid = ObjectId()
        private_oid = ObjectId()
        cleanup["biz_oids"].extend([cafe_oid, fashion_oid, deleted_oid, private_oid])

        await db["businesses"].insert_many(
            [
                {
                    "_id": cafe_oid,
                    "business_name": f"BeanCraft Cafe {marker}",
                    "category": "Cafés and Restaurants",
                    "city": "Jaipur",
                    "description": "Specialty artisan coffee roasters",
                    "owner_id": "secret_owner_1",
                    "contact_email": "owner@beancraft.in",
                    "contact_phone": "+919999999999",
                    "gst": "08ABCDE1234F1Z5",
                    "brand_kit_completed": True,
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "_id": fashion_oid,
                    "business_name": f"LoomHaus Boutique {marker}",
                    "category": "Fashion and Boutiques",
                    "city": "Mumbai",
                    "description": "Handwoven apparel studio",
                    "owner_id": "secret_owner_2",
                    "brand_kit_completed": True,
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "_id": deleted_oid,
                    "business_name": f"Closed Gym {marker}",
                    "category": "Fitness and Gyms",
                    "is_deleted": True,
                    "created_at": datetime.now(timezone.utc),
                },
                {
                    "_id": private_oid,
                    "business_name": f"Hidden Salon {marker}",
                    "category": "Beauty and Salons",
                    "visibility": "private",
                    "created_at": datetime.now(timezone.utc),
                },
            ]
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # Filter by category & search
            rec_res = await ac.get(
                f"/api/v1/influencer/recommended-businesses?category=Cafés and Restaurants&search={marker}",
                headers=headers,
            )
            assert rec_res.status_code == 200, rec_res.text
            rec_data = rec_res.json()["data"]
            assert len(rec_data["businesses"]) == 1
            card = rec_data["businesses"][0]
            assert card["business_id"] == str(cafe_oid)
            assert card["is_saved"] is False
            # Private fields must NEVER be exposed
            for secret_key in ["owner_id", "contact_email", "contact_phone", "gst"]:
                assert secret_key not in card

            # Invalid business_id -> 400; missing business -> 404
            bad_save = await ac.post("/api/v1/influencer/saved-businesses/not-an-oid", headers=headers)
            assert bad_save.status_code == 400
            missing_save = await ac.post(f"/api/v1/influencer/saved-businesses/{ObjectId()}", headers=headers)
            assert missing_save.status_code == 404

            # Save business + duplicate save prevention
            s1 = await ac.post(f"/api/v1/influencer/saved-businesses/{cafe_oid}", headers=headers)
            assert s1.status_code == 200
            assert s1.json()["saved"] is True
            assert s1.json()["already_saved"] is False

            s2 = await ac.post(f"/api/v1/influencer/saved-businesses/{cafe_oid}", headers=headers)
            assert s2.status_code == 200
            assert s2.json()["already_saved"] is True

            # Verify DB has only 1 saved record
            saved_count = await db["influencer_saved_businesses"].count_documents(
                {"influencer_id": uid, "business_id": str(cafe_oid)}
            )
            assert saved_count == 1

            # Status + saved list + recommended is_saved flag
            st_res = await ac.get(f"/api/v1/influencer/saved-businesses/{cafe_oid}/status", headers=headers)
            assert st_res.status_code == 200 and st_res.json()["saved"] is True

            list_saved = await ac.get("/api/v1/influencer/saved-businesses", headers=headers)
            assert list_saved.status_code == 200
            assert list_saved.json()["total"] == 1
            assert list_saved.json()["businesses"][0]["business_id"] == str(cafe_oid)

            rec_after = await ac.get(
                f"/api/v1/influencer/recommended-businesses?search={marker}",
                headers=headers,
            )
            cards_by_id = {b["business_id"]: b for b in rec_after.json()["businesses"]}
            assert cards_by_id[str(cafe_oid)]["is_saved"] is True
            assert str(deleted_oid) not in cards_by_id
            assert str(private_oid) not in cards_by_id

            # Remove saved business
            del_res = await ac.delete(f"/api/v1/influencer/saved-businesses/{cafe_oid}", headers=headers)
            assert del_res.status_code == 200
            assert del_res.json()["removed"] is True

            # Re-deleting returns 404
            del_again = await ac.delete(f"/api/v1/influencer/saved-businesses/{cafe_oid}", headers=headers)
            assert del_again.status_code == 404
    finally:
        await _cleanup_records(db, cleanup)


async def test_activity_pagination_and_notifications_ownership():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "camp_oids": []}
    try:
        uid_a, token_a, _ = await _create_test_user(db, cleanup, role="influencer", name="Creator Alpha")
        uid_b, token_b, _ = await _create_test_user(db, cleanup, role="influencer", name="Creator Beta")
        h_a = {"Authorization": f"Bearer {token_a}"}
        h_b = {"Authorization": f"Bearer {token_b}"}

        # Create idempotent notifications (calling twice with same dedupe_key must not duplicate)
        n1 = await InfluencerDashboardService.create_notification_idempotent(
            user_id=uid_a,
            notif_type="collaboration_invite",
            title="New Collaboration Invite",
            message="BeanCraft invited you to a campaign.",
            dedupe_key="invite:101",
            db=db,
        )
        n1_dup = await InfluencerDashboardService.create_notification_idempotent(
            user_id=uid_a,
            notif_type="collaboration_invite",
            title="New Collaboration Invite",
            message="BeanCraft invited you to a campaign.",
            dedupe_key="invite:101",
            db=db,
        )
        n2 = await InfluencerDashboardService.create_notification_idempotent(
            user_id=uid_a,
            notif_type="payout_credited",
            title="Payout Credited",
            message="₹8,000 credited to your account.",
            dedupe_key="payout:202",
            db=db,
        )
        assert n1["id"] == n1_dup["id"]

        # Record 3 sequential activities
        t0 = datetime.now(timezone.utc) - timedelta(minutes=10)
        await InfluencerDashboardService.record_activity(
            user_id=uid_a,
            activity_type="profile_updated",
            title="Act 1",
            description="Oldest activity",
            created_at=t0,
            db=db,
        )
        await InfluencerDashboardService.record_activity(
            user_id=uid_a,
            activity_type="portfolio_updated",
            title="Act 2",
            description="Newest activity",
            created_at=t0 + timedelta(minutes=5),
            db=db,
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # Activity newest-first & paginated
            act_p1 = (await ac.get("/api/v1/influencer/activity?page=1&limit=2", headers=h_a)).json()
            assert act_p1["total"] >= 4
            assert len(act_p1["items"]) == 2
            assert act_p1["has_more"] is True
            # Verify monotonic descending timestamp ordering
            assert act_p1["items"][0]["timestamp"] >= act_p1["items"][1]["timestamp"]

            # Notifications list & unread count
            unread_res = (await ac.get("/api/v1/influencer/notifications/unread-count", headers=h_a)).json()
            assert unread_res["unread_count"] == 2

            notif_list = (await ac.get("/api/v1/influencer/notifications?page=1&limit=10", headers=h_a)).json()
            assert notif_list["total"] == 2
            assert notif_list["unread_count"] == 2

            # Cross-user ownership enforcement -> 403 for Creator B
            cross_detail = await ac.get(f"/api/v1/influencer/notifications/{n1['id']}", headers=h_b)
            assert cross_detail.status_code == 403
            cross_read = await ac.patch(f"/api/v1/influencer/notifications/{n1['id']}/read", headers=h_b)
            assert cross_read.status_code == 403

            # Invalid notification id -> 400
            bad_id = await ac.patch("/api/v1/influencer/notifications/invalid_oid/read", headers=h_a)
            assert bad_id.status_code == 400

            # Creator A marks n1 read -> persists in DB
            mark_one = await ac.patch(f"/api/v1/influencer/notifications/{n1['id']}/read", headers=h_a)
            assert mark_one.status_code == 200
            assert mark_one.json()["notification"]["is_read"] is True
            assert mark_one.json()["unread_count"] == 1

            # Mark all read -> unread_count = 0
            mark_all = await ac.post("/api/v1/influencer/notifications/read-all", headers=h_a)
            assert mark_all.status_code == 200
            assert mark_all.json()["unread_count"] == 0

            # Detail confirms read_at persisted
            detail = (await ac.get(f"/api/v1/influencer/notifications/{n2['id']}", headers=h_a)).json()["notification"]
            assert detail["is_read"] is True
            assert detail["read_at"] is not None
    finally:
        await _cleanup_records(db, cleanup)

