import io
import random
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient

from app.core.database import close_mongo_connection, connect_to_mongo, get_database
from app.core.security import create_access_token, get_password_hash
from app.main import app

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
async def setup_db():
    connect_to_mongo()
    yield
    close_mongo_connection()


async def _create_user(db, cleanup: dict, role: str, name: str):
    uid = ObjectId()
    uid_str = str(uid)
    await db["users"].insert_one(
        {
            "_id": uid,
            "name": name,
            "fullName": name,
            "email": f"cw_{uuid.uuid4().hex[:10]}@example.com",
            "phone_number": f"+919{random.randint(10000000, 99999999)}",
            "hashed_password": get_password_hash("CollabPass@123"),
            "role": role,
            "onboardingCompleted": True,
            "onboarding_status": "completed",
            "phone_verified": True,
            "email_verified": True,
            "created_at": datetime.now(timezone.utc),
        }
    )
    cleanup["user_oids"].append(uid)
    cleanup["user_strs"].append(uid_str)
    return uid_str, create_access_token(subject=uid_str)


async def _cleanup(db, cleanup: dict):
    user_oids = cleanup.get("user_oids", [])
    user_strs = cleanup.get("user_strs", [])
    biz_oids = cleanup.get("biz_oids", [])
    hr_oids = cleanup.get("hr_oids", [])
    hr_strs = [str(h) for h in hr_oids]

    if user_oids:
        await db["users"].delete_many({"_id": {"$in": user_oids}})
    if user_strs:
        await db["influencer_profiles"].delete_many({"user_id": {"$in": user_strs}})
        await db["influencer_activities"].delete_many({"user_id": {"$in": user_strs}})
        await db["user_notifications"].delete_many({"user_id": {"$in": user_strs}})
        await db["conversations"].delete_many(
            {"$or": [{"business_user_id": {"$in": user_strs}}, {"creator_user_id": {"$in": user_strs}}]}
        )
        await db["conversation_messages"].delete_many({"sender_id": {"$in": user_strs}})
        await db["collaborations"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["influencer_earnings"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["content_submissions"].delete_many({"influencer_id": {"$in": user_strs}})
        await db["hiring_requests"].delete_many(
            {"$or": [{"hirer_id": {"$in": user_strs}}, {"influencer_user_id": {"$in": user_strs}}]}
        )
    if biz_oids:
        await db["businesses"].delete_many({"_id": {"$in": biz_oids}})
    if hr_oids:
        await db["hiring_requests"].delete_many({"_id": {"$in": hr_oids}})
        await db["collaborations"].delete_many({"hiring_request_id": {"$in": hr_strs}})
    for folder in cleanup.get("upload_dirs", []):
        shutil.rmtree(folder, ignore_errors=True)


async def test_collaboration_management_and_campaign_tracking_lifecycle():
    db = get_database()
    cleanup = {"user_oids": [], "user_strs": [], "biz_oids": [], "hr_oids": [], "upload_dirs": []}
    marker = uuid.uuid4().hex[:6]

    try:
        biz_uid, biz_token = await _create_user(db, cleanup, role="businessman", name=f"Luxe Studio {marker}")
        inf_uid, inf_token = await _create_user(db, cleanup, role="influencer", name=f"Meera Nair {marker}")
        _, stranger_token = await _create_user(db, cleanup, role="influencer", name="Unauthorized User")

        h_biz = {"Authorization": f"Bearer {biz_token}"}
        h_inf = {"Authorization": f"Bearer {inf_token}"}
        h_stranger = {"Authorization": f"Bearer {stranger_token}"}

        biz_oid = ObjectId()
        cleanup["biz_oids"].append(biz_oid)
        await db["businesses"].insert_one(
            {
                "_id": biz_oid,
                "owner_id": biz_uid,
                "ownerId": biz_uid,
                "name": f"Luxe Fashion {marker}",
                "business_name": f"Luxe Fashion {marker}",
                "category": "Fashion and Boutiques",
                "city": "Delhi",
                "brand_kit_completed": True,
                "onboarding_completed": True,
                "created_at": datetime.now(timezone.utc),
            }
        )
        await db["influencer_profiles"].insert_one(
            {
                "user_id": inf_uid,
                "full_name": f"Meera Nair {marker}",
                "username": f"meera_{marker}",
                "niches": ["Fashion and Boutiques"],
                "location": "Delhi",
                "onboarding_status": "COMPLETED",
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            }
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # 1. Create & accept a collaboration request
            create_res = await ac.post(
                "/api/v1/marketplace/collaborations",
                headers=h_biz,
                json={
                    "influencer_id": inf_uid,
                    "campaign_title": f"Festive Couture Drop {marker}",
                    "campaign_description": "Launch showcase across reels & product photography.",
                    "deliverables": ["Instagram Reel"],
                    "proposed_budget": 15000,
                    "expected_timeline": "10 Days",
                },
            )
            assert create_res.status_code == 201, create_res.text
            hr_id = create_res.json()["data"]["id"]
            cleanup["hr_oids"].append(ObjectId(hr_id))

            acc_res = await ac.put(
                f"/api/v1/marketplace/collaborations/{hr_id}/respond",
                headers=h_inf,
                json={"action": "accept", "note": "Accepted!"},
            )
            assert acc_res.status_code == 200
            collab_id = acc_res.json()["data"]["collaboration_id"]
            cleanup["upload_dirs"].append(Path("uploads") / "collaborations" / collab_id)
            cleanup["upload_dirs"].append(Path("uploads") / "collaborations" / hr_id)

            # 2. Both parties open the same shared workspace
            ws_biz = (await ac.get(f"/api/v1/business/collaborations/{collab_id}", headers=h_biz)).json()["data"]
            ws_inf = (await ac.get(f"/api/v1/marketplace/collaborations/{hr_id}/workspace", headers=h_inf)).json()["data"]
            assert ws_biz["collaboration_id"] == ws_inf["collaboration_id"] == collab_id
            assert ws_biz["campaign_title"] == ws_inf["campaign_title"] == f"Festive Couture Drop {marker}"
            assert ws_biz["agreed_budget"] == 15000.0
            assert ws_biz["status"] == ws_inf["status"] == "ACCEPTED"
            assert len(ws_biz["deliverable_items"]) == 1
            first_deliv_id = ws_biz["deliverable_items"][0]["id"]

            # Unauthorized user cannot open workspace
            assert (await ac.get(f"/api/v1/marketplace/collaborations/{collab_id}/workspace", headers=h_stranger)).status_code == 403

            # 3. Business sets start_date & upcoming deadline (36 hours ahead)
            now = datetime.now(timezone.utc)
            dl_soon = (now + timedelta(hours=36)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            start_iso = (now - timedelta(hours=24)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

            # Invalid date & deadline < start rejected (400)
            bad_date = await ac.patch(
                f"/api/v1/marketplace/collaborations/{collab_id}/deadline",
                headers=h_biz,
                json={"deadline": "not-a-date"},
            )
            assert bad_date.status_code == 400
            early_dl = await ac.patch(
                f"/api/v1/marketplace/collaborations/{collab_id}/deadline",
                headers=h_biz,
                json={"start_date": dl_soon, "deadline": start_iso},
            )
            assert early_dl.status_code == 400

            dl_res = await ac.patch(
                f"/api/v1/marketplace/collaborations/{collab_id}/deadline",
                headers=h_biz,
                json={"start_date": start_iso, "deadline": dl_soon, "reason": "Festive launch window"},
            )
            assert dl_res.status_code == 200, dl_res.text
            assert dl_res.json()["data"]["deadline_info"]["is_upcoming"] is True

            # Check upcoming deadlines endpoint + idempotent deadline notifications
            up_res = (await ac.get("/api/v1/marketplace/collaborations/deadlines/upcoming", headers=h_inf)).json()
            assert up_res["total"] >= 1
            assert any(item["collaboration_id"] == collab_id and item["is_upcoming"] is True for item in up_res["items"])

            # 4. Business adds a 2nd deliverable ("Product Photography") with past due_date to test overdue tracking
            past_due = (now - timedelta(hours=6)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            deliv2_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/deliverables",
                headers=h_biz,
                json={
                    "title": "Lookbook Product Photography",
                    "type": "Product Photography",
                    "description": "5 high-res flat-lay product shots",
                    "platform": "Instagram",
                    "due_date": past_due,
                },
            )
            assert deliv2_res.status_code == 201, deliv2_res.text
            second_deliv_id = deliv2_res.json()["data"]["id"]

            # Influencer cannot add deliverables (403)
            inf_add_try = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/deliverables",
                headers=h_inf,
                json={"title": "Unauthorized Deliverable", "type": "Custom"},
            )
            assert inf_add_try.status_code == 403

            # Overdue deliverable is tracked cleanly
            delivs_after = (await ac.get(f"/api/v1/marketplace/collaborations/{collab_id}/deliverables", headers=h_inf)).json()
            assert delivs_after["total"] == 2
            assert any(o["id"] == second_deliv_id for o in delivs_after["overdue_deliverables"])

            # 5. Supporting file upload validation (.exe blocked -> 400, .png allowed -> 200)
            bad_upload = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/upload",
                headers=h_inf,
                files={"file": ("malware.exe", io.BytesIO(b"MZ123"), "application/octet-stream")},
            )
            assert bad_upload.status_code == 400

            good_upload = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/upload",
                headers=h_inf,
                files={"file": ("preview.png", io.BytesIO(b"\x89PNG\r\n\x1a\nfakeimage"), "image/png")},
            )
            assert good_upload.status_code == 200, good_upload.text
            uploaded_meta = good_upload.json()["data"]

            # 6. Influencer starts progress (CONTENT_PENDING) and submits v1 for deliverable 1
            prog_cp = await ac.patch(
                f"/api/v1/marketplace/collaborations/{collab_id}/progress",
                headers=h_inf,
                json={"status": "CONTENT_PENDING", "note": "Editing reel draft"},
            )
            assert prog_cp.status_code == 200 and prog_cp.json()["data"]["status"] == "CONTENT_PENDING"

            sub1_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions",
                headers=h_inf,
                json={
                    "deliverable_id": first_deliv_id,
                    "content_type": "reel",
                    "media_url": "https://cdn.example.com/couture-reel-v1.mp4",
                    "supporting_files": [uploaded_meta],
                    "caption": "Festive couture showcase!",
                    "notes": "Draft v1 with upbeat audio",
                },
            )
            assert sub1_res.status_code == 201, sub1_res.text
            sub1 = sub1_res.json()["data"]
            assert sub1["version"] == 1
            assert sub1["status"] == "SUBMITTED"
            assert sub1["is_revision"] is False

            # Business sees SUBMITTED status and submission
            ws_after_sub = (await ac.get(f"/api/v1/business/collaborations/{collab_id}", headers=h_biz)).json()["data"]
            assert ws_after_sub["status"] == "SUBMITTED"

            # 7. Business moves to UNDER_REVIEW, then requests revisions
            ur_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/{sub1['id']}/review",
                headers=h_biz,
                json={"action": "under_review", "feedback": "Checking color grading now."},
            )
            assert ur_res.status_code == 200
            assert ur_res.json()["status"] == "UNDER_REVIEW"

            # Empty feedback on request_revision rejected (400)
            bad_rev = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/{sub1['id']}/review",
                headers=h_biz,
                json={"action": "request_revision", "feedback": ""},
            )
            assert bad_rev.status_code == 400

            rev_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/{sub1['id']}/review",
                headers=h_biz,
                json={"action": "request_revision", "feedback": "Brighten product closeup frames in first 3 seconds."},
            )
            assert rev_res.status_code == 200, rev_res.text
            assert rev_res.json()["status"] == "REVISION_REQUESTED"

            # 8. Influencer resubmits v2 for deliverable 1 (submission history preserves v1 & v2)
            sub2_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions",
                headers=h_inf,
                json={
                    "deliverable_id": first_deliv_id,
                    "content_type": "reel",
                    "media_url": "https://cdn.example.com/couture-reel-v2.mp4",
                    "notes": "Updated lighting in intro per feedback.",
                },
            )
            assert sub2_res.status_code == 201, sub2_res.text
            sub2 = sub2_res.json()["data"]
            assert sub2["version"] == 2
            assert sub2["is_revision"] is True

            # Submit content for deliverable 2 as well
            sub_d2_res = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions",
                headers=h_inf,
                json={
                    "deliverable_id": second_deliv_id,
                    "content_type": "image",
                    "media_url": "https://cdn.example.com/lookbook-flatlay.jpg",
                    "notes": "5 flatlay photos attached.",
                },
            )
            assert sub_d2_res.status_code == 201
            sub_d2 = sub_d2_res.json()["data"]

            subs_history = (await ac.get(f"/api/v1/business/collaborations/{collab_id}/submissions", headers=h_biz)).json()["data"]
            assert len(subs_history) == 3

            # 9. Business approves deliverable 1 -> campaign stays IN_PROGRESS until deliverable 2 also approved
            app1 = await ac.post(
                f"/api/v1/marketplace/collaborations/{collab_id}/submissions/{sub2['id']}/review",
                headers=h_biz,
                json={"action": "approve", "feedback": "Lighting looks great!"},
            )
            assert app1.status_code == 200
            assert app1.json()["status"] == "IN_PROGRESS"

            # Business approves deliverable 2 -> all deliverables approved -> status moves to APPROVED
            app2 = await ac.put(
                f"/api/v1/business/collaborations/submissions/{sub_d2['id']}/review",
                headers=h_biz,
                json={"action": "approve", "feedback": "Sharp flatlay shots!"},
            )
            assert app2.status_code == 200
            assert app2.json()["data"]["workspace"]["status"] == "APPROVED"
            assert app2.json()["data"]["workspace"]["progress"]["approved_deliverables"] == 2

            # 10. Business completes the campaign -> both dashboards & activity history reflect COMPLETED
            comp_res = await ac.patch(
                f"/api/v1/marketplace/collaborations/{collab_id}/progress",
                headers=h_biz,
                json={"status": "COMPLETED", "note": "Campaign successfully delivered."},
            )
            assert comp_res.status_code == 200
            comp_ws = comp_res.json()["data"]
            assert comp_ws["status"] == "COMPLETED"
            assert comp_ws["progress"]["percentage"] == 100

            # Verify consistent COMPLETED status in BOTH dashboards
            biz_colls = (await ac.get("/api/v1/business/collaborations", headers=h_biz)).json()["data"]
            inf_colls = (await ac.get("/api/v1/influencer/collaborations", headers=h_inf)).json()["data"]
            assert any(c["id"] == collab_id and c.get("canonical_status", c.get("status", "")).upper() == "COMPLETED" for c in biz_colls)
            assert any(c.get("collaboration_id") == collab_id and c.get("status", "").upper() == "COMPLETED" for c in inf_colls)

            inf_dash = (await ac.get("/api/v1/influencer/dashboard", headers=h_inf)).json()["data"]
            assert inf_dash["statistics"]["completed_collaborations"] == 1
            assert inf_dash["statistics"]["active_collaborations"] == 0

            # Verify activity timeline captures all lifecycle events
            act_res = (await ac.get(f"/api/v1/marketplace/collaborations/{collab_id}/activity?limit=50", headers=h_inf)).json()
            ev_types = {e["event_type"] for e in act_res["items"]}
            for expected_ev in [
                "collaboration_accepted",
                "deadline_updated",
                "deliverable_added",
                "content_submitted",
                "review_started",
                "revision_requested",
                "revision_submitted",
                "deliverable_approved",
                "campaign_completed",
            ]:
                assert expected_ev in ev_types, f"Missing expected activity event: {expected_ev}"

            # Verify notifications delivered to both users
            inf_notif_res = (await ac.get("/api/v1/influencer/notifications?limit=30", headers=h_inf)).json()
            biz_notif_res = (await ac.get("/api/v1/notifications?limit=30", headers=h_biz)).json()
            inf_ntypes = {n["type"] for n in inf_notif_res["notifications"]}
            biz_ntypes = {n["type"] for n in biz_notif_res["notifications"]}
            assert "new_deliverable_assigned" in inf_ntypes
            assert "revision_requested" in inf_ntypes
            assert "deliverable_approved" in inf_ntypes
            assert "campaign_completed" in inf_ntypes
            assert "content_submitted" in biz_ntypes
            assert "revision_submitted" in biz_ntypes
            assert "campaign_completed" in biz_ntypes
    finally:
        await _cleanup(db, cleanup)
