"""Marketplace Bilateral Agreement, Fee/Escrow, Wallet & Admin Oversight Service."""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import HRFlowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.database import get_database
from app.services.influencer_dashboard_service import InfluencerDashboardService, to_iso, utc_now

logger = logging.getLogger(__name__)

PLATFORM_SERVICE_FEE_INR = 200.0
PLATFORM_FEE_GST_RATE = 0.18
PLATFORM_FEE_TAX_INR = 36.0
PLATFORM_TOTAL_FEE_INR = 236.0


def _safe_pdf_text(text: Any) -> str:
    """Sanitize plain data values for standard Helvetica PDF XML paragraphs."""
    s = str(text if text is not None else "")
    s = (
        s.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\xa0", " ")
        .replace("₹", "Rs. ")
        .replace("—", "-")
        .replace("–", "-")
        .replace("•", "*")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("…", "...")
    )
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    # Strip any accidental raw HTML tags that may already exist in stored strings
    s = re.sub(r"</?(b|strong|i|em|u|br|p|div|span)\b[^>]*>", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_pdf_dt(value: Any, date_only: bool = False, fallback: str = "-") -> str:
    """Format ISO timestamps or datetimes cleanly for executive legal PDFs."""
    if not value:
        return _safe_pdf_text(fallback)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.strftime("%d %b %Y") if date_only else dt.strftime("%d %b %Y, %H:%M UTC")
    raw = str(value).strip()
    if not raw:
        return _safe_pdf_text(fallback)
    try:
        iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso_candidate)
        if date_only or ("T" not in raw and len(raw) <= 10):
            return dt.strftime("%d %b %Y")
        return dt.strftime("%d %b %Y, %H:%M UTC")
    except Exception:
        return _safe_pdf_text(raw)


def _wrap_hash_html(value: Any, chunk: int = 32) -> str:
    """Wrap long SHA-256 digests cleanly across lines without overflowing cells."""
    clean = _safe_pdf_text(value or "-")
    if clean == "-" or len(clean) <= chunk:
        return clean
    parts = [clean[i : i + chunk] for i in range(0, len(clean), chunk)]
    return "<br/>".join(parts)


def _decode_pdf_image(data_uri: Any, max_w: float = 130.0, max_h: float = 38.0) -> Optional[Image]:
    """Safely decode a base64 signature or brand PNG/JPEG into a bounded ReportLab Image."""
    if not data_uri or not isinstance(data_uri, str):
        return None
    raw = data_uri.strip()
    if "," in raw and raw.lower().startswith("data:image"):
        raw = raw.split(",", 1)[1]
    if len(raw) < 32:
        return None
    try:
        img_bytes = base64.b64decode(raw, validate=False)
        img_buf = io.BytesIO(img_bytes)
        try:
            from PIL import Image as PILImage  # type: ignore

            with PILImage.open(img_buf) as im:
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    bg = PILImage.new("RGB", im.size, (255, 255, 255))
                    rgba = im.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[3])
                    im_final = bg
                else:
                    im_final = im.convert("RGB")
                w_px, h_px = im_final.size
                if w_px <= 0 or h_px <= 0:
                    return None
                out = io.BytesIO()
                im_final.save(out, format="PNG")
                out.seek(0)
                scale = min(max_w / float(w_px), max_h / float(h_px))
                return Image(out, width=max(1.0, w_px * scale), height=max(1.0, h_px * scale))
        except ImportError:
            img_buf.seek(0)
            return Image(img_buf, width=max_w, height=max_h, kind="proportional")
    except Exception:
        return None


def _resolve_brand_logo(max_w: float = 28.0, max_h: float = 28.0) -> Optional[Image]:
    """Load DhandaGrow AI brand icon cleanly if present on disk."""
    try:
        root_dir = Path(__file__).resolve().parents[3]
        candidates = [
            root_dir / "SU_AI_Frontend" / "public" / "images" / "dhandagrow-brand-icon.png",
            Path(__file__).resolve().parents[2] / "static" / "dhandagrow-brand-icon.png",
        ]
        for path in candidates:
            if path.is_file():
                from PIL import Image as PILImage  # type: ignore

                with PILImage.open(path) as im:
                    w_px, h_px = im.size
                    if w_px <= 0 or h_px <= 0:
                        continue
                    out = io.BytesIO()
                    im.save(out, format="PNG")
                    out.seek(0)
                    scale = min(max_w / float(w_px), max_h / float(h_px))
                    return Image(out, width=w_px * scale, height=h_px * scale)
    except Exception:
        return None
    return None


def _build_legal_clauses(deliverables: List[str], revision_req: str) -> List[Dict[str, str]]:
    deliv_text = ", ".join(deliverables) if deliverables else "Agreed promotional deliverables"
    rev_text = revision_req or "Up to 2 creative revisions included (5-day acceptance policy)."
    return [
        {
            "clause_title": "1. Scope of Work, Deliverables & Specifications",
            "clause_text": (
                f"The Creator agrees to produce, edit, and publish the designated deliverables ({deliv_text}) "
                "adhering strictly to Brand objectives, guidelines, and timeline."
            ),
        },
        {
            "clause_title": "2. Commercial License, Reposting & Exclusivity",
            "clause_text": (
                "Creator retains creator attribution rights while granting the Brand an exclusive, worldwide, "
                "royalty-free, 12-month commercial license to repost, boost, and run digital advertisements "
                "using the deliverables."
            ),
        },
        {
            "clause_title": "3. Content Approvals, Revisions & Review Deadlines",
            "clause_text": (
                f"{rev_text} Revisions must be requested within 5 business days of deliverable submission, "
                "otherwise content is deemed approved."
            ),
        },
        {
            "clause_title": "4. Mandatory Advertising Disclosures (ASCI & FTC)",
            "clause_text": (
                "The Creator must visibly label all published deliverables with '#ad', '#sponsored', or official "
                "platform partnership tags in full compliance with ASCI and FTC guidelines."
            ),
        },
        {
            "clause_title": "5. Confidentiality, Non-Disclosure & DPDP Act",
            "clause_text": (
                "Both parties agree to treat negotiated commercial compensation, unreleased product briefs, and "
                "strategic campaign data as strictly confidential under the Digital Personal Data Protection Act, 2023."
            ),
        },
        {
            "clause_title": "6. Mutual Responsibilities of Both Parties",
            "clause_text": (
                "Creator shall maintain brand safety and professional standards. Brand agrees to supply approved "
                "product samples, assets, and brief instructions in a timely manner."
            ),
        },
        {
            "clause_title": "7. Cancellation, Termination & Force Majeure",
            "clause_text": (
                "Either party may terminate upon mutual written agreement. Unjustified creator default entitles "
                "Brand to 100% platform escrow refund. Neither party is liable for verifiable force majeure delays."
            ),
        },
        {
            "clause_title": "8. Limitation of Liability & Platform Escrow",
            "clause_text": (
                "Total liability of either party shall not exceed the total contract value. Deposited funds are held "
                "in secure SevenUnique AI Escrow and released upon deliverable verification."
            ),
        },
        {
            "clause_title": "9. Dispute Resolution, Applicable Law & Jurisdiction",
            "clause_text": (
                "This Agreement is governed by the laws of India. Disputes are subject to binding platform arbitration "
                "under the Arbitration and Conciliation Act, 1996 with jurisdiction in Jaipur, India."
            ),
        },
        {
            "clause_title": "10. Electronic Signature Consent & IT Act 2000",
            "clause_text": (
                "Execution of this agreement via electronic signature constitutes legally binding assent under "
                "Section 10A of the Information Technology Act, 2000."
            ),
        },
    ]


