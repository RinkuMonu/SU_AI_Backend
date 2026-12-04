import random
import uuid
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient

from app.core.database import close_mongo_connection, connect_to_mongo, get_database
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.services.marketplace_service import MarketplaceService

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
async def setup_db():
    connect_to_mongo()
    yield
    close_mongo_connection()


async def _create_registered_user(db, cleanup: dict, role: str, name: str):
    uid = ObjectId()
    uid_str = str(uid)
    user_doc = {
        "_id": uid,
        "name": name,
        "fullName": name,
        "email": f"mkt_{uuid.uuid4().hex[:10]}@example.com",
        "phone_number": f"+919{random.randint(10000000, 99999999)}",
        "hashed_password": get_password_hash("MarketPass@123"),
        "role": role,
        "onboardingCompleted": False,
        "onboarding_status": "not_started",
        "phone_verified": True,
        "email_verified": True,
        "created_at": datetime.now(timezone.utc),
    }
    await db["users"].insert_one(user_doc)
    cleanup["user_oids"].append(uid)
    cleanup["user_strs"].append(uid_str)
    token = create_access_token(subject=uid_str)
    return uid_str, token, user_doc


async def _cleanup(db, cleanup: dict):
    user_oids = cleanup.get("user_oids", [])
    user_strs = cleanup.get("user_strs", [])
    biz_oids = cleanup.get("biz_oids", [])
    biz_strs = [str(b) for b in biz_oids]
    hr_oids = cleanup.get("hr_oids", [])
    hr_strs = [str(h) for h in hr_oids]

    if user_oids:
        await db["users"].delete_many({"_id": {"$in": user_oids}})
    if user_strs:
        await db["influencer_profiles"].delete_many({"user_id": {"$in": user_strs}})
        await db["influencer_social_connections"].delete_many({"user_id": {"$in": user_strs}})
        await db["influencer_saved_businesses"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["influencer_activities"].delete_many({"user_id": {"$in": user_strs}})
        await db["user_notifications"].delete_many({"user_id": {"$in": user_strs}})
        await db["businesses"].delete_many({"$or": [{"owner_id": {"$in": user_strs}}, {"ownerId": {"$in": user_strs}}]})
        await db["brand_kits"].delete_many({"owner_id": {"$in": user_strs}})
        await db["collaborations"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["conversations"].delete_many(
            {"$or": [{"business_user_id": {"$in": user_strs}}, {"creator_user_id": {"$in": user_strs}}]}
        )
        await db["conversation_messages"].delete_many({"sender_id": {"$in": user_strs}})
        await db["hiring_requests"].delete_many(
            {"$or": [{"hirer_id": {"$in": user_strs}}, {"influencer_user_id": {"$in": user_strs}}]}
        )
    if biz_oids:
        await db["businesses"].delete_many({"_id": {"$in": biz_oids}})
        await db["brand_kits"].delete_many({"business_id": {"$in": biz_strs}})
        await db["influencer_shortlists"].delete_many({"business_id": {"$in": biz_strs}})
    if hr_oids:
        await db["hiring_requests"].delete_many({"_id": {"$in": hr_oids}})
        await db["collaborations"].delete_many({"hiring_request_id": {"$in": hr_strs}})


async def test_full_business_influencer_marketplace_connection_lifecycle():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "hr_oids": []}
    marker = uuid.uuid4().hex[:6]

    try:
        # ------------------------------------------------------------------
        # Step 1 & 4: Register fresh Influencer and fresh Business (incomplete)
        # ------------------------------------------------------------------
        inf_uid, inf_token, _ = await _create_registered_user(db, cleanup, role="influencer", name=f"Riya Kapoor {marker}")
        biz_uid, biz_token, _ = await _create_registered_user(db, cleanup, role="businessman", name=f"Cafe Owner {marker}")
        _, other_inf_token, _ = await _create_registered_user(db, cleanup, role="influencer", name="Stranger Creator")
        _, other_biz_token, _ = await _create_registered_user(db, cleanup, role="businessman", name="Stranger Biz")

        h_inf = {"Authorization": f"Bearer {inf_token}"}
        h_biz = {"Authorization": f"Bearer {biz_token}"}
        h_other_inf = {"Authorization": f"Bearer {other_inf_token}"}
        h_other_biz = {"Authorization": f"Bearer {other_biz_token}"}

        # Create initial incomplete business profile ("My Business", brand_kit_completed=False)
        incomplete_biz_oid = ObjectId()
        cleanup["biz_oids"].append(incomplete_biz_oid)
        await db["businesses"].insert_one(
            {
                "_id": incomplete_biz_oid,
                "owner_id": biz_uid,
                "ownerId": biz_uid,
                "name": "My Business",
                "business_name": "My Business",
                "category": "Cafés and Restaurants",
                "location": "Jaipur",
                "brand_kit_completed": False,
                "onboarding_completed": False,
                "created_at": datetime.now(timezone.utc),
            }
        )

        # Create initial incomplete influencer profile (in progress)
        inf_handle = f"riya_cafe_{marker}"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            r_step2 = await ac.patch(
                "/api/v1/influencer/onboarding/profile",
                headers=h_inf,
                json={
                    "full_name": f"Riya Kapoor {marker}",
                    "username": inf_handle,
                    "bio": "Specialty coffee & dessert content creator",
                    "location": "Jaipur",
                },
            )
            assert r_step2.status_code == 200, r_step2.text

            # Verify incomplete influencer is HIDDEN from Business discovery
            disc_before = (
                await ac.get(f"/api/v1/marketplace/discover?search={marker}", headers=h_biz)
            ).json()
            assert disc_before["data"]["items"] == []

            # Verify incomplete business is HIDDEN from Influencer discovery
            biz_disc_before = (
                await ac.get(f"/api/v1/marketplace/businesses?search={marker}", headers=h_inf)
            ).json()
            assert biz_disc_before["businesses"] == []

            # ------------------------------------------------------------------
            # Step 2 & 3: Complete Influencer Onboarding -> Verify Discovery
            # ------------------------------------------------------------------
            r_step3 = await ac.patch(
                "/api/v1/influencer/onboarding/niches",
                headers=h_inf,
                json={"niches": ["Cafés and Restaurants", "Lifestyle"]},
            )
            assert r_step3.status_code == 200, r_step3.text
            r_step5 = await ac.patch(
                "/api/v1/influencer/onboarding/goals",
                headers=h_inf,
                json={"goals": ["Brand Collaborations"]},
            )
            assert r_step5.status_code == 200, r_step5.text
            r_complete = await ac.post("/api/v1/influencer/onboarding/complete", headers=h_inf)
            assert r_complete.status_code == 200, r_complete.text

            # Add a portfolio sample + verify unverified status on registration
            await ac.post(
                "/api/v1/influencer/me/portfolio",
                headers=h_inf,
                json={"title": "Latte Art Reel", "url": "https://cdn.example.com/latte.mp4", "type": "reel"},
            )

            # Now Business can discover the completed Influencer via both endpoints
            disc_unver = (
                await ac.get(
                    f"/api/v1/marketplace/discover?search={inf_handle}&niche=Cafés and Restaurants&location=Jaipur",
                    headers=h_biz,
                )
            ).json()
            assert len(disc_unver["data"]["items"]) == 1
            inf_card = disc_unver["data"]["items"][0]
            assert inf_card["user_id"] == inf_uid
            assert inf_card["username"] == inf_handle
            assert inf_card["verification_status"] == "UNVERIFIED"  # Registration must NOT auto-verify
            assert inf_card["is_verified"] is False
            assert inf_card["follower_count"] is None  # No fabricated audience numbers when unverified
            assert inf_card["portfolio_count"] == 1
            for private_key in ["email", "phone_number", "mobile", "hashed_password", "payout_account"]:
                assert private_key not in inf_card

            # Connect OAuth Instagram with real metrics -> verified filter & metrics appear
            await db["influencer_social_connections"].insert_one(
                {
                    "user_id": inf_uid,
                    "platform": "instagram",
                    "status": "VERIFIED",
                    "platform_username": inf_handle,
                    "followers_count": 18400,
                    "connected_at": datetime.now(timezone.utc),
                }
            )
            disc_ver = (
                await ac.get(
                    f"/api/v1/influencers/discover?search={inf_handle}&verification_status=VERIFIED",
                    headers=h_biz,
                )
            ).json()
            assert len(disc_ver["data"]) == 1
            assert disc_ver["data"][0]["is_verified"] is True
            assert disc_ver["data"][0]["follower_count"] == 18400

            # Detail preview endpoint works for Business and rejects Influencer role
            detail_res = await ac.get(f"/api/v1/marketplace/influencers/{inf_uid}", headers=h_biz)
            assert detail_res.status_code == 200
            inf_forbidden = await ac.get(f"/api/v1/marketplace/discover", headers=h_inf)
            assert inf_forbidden.status_code == 403

            # ------------------------------------------------------------------
            # Step 5 & 6: Complete Business Onboarding -> Verify Discovery
            # ------------------------------------------------------------------
            await db["businesses"].update_one(
                {"_id": incomplete_biz_oid},
                {
                    "$set": {
                        "name": f"RoastCraft Cafe {marker}",
                        "business_name": f"RoastCraft Cafe {marker}",
                        "description": "Specialty coffee & pastry bar",
                        "website": "https://roastcraft.example.com",
                        "instagram": "@roastcraft.jaipur",
                        "brand_kit_completed": True,
                        "onboarding_completed": True,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            await db["users"].update_one(
                {"_id": ObjectId(biz_uid)},
                {"$set": {"onboardingCompleted": True, "onboarding_status": "completed"}},
            )

            biz_disc_after = (
                await ac.get(f"/api/v1/marketplace/businesses?search={marker}&category=Cafés and Restaurants", headers=h_inf)
            ).json()
            assert len(biz_disc_after["businesses"]) == 1
            b_card = biz_disc_after["businesses"][0]
            assert b_card["business_id"] == str(incomplete_biz_oid)
            assert b_card["verification_status"] == "UNVERIFIED"
            assert b_card["website_url"] == "https://roastcraft.example.com"
            assert b_card["social_links"]["instagram"] == "@roastcraft.jaipur"
            for secret in ["owner_id", "contact_email", "gst"]:
                assert secret not in b_card

            # ------------------------------------------------------------------
            # Step 7 & 8: Business Sends Collaboration Request + Duplicate Guard
            # ------------------------------------------------------------------
            req_payload = {
                "influencer_id": inf_uid,
                "campaign_title": f"Monsoon Cold Brew Launch {marker}",
                "campaign_description": "Launch reels for seasonal cold brew menu.",
                "deliverables": ["1 Instagram Reel", "2 Stories"],
                "proposed_budget": 10000,
                "expected_timeline": "Next 14 days",
                "additional_requirements": "Tag @roastcraft.jaipur",
            }
            create_res = await ac.post("/api/v1/marketplace/collaborations", headers=h_biz, json=req_payload)
            assert create_res.status_code == 201, create_res.text
            created_req = create_res.json()["data"]
            hr_id = created_req["id"]
            cleanup["hr_oids"].append(ObjectId(hr_id))
            assert created_req["status"] == "PENDING"
            assert created_req["proposed_budget"] == 10000.0
            assert created_req["chat_active"] is False

            # Duplicate active request for same campaign & influencer rejected (409)
            dup_res = await ac.post("/api/v1/marketplace/collaborations", headers=h_biz, json=req_payload)
            assert dup_res.status_code == 409

            # Shared visibility in BOTH panels
            biz_list = (await ac.get("/api/v1/marketplace/collaborations", headers=h_biz)).json()["data"]
            inf_list = (await ac.get("/api/v1/marketplace/collaborations", headers=h_inf)).json()["data"]
            inf_legacy_list = (await ac.get("/api/v1/influencer/collaborations", headers=h_inf)).json()["data"]
            biz_legacy_list = (await ac.get("/api/v1/business/collaborations", headers=h_biz)).json()["data"]

            assert any(r["id"] == hr_id and r["status"] == "PENDING" for r in biz_list)
            assert any(r["id"] == hr_id and r["status"] == "PENDING" for r in inf_list)
            assert any(r["id"] == hr_id and r["status"] == "PENDING" for r in inf_legacy_list)
            assert any(r["id"] == hr_id and r["status"] == "PENDING" for r in biz_legacy_list)

            # Influencer Dashboard reflects exact collaboration_requests count = 1, active_collaborations = 0
            inf_dash = (await ac.get("/api/v1/influencer/dashboard", headers=h_inf)).json()["data"]
            assert inf_dash["collaboration_requests_count"] == 1
            assert inf_dash["active_collaborations_count"] == 0

            # Chat is blocked while PENDING (both marketplace & direct conversation endpoints)
            locked_chat = await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/chat", headers=h_inf)
            assert locked_chat.status_code == 403
            locked_direct = await ac.post(
                "/api/v1/chats/conversations",
                headers=h_biz,
                json={"target_user_id": inf_uid, "collaboration_id": hr_id},
            )
            assert locked_direct.status_code == 403

            # Step 11 check: Initial notifications created for both Influencer and Business
            inf_notifs = (await ac.get("/api/v1/influencer/notifications", headers=h_inf)).json()
            biz_notifs = (await ac.get("/api/v1/notifications", headers=h_biz)).json()
            assert inf_notifs["unread_count"] == 1
            assert biz_notifs["unread_count"] == 1

            # ------------------------------------------------------------------
            # Step 9 & 10: Negotiation + Acceptance + Shared Status Lifecycle
            # ------------------------------------------------------------------
            # Influencer submits counterproposal -> NEGOTIATION
            neg_res = await ac.put(
                f"/api/v1/marketplace/collaborations/{hr_id}/respond",
                headers=h_inf,
                json={
                    "action": "negotiate",
                    "proposed_budget": 12500,
                    "proposed_terms": "Includes raw footage rights for 30 days.",
                    "note": "Can deliver within 10 days for ₹12,500.",
                },
            )
            assert neg_res.status_code == 200, neg_res.text
            neg_data = neg_res.json()["data"]
            assert neg_data["status"] == "NEGOTIATION"
            assert neg_data["proposed_budget"] == 12500.0
            assert neg_data["awaiting_response_from"] == "business"
            assert neg_data["negotiation_round"] == 1

            # Business sees counterproposal & accepts -> ACCEPTED
            biz_view = (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}", headers=h_biz)).json()["data"]
            assert biz_view["status"] == "NEGOTIATION"
            assert biz_view["counterproposal"]["proposed_budget"] == 12500.0

            accept_res = await ac.put(
                f"/api/v1/marketplace/collaborations/{hr_id}/business-respond",
                headers=h_biz,
                json={"action": "accept", "note": "Deal confirmed at ₹12,500!"},
            )
            assert accept_res.status_code == 200, accept_res.text
            acc_data = accept_res.json()["data"]
            assert acc_data["status"] == "ACCEPTED"
            assert acc_data["agreed_budget"] == 12500.0
            assert acc_data["chat_active"] is True
            assert acc_data["conversation_id"] is not None
            conv_id = acc_data["conversation_id"]

            # Influencer dashboard now shows 1 active collaboration and 0 pending requests
            inf_dash_acc = (await ac.get("/api/v1/influencer/dashboard", headers=h_inf)).json()["data"]
            assert inf_dash_acc["active_collaborations_count"] == 1
            assert inf_dash_acc["collaboration_requests_count"] == 0

            # ------------------------------------------------------------------
            # Step 12: Chat Access After Acceptance + No Duplicate Conversations
            # ------------------------------------------------------------------
            chat1 = (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/chat", headers=h_inf)).json()["data"]
            chat2 = (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/chat", headers=h_biz)).json()["data"]
            assert chat1["id"] == conv_id and chat2["id"] == conv_id
            conv_count = await db["conversations"].count_documents({"collaboration_id": hr_id})
            assert conv_count == 1

            send_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{hr_id}/messages",
                headers=h_inf,
                json={"message": "Excited to get started on the Cold Brew Reel!"},
            )
            assert send_res.status_code == 200, send_res.text
            msgs_res = (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/messages", headers=h_biz)).json()["data"]
            assert any("Cold Brew Reel" in m["text"] for m in msgs_res)

            # Authorization check: Stranger users get 403 on request detail, respond, and chat
            assert (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}", headers=h_other_inf)).status_code == 403
            assert (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/chat", headers=h_other_biz)).status_code == 403
            assert (await ac.get(f"/api/v1/chats/conversations/{conv_id}/messages", headers=h_other_inf)).status_code == 403

            # Transition ACCEPTED -> IN_PROGRESS -> COMPLETED
            in_prog = await ac.patch(
                f"/api/v1/marketplace/collaborations/{hr_id}/status",
                headers=h_inf,
                json={"status": "IN_PROGRESS", "note": "Shooting reel today"},
            )
            assert in_prog.status_code == 200 and in_prog.json()["data"]["status"] == "IN_PROGRESS"

            # Influencer cannot mark COMPLETED directly (Business/Admin only)
            inf_complete_try = await ac.patch(
                f"/api/v1/marketplace/collaborations/{hr_id}/status",
                headers=h_inf,
                json={"status": "COMPLETED"},
            )
            assert inf_complete_try.status_code == 403

            comp_res = await ac.put(
                f"/api/v1/marketplace/collaborations/{hr_id}/business-respond",
                headers=h_biz,
                json={"action": "complete", "note": "Deliverables verified!"},
            )
            assert comp_res.status_code == 200 and comp_res.json()["data"]["status"] == "COMPLETED"

            # Terminal state transition blocked (COMPLETED -> PENDING = 400)
            bad_reopen = await ac.patch(
                f"/api/v1/marketplace/collaborations/{hr_id}/status",
                headers=h_biz,
                json={"status": "PENDING"},
            )
            assert bad_reopen.status_code == 400

            # ------------------------------------------------------------------
            # Test Decline & Cancel + Suspended Influencer Visibility Exclusion
            # ------------------------------------------------------------------
            req2_res = await ac.post(
                "/api/v1/marketplace/collaborations",
                headers=h_biz,
                json={
                    "influencer_id": inf_uid,
                    "campaign_title": f"Bakery Pastry Showcase {marker}",
                    "deliverables": ["2 Stories"],
                    "proposed_budget": 4000,
                },
            )
            assert req2_res.status_code == 201
            hr2_id = req2_res.json()["data"]["id"]
            cleanup["hr_oids"].append(ObjectId(hr2_id))

            dec_res = await ac.put(
                f"/api/v1/marketplace/collaborations/{hr2_id}/respond",
                headers=h_inf,
                json={"action": "decline", "note": "Booked this week."},
            )
            assert dec_res.status_code == 200 and dec_res.json()["data"]["status"] == "DECLINED"
            assert (await ac.get(f"/api/v1/marketplace/collaborations/{hr2_id}/chat", headers=h_biz)).status_code == 403

            # Suspended influencer is excluded from discovery
            await db["users"].update_one({"_id": ObjectId(inf_uid)}, {"$set": {"is_suspended": True}})
            disc_suspended = (
                await ac.get(f"/api/v1/marketplace/discover?search={inf_handle}", headers=h_biz)
            ).json()
            assert disc_suspended["data"]["items"] == []

            # Duplicate notification emission check (re-emitting same rev dedupe_key keeps count constant)
            before_count = await db["user_notifications"].count_documents({"user_id": inf_uid})
            await MarketplaceService._emit_collaboration_notifications(
                hr_doc=await db["hiring_requests"].find_one({"_id": ObjectId(hr_id)}),
                event_label="completed",
                inf_title="Duplicate test",
                inf_msg="Duplicate test",
                biz_title="Duplicate test",
                biz_msg="Duplicate test",
                db=db,
            )
            after_count = await db["user_notifications"].count_documents({"user_id": inf_uid})
            assert after_count == before_count
    finally:
        await _cleanup(db, cleanup)