class MarketplaceAgreementService:
    """Manages agreements, electronic signatures, PDF export, escrow payments, and admin oversight."""

    @staticmethod
    async def find_hiring_request(request_id: str, database: Any) -> Optional[Dict[str, Any]]:
        raw = str(request_id or "").strip()
        if not raw:
            return None
        or_clauses: List[Dict[str, Any]] = [
            {"hiring_request_id": raw},
            {"request_id": raw},
            {"collaboration_id": raw},
        ]
        if ObjectId.is_valid(raw):
            or_clauses.insert(0, {"_id": ObjectId(raw)})
        hr = await database["hiring_requests"].find_one({"$or": or_clauses})
        if hr:
            return hr

        # Fallback: check collaborations collection and materialize/resolve linked hiring request
        collab_or: List[Dict[str, Any]] = [{"collaboration_id": raw}, {"hiring_request_id": raw}]
        if ObjectId.is_valid(raw):
            collab_or.insert(0, {"_id": ObjectId(raw)})
        collab = await database["collaborations"].find_one({"$or": collab_or})
        if collab and collab.get("hiring_request_id"):
            hr = await MarketplaceAgreementService.find_hiring_request(str(collab["hiring_request_id"]), database)
            if hr:
                return hr
        return None

    @staticmethod
    async def resolve_or_hydrate_from_collab(request_id: str, database: Any) -> Optional[Dict[str, Any]]:
        hr = await MarketplaceAgreementService.find_hiring_request(request_id, database)
        if hr:
            return hr

        raw = str(request_id or "").strip()
        if not raw:
            return None

        # Check collaborations collection without hiring_request_id and hydrate an equivalent hr record
        collab_or: List[Dict[str, Any]] = [{"collaboration_id": raw}]
        if ObjectId.is_valid(raw):
            collab_or.insert(0, {"_id": ObjectId(raw)})
        collab = await database["collaborations"].find_one({"$or": collab_or})
        if collab:
            now = utc_now()
            cid = str(collab["_id"])
            biz_id = str(collab.get("business_id") or "")
            hirer_id = str(collab.get("hirer_id") or "")
            if not hirer_id and biz_id and ObjectId.is_valid(biz_id):
                biz_doc = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
                if biz_doc:
                    hirer_id = str(biz_doc.get("owner_id") or biz_doc.get("ownerId") or biz_doc.get("user_id") or "")

            inf_uid = str(collab.get("influencer_id") or "")
            budget = float(collab.get("agreed_price") or collab.get("budget") or collab.get("payout_amount") or 0.0)
            return {
                "_id": collab["_id"],
                "hiring_request_id": str(collab.get("application_id") or cid),
                "request_id": cid,
                "collaboration_id": cid,
                "application_id": collab.get("application_id"),
                "business_id": biz_id,
                "hirer_id": hirer_id,
                "business_name": collab.get("brand_name") or collab.get("business_name") or "Brand Partner",
                "influencer_id": inf_uid,
                "influencer_user_id": inf_uid,
                "influencer_name": collab.get("influencer_name") or "Creator",
                "influencer_username": collab.get("influencer_username") or "creator",
                "campaign_title": collab.get("campaign_name") or collab.get("title") or "Brand Collaboration",
                "campaign_name": collab.get("campaign_name") or collab.get("title") or "Brand Collaboration",
                "campaign_description": collab.get("description") or "Sponsored creator collaboration campaign.",
                "campaign_objectives": collab.get("description") or "Sponsored creator collaboration campaign.",
                "deliverables": collab.get("deliverables") or ["1 Dedicated Post"],
                "social_platform": "Instagram",
                "proposed_compensation": budget,
                "agreed_budget": budget,
                "start_date": to_iso(collab.get("start_date"))[:10] if collab.get("start_date") else utc_now().date().isoformat(),
                "end_date": to_iso(collab.get("deadline"))[:10] if collab.get("deadline") else (utc_now() + timedelta(days=14)).date().isoformat(),
                "status": str(collab.get("canonical_status") or collab.get("status") or "ACCEPTED"),
                "created_at": collab.get("created_at") or now,
                "updated_at": now,
            }

        # Fallback 3: influencer_campaigns collection (from quick invite / AI pitch)
        if ObjectId.is_valid(raw):
            ic = await database["influencer_campaigns"].find_one({"_id": ObjectId(raw)})
            if ic:
                cid = str(ic["_id"])
                biz_id = str(ic.get("business_id") or "")
                hirer_id = ""
                biz_name = "Brand Partner"
                if biz_id and ObjectId.is_valid(biz_id):
                    biz_doc = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
                    if biz_doc:
                        hirer_id = str(biz_doc.get("owner_id") or biz_doc.get("ownerId") or biz_doc.get("user_id") or "")
                        biz_name = biz_doc.get("business_name") or biz_doc.get("name") or biz_name
                inf_uid = str(ic.get("influencer_id") or "")
                budget = float(ic.get("budget") or 0.0)
                raw_msg = str(ic.get("ai_pitch_message") or "")
                title = ic.get("campaign_title") or ic.get("title") or "Brand Collaboration"
                return {
                    "_id": ic["_id"],
                    "hiring_request_id": cid,
                    "request_id": cid,
                    "business_id": biz_id,
                    "hirer_id": hirer_id,
                    "business_name": biz_name,
                    "influencer_id": inf_uid,
                    "influencer_user_id": inf_uid,
                    "campaign_title": title,
                    "campaign_name": title,
                    "campaign_description": raw_msg or "Sponsored creator collaboration campaign.",
                    "campaign_objectives": raw_msg or "Sponsored creator collaboration campaign.",
                    "deliverables": ic.get("deliverables") or ["1 Dedicated Post"],
                    "social_platform": "Instagram",
                    "proposed_compensation": budget,
                    "agreed_budget": budget,
                    "start_date": utc_now().date().isoformat(),
                    "end_date": (utc_now() + timedelta(days=14)).date().isoformat(),
                    "status": str(ic.get("status") or "pending"),
                    "created_at": ic.get("created_at") or utc_now(),
                    "updated_at": utc_now(),
                }

        # Fallback 4: campaign_applications collection (when influencer applies via Opportunities/Brand Deals)
        app_or: List[Dict[str, Any]] = [{"_id": raw}, {"id": raw}]
        if ObjectId.is_valid(raw):
            app_or.insert(0, {"_id": ObjectId(raw)})
        app_doc = await database["campaign_applications"].find_one({"$or": app_or})
        if app_doc:
            aid = str(app_doc["_id"])
            biz_id = str(app_doc.get("business_id") or "")
            hirer_id = ""
            biz_name = "Partner Business"
            if biz_id and ObjectId.is_valid(biz_id):
                biz_doc = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
                if biz_doc:
                    hirer_id = str(biz_doc.get("owner_id") or biz_doc.get("ownerId") or biz_doc.get("user_id") or biz_doc.get("userId") or "")
                    biz_name = biz_doc.get("business_name") or biz_doc.get("name") or biz_name

            camp_id = str(app_doc.get("campaign_id") or "")
            camp_title = app_doc.get("campaign_title") or app_doc.get("campaign_name") or ""
            camp_desc = app_doc.get("pitch_message") or app_doc.get("message") or ""
            camp_delivs = app_doc.get("deliverables")
            camp_budget = float(app_doc.get("proposed_budget") or app_doc.get("proposed_price") or 0.0)

            if camp_id and ObjectId.is_valid(camp_id):
                camp_doc = await database["influencer_campaigns"].find_one({"_id": ObjectId(camp_id)})
                if not camp_doc:
                    camp_doc = await database["campaigns"].find_one({"_id": ObjectId(camp_id)})
                if camp_doc:
                    if not camp_title:
                        raw_pitch = str(camp_doc.get("ai_pitch_message") or "")
                        if raw_pitch.startswith("[Campaign:") and "]" in raw_pitch:
                            camp_title = raw_pitch.split("]", 1)[0].replace("[Campaign:", "").strip()
                        camp_title = camp_title or camp_doc.get("campaign_title") or camp_doc.get("name") or camp_doc.get("title") or ""
                    if not camp_delivs and isinstance(camp_doc.get("deliverables"), list):
                        camp_delivs = camp_doc.get("deliverables")
                    if camp_budget <= 0:
                        camp_budget = float(camp_doc.get("budget") or 0.0)
                    if not hirer_id and camp_doc.get("business_id") and ObjectId.is_valid(str(camp_doc["business_id"])):
                        biz_doc = await database["businesses"].find_one({"_id": ObjectId(str(camp_doc["business_id"]))})
                        if biz_doc:
                            biz_id = str(biz_doc["_id"])
                            hirer_id = str(biz_doc.get("owner_id") or biz_doc.get("ownerId") or biz_doc.get("user_id") or "")
                            biz_name = biz_doc.get("business_name") or biz_doc.get("name") or biz_name

            inf_uid = str(app_doc.get("influencer_id") or "")
            return {
                "_id": app_doc["_id"],
                "hiring_request_id": aid,
                "request_id": aid,
                "campaign_id": camp_id or None,
                "business_id": biz_id,
                "hirer_id": hirer_id,
                "business_name": biz_name,
                "influencer_id": inf_uid,
                "influencer_user_id": inf_uid,
                "campaign_title": camp_title or "Brand Collaboration Agreement",
                "campaign_name": camp_title or "Brand Collaboration Agreement",
                "campaign_description": camp_desc or "Sponsored creator collaboration campaign.",
                "campaign_objectives": camp_desc or "Sponsored creator collaboration campaign.",
                "deliverables": camp_delivs if isinstance(camp_delivs, list) and camp_delivs else ["1 Instagram Reel"],
                "social_platform": "Instagram",
                "proposed_compensation": camp_budget,
                "agreed_budget": camp_budget,
                "start_date": utc_now().date().isoformat(),
                "end_date": (utc_now() + timedelta(days=14)).date().isoformat(),
                "status": str(app_doc.get("status") or "pending"),
                "created_at": app_doc.get("created_at") or utc_now(),
                "updated_at": utc_now(),
            }
        return None

    @classmethod
    async def authorize_request_participant(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        database: Any,
    ) -> Tuple[Dict[str, Any], str]:
        hr = await cls.resolve_or_hydrate_from_collab(request_id, database)
        if not hr:
            raise HTTPException(status_code=404, detail="Hiring request not found")

        uid_str = str(user_id)
        role_low = str(user_role or "").strip().lower()
        is_admin = role_low in {"admin", "system_admin", "super_admin"}

        is_influencer = uid_str in {
            str(hr.get("influencer_user_id") or ""),
            str(hr.get("influencer_id") or ""),
        }
        if not is_influencer:
            prof = await database["influencer_profiles"].find_one({"user_id": uid_str})
            if prof and str(prof["_id"]) in {str(hr.get("influencer_id") or ""), str(hr.get("influencer_profile_id") or "")}:
                is_influencer = True

        is_business = uid_str in {str(hr.get("hirer_id") or ""), str(hr.get("business_user_id") or "")}
        if not is_business and hr.get("business_id"):
            biz_id = str(hr["business_id"])
            if ObjectId.is_valid(biz_id):
                biz = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
                if biz and str(biz.get("owner_id") or biz.get("ownerId") or biz.get("user_id") or biz.get("userId") or "") == uid_str:
                    is_business = True

        if not (is_influencer or is_business or is_admin):
            raise HTTPException(status_code=403, detail="Not authorized to access this agreement.")

        if is_admin and not is_influencer and not is_business:
            return hr, "admin"
        if is_influencer and not is_business:
            return hr, "influencer"
        return hr, "hirer"

    @staticmethod
    def _candidate_hr_keys(hr: Dict[str, Any], raw_request_id: Optional[str] = None) -> List[str]:
        keys: List[str] = []
        for k in [
            hr.get("hiring_request_id"),
            str(hr.get("_id") or ""),
            hr.get("request_id"),
            hr.get("collaboration_id"),
            hr.get("application_id"),
            raw_request_id,
        ]:
            if k:
                ks = str(k).strip()
                if ks and ks not in keys:
                    keys.append(ks)
        return keys

    @classmethod
    async def find_agreement_doc(cls, hr: Dict[str, Any], database: Any, raw_request_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        keys = cls._candidate_hr_keys(hr, raw_request_id)
        if not keys:
            return None
        return await database["marketplace_agreements"].find_one({"hiring_request_id": {"$in": keys}})

    @staticmethod
    def serialize_agreement(doc: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(doc)
        oid = out.pop("_id", None)
        out["id"] = str(oid) if oid is not None else str(out.get("id") or "")
        out["_id"] = out["id"]
        out["created_at"] = to_iso(out.get("created_at"))
        out["updated_at"] = to_iso(out.get("updated_at"))
        return out

    @classmethod
    async def build_agreement_document(
        cls,
        hr: Dict[str, Any],
        actor_user_id: str,
        actor_role: str,
        database: Any,
        auto_approve: bool = True,
    ) -> Dict[str, Any]:
        now = utc_now()
        hr_key = str(hr.get("hiring_request_id") or hr.get("_id"))

        # Resolve hirer party info
        hirer_uid = str(hr.get("hirer_id") or hr.get("business_user_id") or "")
        hirer_user = await database["users"].find_one({"_id": ObjectId(hirer_uid)}) if ObjectId.is_valid(hirer_uid) else None
        biz_doc = None
        biz_id = str(hr.get("business_id") or "")
        if biz_id and ObjectId.is_valid(biz_id):
            biz_doc = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
        if not biz_doc and hirer_uid:
            biz_doc = await database["businesses"].find_one({"$or": [{"owner_id": hirer_uid}, {"ownerId": hirer_uid}, {"user_id": hirer_uid}]})
        kit_doc = None
        if biz_doc:
            kit_doc = await database["brand_kits"].find_one({"business_id": str(biz_doc["_id"])})
        if not kit_doc and hirer_uid:
            kit_doc = await database["brand_kits"].find_one({"owner_id": hirer_uid})

        biz_name = (
            (kit_doc.get("business_name") if kit_doc else None)
            or (biz_doc.get("business_name") if biz_doc else None)
            or (biz_doc.get("name") if biz_doc else None)
            or hr.get("business_name")
            or "Registered Business"
        )
        hirer_name = (
            hr.get("hirer_name")
            or (hirer_user.get("fullName") if hirer_user else None)
            or (hirer_user.get("name") if hirer_user else None)
            or biz_name
        )
        hirer_email = hr.get("hirer_email") or (hirer_user.get("email") if hirer_user else "") or ""

        # Resolve influencer party info
        inf_uid = str(hr.get("influencer_user_id") or hr.get("influencer_id") or "")
        inf_user = await database["users"].find_one({"_id": ObjectId(inf_uid)}) if ObjectId.is_valid(inf_uid) else None
        inf_prof = await database["influencer_profiles"].find_one({"user_id": inf_uid}) if inf_uid else None
        if not inf_prof and ObjectId.is_valid(str(hr.get("influencer_id") or "")):
            inf_prof = await database["influencer_profiles"].find_one({"_id": ObjectId(str(hr["influencer_id"]))})
            if inf_prof and not inf_uid:
                inf_uid = str(inf_prof.get("user_id") or "")

        inf_name = (
            hr.get("influencer_name")
            or (inf_prof.get("full_name") if inf_prof else None)
            or (inf_prof.get("fullName") if inf_prof else None)
            or (inf_user.get("fullName") if inf_user else None)
            or (inf_user.get("name") if inf_user else None)
            or "Content Creator"
        )
        raw_handle = (
            (inf_prof.get("username") if inf_prof else None)
            or hr.get("influencer_username")
            or "creator"
        )
        clean_handle = str(raw_handle).lstrip("@")
        inf_handle = f"@{clean_handle}"
        platform = hr.get("social_platform") or (hr.get("platforms")[0] if isinstance(hr.get("platforms"), list) and hr.get("platforms") else "Instagram")

        camp_name = hr.get("campaign_name") or hr.get("campaign_title") or "Sponsored Creator Collaboration"
        deliverables = hr.get("deliverables") if isinstance(hr.get("deliverables"), list) and hr.get("deliverables") else ["1 Dedicated Post"]
        revision_req = hr.get("revision_requirements") or "Up to 2 creative revisions included (5-day acceptance policy)."
        compensation = float(hr.get("proposed_compensation") or hr.get("agreed_budget") or hr.get("proposed_budget") or 0.0)
        start_date = hr.get("start_date") or hr.get("proposed_start_date") or now.date().isoformat()
        end_date = hr.get("end_date") or hr.get("proposed_end_date") or (now + timedelta(days=14)).date().isoformat()

        agr_num = f"AGR-{now.year}-{uuid.uuid4().hex[:8].upper()}"
        clauses = _build_legal_clauses(deliverables, revision_req)

        doc_seed = f"{agr_num}|{hr_key}|{hirer_uid}|{inf_uid}|{compensation}|{now.isoformat()}"
        doc_hash = hashlib.sha256(doc_seed.encode("utf-8")).hexdigest()

        admin_status = "approved" if auto_approve else "pending_admin_review"
        agr_status = "ready_for_signature" if auto_approve else "awaiting_admin_approval"

        doc: Dict[str, Any] = {
            "hiring_request_id": hr_key,
            "agreement_number": agr_num,
            "version": "1.0",
            "title": f"Influencer Marketing Agreement — {camp_name}",
            "document_hash": doc_hash,
            "hirer_party": {
                "user_id": hirer_uid,
                "legal_name": hirer_name,
                "business_name": biz_name,
                "email": hirer_email,
                "address": hr.get("business_location") or "Registered Office, India",
                "gstin": "NA (Standard Platform Merchant)",
                "role": "Brand / Hirer",
            },
            "influencer_party": {
                "user_id": inf_uid,
                "legal_name": inf_name,
                "display_name": inf_name,
                "username": inf_handle,
                "platform": platform,
                "profile_url": f"https://{str(platform).lower()}.com/{clean_handle}",
                "email": "",
                "role": "Creator / Influencer",
            },
            "campaign_details": {
                "campaign_name": camp_name,
                "product_or_service": hr.get("product_or_service") or "Influencer Marketing & Promotion",
                "campaign_objectives": hr.get("campaign_objectives") or hr.get("campaign_description") or "Brand awareness and engagement.",
                "deliverables": deliverables,
                "social_platform": platform,
                "start_date": start_date,
                "end_date": end_date,
                "content_submission_deadline": start_date,
                "publishing_deadline": end_date,
                "revision_requirements": revision_req,
                "special_instructions": hr.get("special_instructions") or hr.get("additional_notes") or "",
                "mandatory_disclosures": "#ad #sponsored ASCI & FTC Compliant",
            },
            "financial_terms": {
                "proposed_compensation": compensation,
                "agreed_compensation": compensation,
                "creator_compensation": compensation,
                "platform_service_fee": PLATFORM_SERVICE_FEE_INR,
                "gst_amount": PLATFORM_FEE_TAX_INR,
                "platform_fee_tax": PLATFORM_FEE_TAX_INR,
                "total_platform_fee": PLATFORM_TOTAL_FEE_INR,
                "total_deal_value": compensation + PLATFORM_TOTAL_FEE_INR,
                "total_payable": compensation + PLATFORM_TOTAL_FEE_INR,
                "influencer_net_payout": compensation,
                "currency": hr.get("currency") or "INR",
                "payment_schedule": (
                    "100% Escrow deposit by Hirer via Zaakpay before campaign initiation. "
                    "Full payout released to Influencer upon Hirer approval of deliverables."
                ),
                "refund_policy": (
                    "Full escrow refund to Hirer in event of unfulfilled deliverables or quality "
                    "non-compliance via SevenUnique Platform Arbitration."
                ),
            },
            "legal_clauses": clauses,
            "signatures": {
                "hirer": {
                    "signed": False,
                    "signer_name": None,
                    "signer_title": None,
                    "signed_at": None,
                    "ip_address": None,
                    "signature_hash": None,
                    "digest": None,
                    "signature_image": None,
                },
                "influencer": {
                    "signed": False,
                    "signer_name": None,
                    "signer_title": None,
                    "signed_at": None,
                    "ip_address": None,
                    "signature_hash": None,
                    "digest": None,
                    "signature_image": None,
                },
            },
            "admin_approval": {
                "status": admin_status,
                "reviewed_by": "System" if auto_approve else None,
                "reviewed_at": to_iso(now) if auto_approve else None,
                "notes": "Standard marketplace terms verified" if auto_approve else None,
            },
            "rejection_reason": None,
            "status": agr_status,
            "audit_trail": [
                {
                    "event": "AGREEMENT_GENERATED",
                    "version": "1.0",
                    "actor_id": actor_user_id,
                    "actor_role": actor_role,
                    "timestamp": to_iso(now),
                    "details": f"Agreement {agr_num} generated for hiring request {hr_key}.",
                }
            ],
            "created_at": now,
            "updated_at": now,
        }
        res = await database["marketplace_agreements"].insert_one(doc)
        doc["_id"] = res.inserted_id

        # Persist agreement metadata back onto hiring_requests if present
        if hr.get("_id"):
            await database["hiring_requests"].update_one(
                {"_id": hr["_id"]},
                {
                    "$set": {
                        "agreement_number": agr_num,
                        "agreement_version": "1.0",
                        "agreement_status": agr_status,
                        "admin_approval": doc["admin_approval"],
                        "updated_at": now,
                    }
                },
            )
        return doc

    @classmethod
    async def ensure_agreement_for_request(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
        database = db if db is not None else get_database()
        hr, participant_role = await cls.authorize_request_participant(request_id, user_id, user_role, database)
        if str(hr.get("status") or "").upper() in {"DECLINED", "CANCELLED", "REJECTED"}:
            raise HTTPException(status_code=400, detail="Cannot create or access an agreement for a declined or cancelled request.")
        ag = await cls.find_agreement_doc(hr, database, raw_request_id=request_id)
        if not ag:
            ag = await cls.build_agreement_document(hr, user_id, participant_role, database, auto_approve=True)
        elif isinstance(ag.get("admin_approval"), dict) and ag["admin_approval"].get("status") == "pending_admin_review" and participant_role != "admin":
            # Ensure admin approval state stays consistent with status
            pass
        return hr, ag, participant_role

    @classmethod
    async def make_agreement(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, participant_role = await cls.authorize_request_participant(request_id, user_id, user_role, database)
        if str(hr.get("status") or "").upper() in {"DECLINED", "CANCELLED", "REJECTED"}:
            raise HTTPException(status_code=400, detail="Cannot create an agreement for a declined or cancelled request.")
        existing = await cls.find_agreement_doc(hr, database, raw_request_id=request_id)
        if existing and existing.get("status") not in {"declined", "rejected"}:
            ser_ag = cls.serialize_agreement(existing)
            return {
                "success": True,
                "message": "Agreement ready for review and electronic signatures.",
                "agreement": ser_ag,
                "data": ser_ag,
            }

        if existing and existing.get("status") in {"declined", "rejected"}:
            await database["marketplace_agreements"].delete_one({"_id": existing["_id"]})

        ag = await cls.build_agreement_document(hr, user_id, participant_role, database, auto_approve=True)
        ser_ag = cls.serialize_agreement(ag)
        return {
            "success": True,
            "message": "Bilateral agreement generated and verified successfully.",
            "agreement": ser_ag,
            "data": ser_ag,
        }

    @classmethod
    async def get_agreement(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        _, ag, _ = await cls.ensure_agreement_for_request(request_id, user_id, user_role, db=database)
        ser_ag = cls.serialize_agreement(ag)
        return {"success": True, "data": ser_ag, "agreement": ser_ag}

    @classmethod
    async def sign_agreement(
        cls,
        request_id: str,
        signer_name: str,
        declaration_accepted: bool,
        signer_title: Optional[str],
        signature_image: Optional[str],
        ip_address: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        if not declaration_accepted:
            raise HTTPException(status_code=400, detail="Declaration acceptance is required to sign the agreement.")
        clean_name = str(signer_name or "").strip()
        if len(clean_name) < 2:
            raise HTTPException(status_code=400, detail="Full legal signer name is required.")

        database = db if db is not None else get_database()
        hr, ag, participant_role = await cls.ensure_agreement_for_request(request_id, user_id, user_role, db=database)

        if ag.get("status") in {"declined", "rejected"}:
            raise HTTPException(status_code=400, detail="Cannot sign a declined or rejected agreement. Please regenerate first.")

        admin_status = (ag.get("admin_approval") or {}).get("status")
        if admin_status == "rejected":
            raise HTTPException(status_code=400, detail="This agreement was rejected by Admin.")

        party_key = "influencer" if participant_role == "influencer" else "hirer"
        signatures = dict(ag.get("signatures") or {})
        existing_sig = dict(signatures.get(party_key) or {})
        if existing_sig.get("signed") is True:
            ser_ag = cls.serialize_agreement(ag)
            both_signed = bool(signatures.get("hirer", {}).get("signed") and signatures.get("influencer", {}).get("signed"))
            return {
                "success": True,
                "message": "Agreement already signed by you.",
                "is_fully_signed": both_signed,
                "agreement": ser_ag,
                "data": ser_ag,
            }

        now = utc_now()
        now_iso = to_iso(now)
        hash_payload = f"{ag.get('agreement_number')}|{party_key}|{user_id}|{clean_name}|{ip_address}|{now_iso}"
        sig_hash = hashlib.sha256(hash_payload.encode("utf-8")).hexdigest()

        signatures[party_key] = {
            "signed": True,
            "signer_name": clean_name,
            "signer_title": signer_title or ("Content Creator / Influencer" if party_key == "influencer" else "Authorized Brand Representative"),
            "signed_at": now_iso,
            "ip_address": ip_address or "127.0.0.1",
            "signature_hash": sig_hash,
            "digest": sig_hash,
            "signature_image": signature_image,
        }

        hirer_signed = bool((signatures.get("hirer") or {}).get("signed"))
        inf_signed = bool((signatures.get("influencer") or {}).get("signed"))
        both_signed = hirer_signed and inf_signed

        new_ag_status = "fully_signed" if both_signed else ("hirer_signed" if hirer_signed else "influencer_signed")
        audit_trail = list(ag.get("audit_trail") or [])
        audit_trail.append(
            {
                "event": f"SIGNED_BY_{party_key.upper()}",
                "actor_id": user_id,
                "actor_role": participant_role,
                "signer_name": clean_name,
                "ip_address": ip_address or "127.0.0.1",
                "signature_hash": sig_hash,
                "timestamp": now_iso,
                "details": f"{party_key.title()} ({clean_name}) executed electronic signature.",
            }
        )

        await database["marketplace_agreements"].update_one(
            {"_id": ag["_id"]},
            {
                "$set": {
                    "signatures": signatures,
                    "status": new_ag_status,
                    "audit_trail": audit_trail,
                    "updated_at": now,
                }
            },
        )

        hr_updates: Dict[str, Any] = {
            "agreement_status": new_ag_status,
            f"{party_key}_signed": True,
            f"{party_key}_signed_at": now_iso,
            f"{party_key}_signature_hash": sig_hash,
            "updated_at": now,
        }
        await database["hiring_requests"].update_one({"_id": hr["_id"]}, {"$set": hr_updates})

        # Notify counterparty
        target_uid = str(hr.get("hirer_id") or "") if party_key == "influencer" else str(hr.get("influencer_user_id") or "")
        camp_title = hr.get("campaign_name") or hr.get("campaign_title") or "Collaboration"
        if target_uid:
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=target_uid,
                notif_type="agreement_signed",
                title=f"Agreement Signed ({ag.get('agreement_number')})",
                message=(
                    f"Both parties have signed the agreement for '{camp_title}'."
                    if both_signed
                    else f"{clean_name} has signed the agreement for '{camp_title}'. Your signature is pending."
                ),
                dedupe_key=f"agr:{ag.get('agreement_number')}:sign:{party_key}",
                action_url="/influencer/brand-offers" if party_key == "hirer" else "/influencers",
                meta={"hiring_request_id": str(hr.get("hiring_request_id") or hr.get("_id")), "agreement_number": ag.get("agreement_number")},
                db=database,
            )

        updated_ag = await database["marketplace_agreements"].find_one({"_id": ag["_id"]})
        ser_ag = cls.serialize_agreement(updated_ag)
        return {
            "success": True,
            "message": "Agreement fully executed by both parties!" if both_signed else "Electronic signature recorded successfully.",
            "is_fully_signed": both_signed,
            "agreement": ser_ag,
            "data": ser_ag,
        }

    @classmethod
    async def decline_agreement(
        cls,
        request_id: str,
        reason: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise HTTPException(status_code=400, detail="A decline reason is required.")

        database = db if db is not None else get_database()
        hr, ag, participant_role = await cls.ensure_agreement_for_request(request_id, user_id, user_role, db=database)

        now = utc_now()
        audit_trail = list(ag.get("audit_trail") or [])
        audit_trail.append(
            {
                "event": "AGREEMENT_DECLINED",
                "actor_id": user_id,
                "actor_role": participant_role,
                "reason": clean_reason,
                "timestamp": to_iso(now),
                "details": f"Agreement declined by {participant_role}: {clean_reason}",
            }
        )
        await database["marketplace_agreements"].update_one(
            {"_id": ag["_id"]},
            {"$set": {"status": "declined", "rejection_reason": clean_reason, "audit_trail": audit_trail, "updated_at": now}},
        )
        await database["hiring_requests"].update_one(
            {"_id": hr["_id"]},
            {"$set": {"agreement_status": "declined", "rejection_reason": clean_reason, "updated_at": now}},
        )
        return {"success": True, "message": "Agreement has been declined."}

    @classmethod
    async def list_my_agreements(
        cls,
        user_id: str,
        user_role: str,
        status_filter: Optional[str] = None,
        db: Any = None,
    ) -> List[Dict[str, Any]]:
        database = db if db is not None else get_database()
        role_low = str(user_role or "").strip().lower()
        uid_str = str(user_id)

        query: Dict[str, Any] = {}
        if role_low not in {"admin", "system_admin", "super_admin"}:
            # Find matching hiring requests first so we never miss agreements linked by id/hr_id
            hr_docs = await database["hiring_requests"].find(
                {
                    "$or": [
                        {"hirer_id": uid_str},
                        {"business_user_id": uid_str},
                        {"influencer_user_id": uid_str},
                        {"influencer_id": uid_str},
                    ]
                }
            ).to_list(length=200)
            hr_keys: List[str] = []
            for h in hr_docs:
                for k in cls._candidate_hr_keys(h):
                    hr_keys.append(k)
            query = {
                "$or": [
                    {"hirer_party.user_id": uid_str},
                    {"influencer_party.user_id": uid_str},
                    {"hiring_request_id": {"$in": hr_keys}} if hr_keys else {"_id": None},
                ]
            }

        if status_filter and status_filter.lower() != "all":
            query["status"] = status_filter.lower()

        docs = await database["marketplace_agreements"].find(query).sort("updated_at", -1).to_list(length=200)
        return [cls.serialize_agreement(d) for d in docs]

    @classmethod
    async def get_agreement_audit(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        _, ag, _ = await cls.ensure_agreement_for_request(request_id, user_id, user_role, db=database)
        return {
            "agreement_number": ag.get("agreement_number"),
            "status": ag.get("status"),
            "document_hash": ag.get("document_hash"),
            "signatures": ag.get("signatures"),
            "admin_approval": ag.get("admin_approval"),
            "audit_trail": ag.get("audit_trail") or [],
        }

    @classmethod
    def render_agreement_pdf(cls, ag: Dict[str, Any]) -> bytes:
        buf = io.BytesIO()
        page_w, _ = A4
        margin_x = 36
        content_w = page_w - (margin_x * 2)  # ~523pt usable width

        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=margin_x,
            rightMargin=margin_x,
            topMargin=36,
            bottomMargin=44,
            title=str(ag.get("title") or "Bilateral Influencer Marketing Agreement"),
            author="DhandaGrow AI Marketplace Legal & Escrow",
        )
        styles = getSampleStyleSheet()

        c_navy = colors.HexColor("#1e1b4b")
        c_indigo = colors.HexColor("#312e81")
        c_indigo_soft = colors.HexColor("#eef2ff")
        c_border = colors.HexColor("#cbd5e1")
        c_slate = colors.HexColor("#475569")
        c_text = colors.HexColor("#0f172a")
        c_muted = colors.HexColor("#64748b")
        c_emerald_bg = colors.HexColor("#ecfdf5")
        c_emerald_bd = colors.HexColor("#6ee7b7")
        c_emerald_tx = colors.HexColor("#065f46")
        c_amber_tx = colors.HexColor("#92400e")
        c_row_alt = colors.HexColor("#f8fafc")

        st_brand = ParagraphStyle(
            "DgBrand",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=17,
            textColor=colors.white,
        )
        st_brand_sub = ParagraphStyle(
            "DgBrandSub",
            parent=styles["Normal"],
            fontSize=8.2,
            leading=11,
            textColor=colors.HexColor("#c7d2fe"),
        )
        st_banner_right = ParagraphStyle(
            "DgBannerRight",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=12,
            alignment=TA_RIGHT,
            textColor=colors.white,
        )
        st_doc_title = ParagraphStyle(
            "DgDocTitle",
            parent=styles["Heading1"],
            fontName="Helvetica-Bold",
            fontSize=13.5,
            leading=17,
            textColor=c_navy,
            spaceBefore=8,
            spaceAfter=3,
        )
        st_preamble = ParagraphStyle(
            "DgPreamble",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=12.5,
            textColor=c_slate,
            spaceAfter=8,
        )
        st_section = ParagraphStyle(
            "DgSection",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=10.5,
            leading=14,
            textColor=c_indigo,
            spaceBefore=10,
            spaceAfter=5,
        )
        st_cell_label = ParagraphStyle(
            "DgCellLabel",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=8.5,
            leading=12,
            textColor=c_navy,
        )
        st_body = ParagraphStyle(
            "DgBody",
            parent=styles["Normal"],
            fontSize=8.8,
            leading=12.8,
            textColor=c_text,
        )
        st_body_right = ParagraphStyle(
            "DgBodyRight",
            parent=st_body,
            alignment=TA_RIGHT,
        )
        st_clause_title = ParagraphStyle(
            "DgClauseTitle",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=9.2,
            leading=13,
            textColor=c_navy,
            spaceAfter=2,
        )
        st_clause_body = ParagraphStyle(
            "DgClauseBody",
            parent=styles["Normal"],
            fontSize=8.6,
            leading=12.4,
            textColor=colors.HexColor("#1e293b"),
        )
        st_small = ParagraphStyle(
            "DgSmall",
            parent=styles["Normal"],
            fontSize=7.8,
            leading=10.8,
            textColor=c_muted,
        )
        st_hash = ParagraphStyle(
            "DgHash",
            parent=styles["Normal"],
            fontName="Courier",
            fontSize=6.8,
            leading=9.2,
            textColor=c_slate,
        )
        st_stamp = ParagraphStyle(
            "DgStamp",
            parent=styles["Normal"],
            fontName="Times-BoldItalic",
            fontSize=13,
            leading=16,
            textColor=c_indigo,
        )

        hirer = ag.get("hirer_party") or {}
        inf = ag.get("influencer_party") or {}
        camp = ag.get("campaign_details") or {}
        fin = ag.get("financial_terms") or {}
        sigs = ag.get("signatures") or {}
        hirer_sig = sigs.get("hirer") or {}
        inf_sig = sigs.get("influencer") or {}
        admin_app = ag.get("admin_approval") or {}
        audit_trail = ag.get("audit_trail") or []

        agr_number = _safe_pdf_text(ag.get("agreement_number") or "N/A")
        agr_version = _safe_pdf_text(ag.get("version") or "1.0")
        raw_status = str(ag.get("status") or "ready").replace("_", " ").upper()
        agr_status = _safe_pdf_text(raw_status)
        effective_date = _fmt_pdf_dt(ag.get("created_at") or ag.get("updated_at"), date_only=True, fallback="Upon Execution")
        doc_title = _safe_pdf_text(ag.get("title") or "Bilateral Influencer Marketing Agreement")

        # ── 1. Corporate Letterhead Banner ──
        logo_img = _resolve_brand_logo(max_w=30, max_h=30)
        brand_left = Paragraph(
            "<b>DHANDAGROW AI</b><br/>"
            "<font size='8' color='#c7d2fe'>Creator Marketplace &amp; Escrow Compliance Division</font>",
            st_brand,
        )
        if logo_img is not None:
            left_block: Any = Table(
                [[logo_img, brand_left]],
                colWidths=[36, content_w * 0.58 - 36],
            )
            left_block.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
        else:
            left_block = brand_left

        right_block = Paragraph(
            f"<b>AGREEMENT NO:</b> {agr_number}<br/>"
            f"<b>STATUS:</b> <font color='#fde68a'>{agr_status}</font>",
            st_banner_right,
        )
        banner_tbl = Table([[left_block, right_block]], colWidths=[content_w * 0.62, content_w * 0.38])
        banner_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_navy),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 14),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 14),
                    ("TOPPADDING", (0, 0), (-1, -1), 11),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
                ]
            )
        )

        # ── 2. Metadata Strip & Legal Preamble ──
        meta_tbl = Table(
            [
                [
                    Paragraph("<b>EFFECTIVE DATE</b>", st_small),
                    Paragraph("<b>CONTRACT VERSION</b>", st_small),
                    Paragraph("<b>GOVERNING LAW</b>", st_small),
                    Paragraph("<b>COMPLIANCE GATE</b>", st_small),
                ],
                [
                    Paragraph(effective_date, st_cell_label),
                    Paragraph(f"v{agr_version} (Electronic IT Act Sec. 10A)", st_cell_label),
                    Paragraph("Republic of India (Jaipur, RJ)", st_cell_label),
                    Paragraph(
                        _safe_pdf_text(str(admin_app.get("status") or "approved").upper()),
                        st_cell_label,
                    ),
                ],
            ],
            colWidths=[content_w * 0.22, content_w * 0.30, content_w * 0.27, content_w * 0.21],
        )
        meta_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_row_alt),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )

        story: List[Any] = [
            banner_tbl,
            Spacer(1, 6),
            meta_tbl,
            Paragraph(doc_title, st_doc_title),
            Paragraph(
                "This legally binding Bilateral Influencer Marketing &amp; Escrow Agreement is executed electronically "
                "between the Contracting Parties identified below via the DhandaGrow AI Marketplace Platform "
                "(operated by SevenUnique Tech Solutions), pursuant to Section 10A of the Information Technology "
                "Act, 2000 and the Indian Contract Act, 1872.",
                st_preamble,
            ),
            HRFlowable(width="100%", thickness=0.6, color=c_border, spaceBefore=0, spaceAfter=6),
        ]

        # ── 3. Section 1: Contracting Parties ──
        story.append(Paragraph("1. Contracting Parties", st_section))
        hirer_name = _safe_pdf_text(hirer.get("legal_name") or "Brand Representative")
        hirer_biz = _safe_pdf_text(hirer.get("business_name") or hirer_name)
        hirer_email = _safe_pdf_text(hirer.get("email") or "Verified Platform Account")
        hirer_uid = _safe_pdf_text(hirer.get("user_id") or "-")

        inf_name = _safe_pdf_text(inf.get("legal_name") or inf.get("display_name") or "Creator")
        inf_handle = _safe_pdf_text(inf.get("username") or "-")
        inf_plat = _safe_pdf_text(inf.get("platform") or "Instagram")
        inf_url = _safe_pdf_text(inf.get("profile_url") or "-")

        party_rows = [
            [
                Paragraph("<b>PARTY A: BRAND / HIRER</b>", st_cell_label),
                Paragraph("<b>PARTY B: CREATOR / INFLUENCER</b>", st_cell_label),
            ],
            [
                Paragraph(
                    f"<b>Authorized Signatory:</b> {hirer_name}<br/>"
                    f"<b>Business / Entity:</b> {hirer_biz}<br/>"
                    f"<b>Registered Email:</b> {hirer_email}<br/>"
                    f"<b>Account Reference:</b> {hirer_uid}",
                    st_body,
                ),
                Paragraph(
                    f"<b>Legal Name:</b> {inf_name}<br/>"
                    f"<b>Creator Handle:</b> {inf_handle}<br/>"
                    f"<b>Primary Platform:</b> {inf_plat}<br/>"
                    f"<b>Verified Profile:</b> {inf_url}",
                    st_body,
                ),
            ],
        ]
        t_parties = Table(party_rows, colWidths=[content_w * 0.5, content_w * 0.5])
        t_parties.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), c_indigo_soft),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("INNERGRID", (0, 0), (-1, -1), 0.5, c_border),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.extend([t_parties, Spacer(1, 8)])

        # ── 4. Section 2: Campaign Scope, Timeline & Deliverables ──
        story.append(Paragraph("2. Campaign Scope, Timeline &amp; Deliverables", st_section))
        raw_delivs = camp.get("deliverables") or []
        if isinstance(raw_delivs, list) and raw_delivs:
            delivs_html = "<br/>".join(f"&#8226; {_safe_pdf_text(item)}" for item in raw_delivs)
        else:
            delivs_html = "&#8226; Standard Promotional Deliverables"

        camp_name = _safe_pdf_text(camp.get("campaign_name") or "Brand Collaboration Campaign")
        prod_svc = _safe_pdf_text(camp.get("product_or_service") or "Influencer Marketing & Promotion")
        objectives = _safe_pdf_text(camp.get("campaign_objectives") or "Brand awareness and engagement.")
        social_plat = _safe_pdf_text(camp.get("social_platform") or inf_plat)
        s_date = _fmt_pdf_dt(camp.get("start_date"), date_only=True, fallback="Upon Execution")
        e_date = _fmt_pdf_dt(camp.get("end_date"), date_only=True, fallback="As Scheduled")
        sub_dl = _fmt_pdf_dt(camp.get("content_submission_deadline"), date_only=True, fallback=s_date)
        pub_dl = _fmt_pdf_dt(camp.get("publishing_deadline"), date_only=True, fallback=e_date)
        rev_req = _safe_pdf_text(camp.get("revision_requirements") or "Up to 2 creative revisions included.")
        disclosures = _safe_pdf_text(camp.get("mandatory_disclosures") or "#ad #sponsored ASCI & FTC Compliant")
        special_notes = _safe_pdf_text(camp.get("special_instructions") or "")

        scope_rows = [
            [Paragraph("<b>Campaign Title</b>", st_cell_label), Paragraph(camp_name, st_body)],
            [Paragraph("<b>Product / Service</b>", st_cell_label), Paragraph(prod_svc, st_body)],
            [Paragraph("<b>Target Platform</b>", st_cell_label), Paragraph(social_plat, st_body)],
            [Paragraph("<b>Campaign Window</b>", st_cell_label), Paragraph(f"{s_date} to {e_date}", st_body)],
            [
                Paragraph("<b>Key Deadlines</b>", st_cell_label),
                Paragraph(f"Draft Submission: {sub_dl}  |  Final Publishing: {pub_dl}", st_body),
            ],
            [Paragraph("<b>Campaign Objectives</b>", st_cell_label), Paragraph(objectives, st_body)],
            [Paragraph("<b>Contracted Deliverables</b>", st_cell_label), Paragraph(delivs_html, st_body)],
            [Paragraph("<b>Revision Policy</b>", st_cell_label), Paragraph(rev_req, st_body)],
            [Paragraph("<b>Mandatory Disclosures</b>", st_cell_label), Paragraph(disclosures, st_body)],
        ]
        if special_notes:
            scope_rows.append(
                [Paragraph("<b>Special Instructions</b>", st_cell_label), Paragraph(special_notes, st_body)]
            )

        t_scope = Table(scope_rows, colWidths=[content_w * 0.28, content_w * 0.72])
        scope_style = [
            ("BOX", (0, 0), (-1, -1), 0.6, c_border),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("PADDING", (0, 0), (-1, -1), 6.5),
            ("BACKGROUND", (0, 0), (0, -1), c_row_alt),
        ]
        t_scope.setStyle(TableStyle(scope_style))
        story.extend([t_scope, Spacer(1, 8)])

        # ── 5. Section 3: Commercials, Escrow & Payment Terms ──
        story.append(Paragraph("3. Commercials, Escrow &amp; GST Breakdown", st_section))
        comp = float(fin.get("agreed_compensation") or 0.0)
        svc_fee = float(fin.get("platform_service_fee") or PLATFORM_SERVICE_FEE_INR)
        gst_amt = float(fin.get("gst_amount") or fin.get("platform_fee_tax") or PLATFORM_FEE_TAX_INR)
        total_fee = float(fin.get("total_platform_fee") or (svc_fee + gst_amt))
        total_val = float(fin.get("total_payable") or fin.get("total_deal_value") or (comp + total_fee))
        net_payout = float(fin.get("influencer_net_payout") or comp)
        currency = _safe_pdf_text(fin.get("currency") or "INR")
        pay_sched = _safe_pdf_text(fin.get("payment_schedule") or "100% Escrow deposit before initiation; released on approval.")
        ref_pol = _safe_pdf_text(fin.get("refund_policy") or "Full escrow refund on unfulfilled deliverables via arbitration.")

        fin_rows = [
            [
                Paragraph("<b>Fee Component</b>", st_cell_label),
                Paragraph(f"<b>Amount ({currency})</b>", ParagraphStyle("FinHdrR", parent=st_cell_label, alignment=TA_RIGHT)),
            ],
            [
                Paragraph("Agreed Creator Compensation (Campaign Deliverables)", st_body),
                Paragraph(f"Rs. {comp:,.2f}", st_body_right),
            ],
            [
                Paragraph("DhandaGrow Platform Escrow &amp; Verification Fee", st_body),
                Paragraph(f"Rs. {svc_fee:,.2f}", st_body_right),
            ],
            [
                Paragraph("Applicable GST @ 18% on Platform Service Fee", st_body),
                Paragraph(f"Rs. {gst_amt:,.2f}", st_body_right),
            ],
            [
                Paragraph("<b>Total Escrow Deal Value (Payable by Brand / Hirer)</b>", st_cell_label),
                Paragraph(f"<b>Rs. {total_val:,.2f}</b>", ParagraphStyle("FinTotR", parent=st_cell_label, alignment=TA_RIGHT)),
            ],
            [
                Paragraph(
                    "<b>Net Creator Payout Upon Deliverable Approval (100% Creator Share)</b>",
                    ParagraphStyle("FinNetL", parent=st_cell_label, textColor=c_emerald_tx),
                ),
                Paragraph(
                    f"<b>Rs. {net_payout:,.2f}</b>",
                    ParagraphStyle("FinNetR", parent=st_cell_label, alignment=TA_RIGHT, textColor=c_emerald_tx),
                ),
            ],
        ]
        t_fin = Table(fin_rows, colWidths=[content_w * 0.72, content_w * 0.28])
        t_fin.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), c_indigo_soft),
                    ("BACKGROUND", (0, 4), (-1, 4), colors.HexColor("#e0e7ff")),
                    ("BACKGROUND", (0, 5), (-1, 5), c_emerald_bg),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("PADDING", (0, 0), (-1, -1), 6.5),
                ]
            )
        )
        t_pay_notes = Table(
            [
                [Paragraph("<b>Payment Schedule:</b>", st_cell_label), Paragraph(pay_sched, st_body)],
                [Paragraph("<b>Escrow Refund Policy:</b>", st_cell_label), Paragraph(ref_pol, st_body)],
            ],
            colWidths=[content_w * 0.26, content_w * 0.74],
        )
        t_pay_notes.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_row_alt),
                    ("BOX", (0, 0), (-1, -1), 0.5, c_border),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.extend([KeepTogether([t_fin, Spacer(1, 4), t_pay_notes]), Spacer(1, 8)])

        # ── 6. Section 4: Binding Legal Clauses ──
        sec4_hdr = Paragraph("4. Enforceable Legal Terms &amp; Conditions", st_section)
        clauses_list = ag.get("legal_clauses") or []
        if not clauses_list:
            story.append(sec4_hdr)
        for idx, clause in enumerate(clauses_list):
            c_title = _safe_pdf_text(clause.get("clause_title") or f"Clause {idx + 1}")
            c_text = _safe_pdf_text(clause.get("clause_text") or "")
            clause_box = Table(
                [[Paragraph(c_title, st_clause_title)], [Paragraph(c_text, st_clause_body)]],
                colWidths=[content_w],
            )
            clause_box.setStyle(
                TableStyle(
                    [
                        ("LINEBEFORE", (0, 0), (0, -1), 2.5, c_indigo),
                        ("BACKGROUND", (0, 0), (-1, -1), c_row_alt if idx % 2 == 0 else colors.white),
                        ("LEFTPADDING", (0, 0), (-1, -1), 9),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                        ("TOPPADDING", (0, 0), (0, 0), 4),
                        ("BOTTOMPADDING", (0, 0), (0, 0), 1),
                        ("TOPPADDING", (0, 1), (0, 1), 1),
                        ("BOTTOMPADDING", (0, 1), (0, 1), 5),
                    ]
                )
            )
            if idx == 0:
                story.append(KeepTogether([sec4_hdr, clause_box, Spacer(1, 4)]))
            else:
                story.append(KeepTogether([clause_box, Spacer(1, 4)]))

        # ── 7. Section 5: Electronic Signatures & Cryptographic Audit ──
        def _build_sig_cell(sig_obj: Dict[str, Any], party_label: str) -> List[Any]:
            is_signed = bool(sig_obj.get("signed"))
            status_color = "#065f46" if is_signed else "#92400e"
            status_text = "CRYPTOGRAPHICALLY VERIFIED" if is_signed else "AWAITING EXECUTION"
            signer_name = _safe_pdf_text(sig_obj.get("signer_name") or ("-" if not is_signed else "Authorized Signer"))
            signer_title = _safe_pdf_text(sig_obj.get("signer_title") or party_label)
            signed_at = _fmt_pdf_dt(sig_obj.get("signed_at"), date_only=False, fallback="-")
            ip_addr = _safe_pdf_text(sig_obj.get("ip_address") or "Verified Session")
            sig_hash_html = _wrap_hash_html(sig_obj.get("signature_hash") or "-")

            items: List[Any] = [
                Paragraph(
                    f"<b>Execution Status:</b> <font color='{status_color}'><b>{status_text}</b></font>",
                    st_body,
                ),
                Spacer(1, 4),
            ]
            sig_img = _decode_pdf_image(sig_obj.get("signature_image"), max_w=140, max_h=36) if is_signed else None
            if sig_img is not None:
                items.extend([sig_img, Spacer(1, 4)])
            elif is_signed:
                items.extend(
                    [
                        Paragraph(f"<i>/s/ {signer_name}</i>", st_stamp),
                        Spacer(1, 4),
                    ]
                )
            else:
                items.extend(
                    [
                        Paragraph("<font color='#94a3b8'><i>[ Signature Pending ]</i></font>", st_body),
                        Spacer(1, 4),
                    ]
                )

            items.append(
                Paragraph(
                    f"<b>Signer Name:</b> {signer_name}<br/>"
                    f"<b>Role / Title:</b> {signer_title}<br/>"
                    f"<b>Timestamp:</b> {signed_at}<br/>"
                    f"<b>Network Audit:</b> {ip_addr if is_signed else '-'}",
                    st_body,
                )
            )
            items.append(Spacer(1, 3))
            items.append(Paragraph(f"<b>SHA-256 Digest:</b><br/>{sig_hash_html}", st_hash))
            return items

        sig_section_header = Paragraph("5. Electronic Signatures &amp; Cryptographic Audit Certificate", st_section)
        sig_rows = [
            [
                Paragraph("<b>BRAND / HIRER SIGNATURE</b>", st_cell_label),
                Paragraph("<b>CREATOR / INFLUENCER SIGNATURE</b>", st_cell_label),
            ],
            [
                _build_sig_cell(hirer_sig, "Authorized Brand Representative"),
                _build_sig_cell(inf_sig, "Creator / Influencer"),
            ],
        ]
        t_sigs = Table(sig_rows, colWidths=[content_w * 0.5, content_w * 0.5])
        t_sigs.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), c_emerald_bg),
                    ("BOX", (0, 0), (-1, -1), 0.7, c_emerald_bd),
                    ("INNERGRID", (0, 0), (-1, -1), 0.5, c_emerald_bd),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )

        # ── 8. Platform Compliance Seal ──
        adm_status = _safe_pdf_text(str(admin_app.get("status") or "approved").upper())
        adm_reviewer = _safe_pdf_text(admin_app.get("reviewed_by") or "DhandaGrow Compliance Engine")
        adm_notes = _safe_pdf_text(admin_app.get("notes") or "Standard marketplace terms verified")
        doc_hash_html = _wrap_hash_html(ag.get("document_hash") or "-", chunk=64)
        seal_tbl = Table(
            [
                [
                    Paragraph(
                        f"<b>PLATFORM COMPLIANCE &amp; INTEGRITY SEAL</b>  |  "
                        f"Review Status: <font color='#065f46'><b>{adm_status}</b></font>  |  "
                        f"Reviewer: {adm_reviewer}  |  Audit Events: {len(audit_trail)}<br/>"
                        f"<b>Verification Note:</b> {adm_notes}",
                        st_small,
                    )
                ],
                [Paragraph(f"<b>Master Document SHA-256:</b> {doc_hash_html}", st_hash)],
            ],
            colWidths=[content_w],
        )
        seal_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_row_alt),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )

        story.append(KeepTogether([sig_section_header, t_sigs, Spacer(1, 6), seal_tbl]))

        # ── 9. Section 6: Chronological Execution & Audit Log ──
        if audit_trail:
            audit_rows: List[List[Any]] = [
                [
                    Paragraph("<b>Timestamp (UTC)</b>", st_cell_label),
                    Paragraph("<b>Event</b>", st_cell_label),
                    Paragraph("<b>Actor</b>", st_cell_label),
                    Paragraph("<b>Audit Details</b>", st_cell_label),
                ]
            ]
            for ev in audit_trail[-10:]:
                ev_time = _fmt_pdf_dt(ev.get("timestamp"), date_only=False, fallback="-")
                ev_name = _safe_pdf_text(str(ev.get("event") or "EVENT").replace("_", " ").title())
                ev_role = _safe_pdf_text(str(ev.get("actor_role") or "system").upper())
                ev_det = _safe_pdf_text(ev.get("details") or "-")
                audit_rows.append(
                    [
                        Paragraph(ev_time, st_small),
                        Paragraph(ev_name, st_small),
                        Paragraph(ev_role, st_small),
                        Paragraph(ev_det, st_small),
                    ]
                )
            t_audit = Table(
                audit_rows,
                colWidths=[content_w * 0.22, content_w * 0.21, content_w * 0.13, content_w * 0.44],
            )
            t_audit.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), c_indigo_soft),
                        ("BOX", (0, 0), (-1, -1), 0.5, c_border),
                        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(
                KeepTogether(
                    [
                        Spacer(1, 6),
                        Paragraph("6. Execution &amp; Compliance Audit Trail", st_section),
                        t_audit,
                    ]
                )
            )

        story.append(Spacer(1, 10))
        story.append(
            Paragraph(
                "Electronically generated by DhandaGrow AI Marketplace Legal Engine (SevenUnique Tech Solutions). "
                "Tampering with or altering the contents above invalidates the cryptographic SHA-256 Master Document Hash.",
                st_small,
            )
        )

        def _draw_chrome(canvas: Any, pdf_doc: Any) -> None:
            canvas.saveState()
            # Top slim accent line on pages > 1
            if pdf_doc.page > 1:
                canvas.setStrokeColor(c_indigo)
                canvas.setLineWidth(1.5)
                canvas.line(margin_x, A4[1] - 24, page_w - margin_x, A4[1] - 24)
            # Clean footer across every page
            canvas.setStrokeColor(c_border)
            canvas.setLineWidth(0.5)
            canvas.line(margin_x, 30, page_w - margin_x, 30)
            canvas.setFont("Helvetica", 7.5)
            canvas.setFillColor(c_muted)
            canvas.drawString(
                margin_x,
                19,
                f"DhandaGrow AI Marketplace Legal & Escrow  |  {agr_number}  |  Strictly Confidential",
            )
            canvas.drawRightString(page_w - margin_x, 19, f"Page {pdf_doc.page}")
            canvas.restoreState()

        doc.build(story, onFirstPage=_draw_chrome, onLaterPages=_draw_chrome)
        return buf.getvalue()

    # ── Escrow / Hire Fee / Wallet / Admin Oversight ─────────────────────────

    @classmethod
    async def initiate_payment_order(
        cls,
        request_id: str,
        payment_type: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, _ = await cls.authorize_request_participant(request_id, user_id, user_role, database)
        hr_key = str(hr.get("hiring_request_id") or hr.get("_id"))

        comp = float(hr.get("proposed_compensation") or hr.get("agreed_budget") or hr.get("proposed_budget") or 0.0)
        amount = PLATFORM_SERVICE_FEE_INR if payment_type == "hire_influencer_fee" else round(comp + PLATFORM_TOTAL_FEE_INR, 2)
        prefix = "HIRE" if payment_type == "hire_influencer_fee" else "ESCROW"
        order_id = f"{prefix}_{uuid.uuid4().hex[:12].upper()}"
        now = utc_now()

        pay_doc = {
            "order_id": order_id,
            "hiring_request_id": hr_key,
            "hirer_id": str(hr.get("hirer_id") or user_id),
            "currency": "INR",
            "amount_inr": amount,
            "amount_paise": int(round(amount * 100)),
            "type": payment_type,
            "status": "pending",
            "payment_url": "",
            "created_at": now,
            "updated_at": now,
        }
        await database["marketplace_payments"].insert_one(pay_doc)
        return {
            "order_id": order_id,
            "amount": amount,
            "currency": "INR",
            "payment_url": "",
            "hiring_request_id": hr_key,
        }

    @classmethod
    async def verify_payment_order(
        cls,
        request_id: str,
        order_id: str,
        payment_id: Optional[str],
        payment_type: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, _ = await cls.authorize_request_participant(request_id, user_id, user_role, database)
        hr_key = str(hr.get("hiring_request_id") or hr.get("_id"))
        now = utc_now()
        txn_id = payment_id or f"TXN_{uuid.uuid4().hex[:10].upper()}"

        await database["marketplace_payments"].update_one(
            {"order_id": order_id},
            {
                "$set": {
                    "hiring_request_id": hr_key,
                    "status": "success",
                    "payment_id": txn_id,
                    "verified_at": now,
                    "updated_at": now,
                },
                "$setOnInsert": {"order_id": order_id, "type": payment_type, "created_at": now},
            },
            upsert=True,
        )

        if payment_type == "hire_influencer_fee":
            hr_set = {"fee_paid": True, "hire_fee_paid": True, "chat_active": True, "order_id": order_id, "payment_id": txn_id, "updated_at": now}
        else:
            hr_set = {"payment_status": "paid", "fee_paid": True, "chat_active": True, "order_id": order_id, "payment_id": txn_id, "updated_at": now}

        await database["hiring_requests"].update_one({"_id": hr["_id"]}, {"$set": hr_set})
        return {"success": True, "message": "Payment verified successfully.", "order_id": order_id, "payment_id": txn_id}

    @classmethod
    async def get_admin_overview(cls, db: Any = None) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hrs = await database["hiring_requests"].find({}).to_list(length=500)
        pays = await database["marketplace_payments"].find({"status": "success"}).to_list(length=1000)

        total_tx_vol = sum(float(p.get("amount_inr") or 0) for p in pays)
        platform_fees = sum(PLATFORM_TOTAL_FEE_INR for p in pays if p.get("type") != "hire_influencer_fee") + sum(
            PLATFORM_SERVICE_FEE_INR for p in pays if p.get("type") == "hire_influencer_fee"
        )
        active_collabs = sum(1 for h in hrs if str(h.get("status") or "").lower() in {"in_progress", "active", "accepted"})
        disputes = sum(1 for h in hrs if str(h.get("status") or "").lower() == "disputed")
        return {
            "total_hiring_requests": len(hrs),
            "active_collaborations": active_collabs,
            "total_transaction_volume": total_tx_vol,
            "total_platform_fees_collected": platform_fees,
            "active_disputes": disputes,
        }

    @classmethod
    async def list_admin_hiring_requests(cls, status_filter: Optional[str] = None, db: Any = None) -> List[Dict[str, Any]]:
        from app.services.marketplace_service import MarketplaceService

        database = db if db is not None else get_database()
        docs = await database["hiring_requests"].find({}).sort("created_at", -1).to_list(length=300)
        out: List[Dict[str, Any]] = []
        target = status_filter.strip().lower() if status_filter and status_filter.lower() != "all" else None
        for d in docs:
            formatted = await MarketplaceService.format_collaboration_request(d, viewer_user_id="admin", viewer_role="admin", db=database)
            if target and str(formatted.get("status") or "").lower() != target and str(formatted.get("agreement_status") or "").lower() != target:
                continue
            out.append(formatted)
        return out

    @classmethod
    async def admin_review_agreement(
        cls,
        request_id: str,
        action: str,
        notes: Optional[str],
        admin_user_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, ag, _ = await cls.ensure_agreement_for_request(request_id, admin_user_id, "admin", db=database)
        act = str(action or "").strip().lower()
        now = utc_now()
        now_iso = to_iso(now)

        if act == "approve":
            app_status = "approved"
            ag_status = "ready_for_signature" if ag.get("status") == "awaiting_admin_approval" else ag.get("status", "ready_for_signature")
        elif act == "reject":
            app_status = "rejected"
            ag_status = "declined"
        else:
            app_status = "changes_requested"
            ag_status = "awaiting_admin_approval"

        admin_approval = {
            "status": app_status,
            "reviewed_by": "Admin",
            "admin_id": admin_user_id,
            "reviewed_at": now_iso,
            "notes": notes or f"Admin {act}",
        }
        audit_trail = list(ag.get("audit_trail") or [])
        audit_trail.append(
            {
                "event": f"ADMIN_REVIEW_{act.upper()}",
                "actor_id": admin_user_id,
                "actor_role": "admin",
                "timestamp": now_iso,
                "details": notes or f"Agreement {act} by Admin",
            }
        )
        await database["marketplace_agreements"].update_one(
            {"_id": ag["_id"]},
            {
                "$set": {
                    "admin_approval": admin_approval,
                    "status": ag_status,
                    "rejection_reason": notes if act == "reject" else ag.get("rejection_reason"),
                    "audit_trail": audit_trail,
                    "updated_at": now,
                }
            },
        )
        await database["hiring_requests"].update_one(
            {"_id": hr["_id"]},
            {"$set": {"admin_approval": admin_approval, "agreement_status": ag_status, "updated_at": now}},
        )
        return {
            "success": True,
            "message": f"Agreement {act} completed.",
            "status": ag_status,
            "admin_approval": admin_approval,
        }

    @classmethod
    async def admin_resolve_dispute(
        cls,
        request_id: str,
        action: str,
        resolution_notes: str,
        admin_user_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr = await cls.resolve_or_hydrate_from_collab(request_id, database)
        if not hr:
            raise HTTPException(status_code=404, detail="Hiring request not found")

        now = utc_now()
        new_status = "CANCELLED" if action in {"favor_hirer", "mutual_cancel"} else "COMPLETED"
        await database["hiring_requests"].update_one(
            {"_id": hr["_id"]},
            {
                "$set": {
                    "status": new_status,
                    "dispute_resolution": {
                        "action": action,
                        "notes": resolution_notes,
                        "resolved_by": admin_user_id,
                        "resolved_at": to_iso(now),
                    },
                    "updated_at": now,
                }
            },
        )
        return {"success": True, "message": f"Dispute resolved ({action})."}

    @classmethod
    async def admin_release_payout_to_wallet(
        cls,
        request_id: str,
        notes: Optional[str],
        admin_user_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr = await cls.resolve_or_hydrate_from_collab(request_id, database)
        if not hr:
            raise HTTPException(status_code=404, detail="Hiring request not found")

        inf_uid = str(hr.get("influencer_user_id") or hr.get("influencer_id") or "")
        comp = float(hr.get("proposed_compensation") or hr.get("agreed_budget") or hr.get("proposed_budget") or 0.0)
        hr_key = str(hr.get("hiring_request_id") or hr.get("_id"))
        now = utc_now()
        txn_id = f"PAYOUT_{uuid.uuid4().hex[:10].upper()}"

        await database["marketplace_payouts"].insert_one(
            {
                "transaction_id": txn_id,
                "hiring_request_id": hr_key,
                "influencer_user_id": inf_uid,
                "amount": comp,
                "currency": "INR",
                "status": "completed",
                "notes": notes or "Released from Escrow to Creator Wallet by Admin",
                "released_by": admin_user_id,
                "created_at": now,
            }
        )
        await database["hiring_requests"].update_one(
            {"_id": hr["_id"]},
            {
                "$set": {
                    "payment_status": "disbursed_to_wallet",
                    "wallet_disbursed": True,
                    "status": "COMPLETED",
                    "updated_at": now,
                }
            },
        )
        all_payouts = await database["marketplace_payouts"].find({"influencer_user_id": inf_uid}).to_list(length=500)
        balance = sum(float(p.get("amount") or 0.0) for p in all_payouts)
        return {
            "success": True,
            "message": f"Payout of Rs. {comp:,.2f} released to creator wallet.",
            "credited_amount": comp,
            "wallet_balance": balance,
            "transaction_id": txn_id,
        }

    @classmethod
    async def get_wallet_and_earnings(cls, user_id: str, db: Any = None) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        uid_str = str(user_id)
        payouts = await database["marketplace_payouts"].find({"influencer_user_id": uid_str}).sort("created_at", -1).to_list(length=200)
        hrs = await database["hiring_requests"].find(
            {"$or": [{"influencer_user_id": uid_str}, {"influencer_id": uid_str}]}
        ).to_list(length=200)

        total_earned = sum(float(p.get("amount") or 0.0) for p in payouts)
        pending_escrow = sum(
            float(h.get("proposed_compensation") or h.get("agreed_budget") or 0.0)
            for h in hrs
            if str(h.get("payment_status") or "").lower() == "paid" and not h.get("wallet_disbursed")
        )
        txns = [
            {
                "id": str(p["_id"]),
                "transaction_id": p.get("transaction_id"),
                "hiring_request_id": p.get("hiring_request_id"),
                "amount": float(p.get("amount") or 0.0),
                "status": p.get("status", "completed"),
                "notes": p.get("notes", ""),
                "created_at": to_iso(p.get("created_at")),
            }
            for p in payouts
        ]
        return {
            "total_earned": total_earned,
            "available_balance": total_earned,
            "pending_escrow": pending_escrow,
            "transactions": txns,
        }
