import asyncio
import base64
import io
import time
import uuid
import json
import re
import logging
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from bson import ObjectId
from typing import Dict, Any, Optional, List
from app.core.config import settings
from app.ai.factory import AIProviderFactory
from app.services.business_service import BusinessService
from app.services.brand_service import get_brand_kit
from app.ai.services.post_generation import PostGenerationService
from app.services.uni_knowledge import (
    _CREDITS_PLAN_CACHE,
    build_minirag_context,
    get_user_credits_and_plan,
    match_guides,
    remember_last_guide,
    try_tier1_instant_response,
)
from app.services.credit_service import CreditService
from app.services.prompt_cache import (
    get_cached_prompt_response,
    save_cached_prompt_response,
)

logger = logging.getLogger(__name__)

_USER_CTX_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_USER_CTX_TTL = 60.0


def _extract_document_text(attachment: Dict[str, Any], max_chars: int = 6000) -> str:
    """Extracts readable text from uploaded PDF, DOCX, or plain-text/CSV/MD/JSON documents."""
    name = str(attachment.get("name") or "").lower()
    mime = str(attachment.get("mime_type") or "").lower()
    raw_data = str(attachment.get("data") or "")
    if not raw_data:
        return ""

    if raw_data.startswith("data:") and ";base64," in raw_data:
        b64_part = raw_data.split(";base64,", 1)[1]
        try:
            raw_bytes = base64.b64decode(b64_part)
        except Exception:
            return ""
    else:
        return raw_data[:max_chars]

    try:
        if name.endswith(".pdf") or "pdf" in mime:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = []
            for page in reader.pages[:8]:
                txt = page.extract_text() or ""
                if txt.strip():
                    pages.append(txt.strip())
            return "\n".join(pages)[:max_chars]

        if name.endswith(".docx") or "wordprocessingml" in mime:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
            return " ".join(texts)[:max_chars]

        return raw_bytes.decode("utf-8", errors="replace")[:max_chars]
    except Exception as exc:
        logger.warning(f"Document extraction failed for {name}: {exc}")
        return ""


class AgentService:
    """
    UNI AI Agent Service: Parses natural language inputs (Hindi/Hinglish/English)
    powered directly by OpenAI GPT-4.1 Mini and routes them to appropriate tools
    or returns conversational marketing advice and generation.
    """

    def _get_ai_provider(self):
        from app.ai.factory import AIProviderFactory
        return AIProviderFactory.get_provider(preferred="openai", tier="fast")

    async def _get_cached_user_context(self, db, user_id: str) -> Dict[str, Any]:
        uid = str(user_id)
        now = time.monotonic()
        cached = _USER_CTX_CACHE.get(uid)
        if cached and cached[0] > now:
            return cached[1]

        owner_id, _ = await CreditService._resolve_credit_actor(db, uid)
        business, credits_info = await asyncio.gather(
            BusinessService.get_business_by_owner(owner_id),
            get_user_credits_and_plan(db, uid),
        )
        if business:
            business_dict = business.model_dump()
            language = getattr(business, "preferred_language", "Hinglish") or "Hinglish"
        else:
            language = "Hinglish"
            business_dict = {
                "name": "My Brand",
                "category": "Retail & E-commerce",
                "description": "General business and marketing",
            }
        ctx = {
            "business_dict": business_dict,
            "language": language,
            "credits_info": credits_info,
        }
        _USER_CTX_CACHE[uid] = (now + _USER_CTX_TTL, ctx)
        return ctx

    async def _get_recent_history(
        self, db, user_id: str, session_id: Optional[str], limit: int = 3
    ) -> tuple[str, List[dict]]:
        if not session_id or not ObjectId.is_valid(session_id):
            return "", []
        doc = await db["uni_ai_sessions"].find_one(
            {"_id": ObjectId(session_id), "user_id": str(user_id)},
            {"_id": 0, "summary": 1, "messages": {"$slice": -limit}},
        )
        if not doc:
            return "", []
        return str(doc.get("summary") or ""), (doc.get("messages") or [])

    async def _update_session_summary_bg(
        self, db, session_id: str, prev_summary: str, command: str, reply: str
    ) -> None:
        """Updates rolling 2-3 line conversation summary in MongoDB asynchronously (0ms user wait)."""
        try:
            if not session_id or not ObjectId.is_valid(session_id):
                return
            provider = self._get_ai_provider()
            prompt = (
                f"Existing Summary: {prev_summary or 'None'}\n"
                f"Latest User: {command[:220]}\n"
                f"Latest Assistant: {reply[:260]}\n\n"
                "Update into a concise 2-3 sentence summary preserving key business facts, user goals, product/offer details, and tool decisions."
            )
            res = await provider.generate_text(
                prompt=prompt,
                system_prompt="Summarize chat memory concisely in 2-3 sentences. No filler.",
                max_tokens=90,
                temperature=0.2,
            )
            new_summary = (res.get("text", "") if isinstance(res, dict) else str(res)).strip()
            if new_summary:
                await db["uni_ai_sessions"].update_one(
                    {"_id": ObjectId(session_id)},
                    {"$set": {"summary": new_summary}},
                )
        except Exception as e:
            logger.debug(f"Background summary update skipped: {e}")

    async def _parse_intent_and_respond(
        self,
        command: str,
        business_info: dict,
        language: str,
        history: Optional[List[dict]] = None,
        rag_context: str = "",
    ) -> Dict[str, Any]:
        history_text = ""
        if history:
            recent = history[-6:]
            history_text = "\nPrevious Conversation:\n" + "\n".join(
                f"{'User' if m.get('role') == 'user' else 'Assistant'}: {str(m.get('content', ''))[:240]}"
                for m in recent
            ) + "\n"

        rag_block = f"\nPlatform & Account Context (Use exact routes and credit costs from here):\n{rag_context}\n" if rag_context else ""

        prompt = f"""You are 'UNI AI Assistant', a strictly domain-specific AI Business Growth & Marketing Co-pilot built exclusively for DhandaGrow (Indian businesses, MSMEs, D2C brands, entrepreneurs, and creators).
You natively speak Hindi, Hinglish, and English naturally, politely, and effectively.

STRICT DOMAIN BOUNDARY (CRITICAL):
- You MUST ONLY answer requests related to: business growth, digital/social media marketing, branding, content/post/reel creation, festival campaigns, competitor analysis, website/SEO audits, social trends/hashtags, product marketing, sales/lead generation, and DhandaGrow platform features.
- If the user asks ANYTHING outside this domain (such as general coding/programming, movies, sports, politics, homework, medical/legal advice, or unrelated general trivia), DO NOT answer the off-topic question. Instead, set "action" to "chat", set "navigate_to" to null, and politely inform the user in {language} that you are exclusively a DhandaGrow Business & Marketing Assistant, and offer to help with their business growth, marketing, posts, reels, or brand strategy.

Business Context:
- Brand Name: {business_info.get('name', 'My Brand')}
- Industry: {business_info.get('category', 'Retail & E-commerce')}
- Details: {business_info.get('description', '')}
- Preferred Language: {language}
{rag_block}{history_text}
User Message / Request:
"{command}"

IMPORTANT BEHAVIOR RULES:
- DO NOT execute or generate heavy assets (no post images, no reel storyboards, no festival campaign packages). Always set "action" to "chat".
- If the user asks to create/make a post, reel, festival photo, photoshoot, website, or PPT, briefly guide them or give the requested idea/info AND set "navigate_to" + "action_label" to the exact matching DhandaGrow page route from Platform & Account Context so they can open that tool directly.
- Answer ONLY what the user asked, directly and concisely, in {language}. No greetings, no filler, no unsolicited tips.

Return ONLY a valid, parseable JSON object without markdown code blocks, following this exact schema:
{{
  "action": "chat",
  "navigate_to": "/route-from-context-if-helpful-else-null",
  "action_label": "Short button label like Open Create Reel or null",
  "conversational_response": "Direct, strictly to-the-point answer in {language} ONLY for what the user asked. If off-topic, politely decline and redirect to DhandaGrow business/marketing help."
}}
"""
        raw_text = ""
        try:
            provider = self._get_ai_provider()
            logger.info("Calling OpenAI GPT-4.1 Mini for UNI AI intent and response...")
            res = await provider.generate_text(
                prompt=prompt,
                system_prompt="You are 'UNI AI Assistant', a strictly domain-specific AI Business Growth & Marketing Co-pilot for DhandaGrow. Answer ONLY what the user asked, directly and concisely, with zero extra filler. Politely decline and redirect off-topic queries. Return ONLY valid JSON.",
                max_tokens=200,
            )
            raw_text = res.get("text", "").strip() if isinstance(res, dict) else str(res).strip()
            logger.info("OpenAI UNI AI generation succeeded")
        except Exception as e:
            logger.warning(f"OpenAI intent parsing failed: {e}")

        cleaned = raw_text.strip()
        if "```json" in cleaned:
            cleaned = cleaned.split("```json")[-1].split("```")[0].strip()
        elif "```" in cleaned:
            cleaned = cleaned.split("```")[1].strip()

        parsed = {}
        try:
            parsed = json.loads(cleaned)
        except Exception:
            match = re.search(r'\{.*\}', cleaned, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                except Exception:
                    pass

        if not parsed or not isinstance(parsed, dict):
            parsed = {
                "action": "chat",
                "topic": command,
                "tone": "conversational",
                "platform": "instagram",
                "conversational_response": raw_text or "Namaste! Main UNI AI Assistant hoon. Main aapki marketing, posts, reels aur festival campaigns mein madad kar sakta hoon. Aapko kya banwana hai? ✨"
            }

        return parsed

    async def get_sessions(self, db, user_id: str, limit: int = 30) -> List[Dict[str, Any]]:
        cursor = db["uni_ai_sessions"].find(
            {"user_id": str(user_id)}
        ).sort("updated_at", -1).limit(limit)
        sessions: List[Dict[str, Any]] = []
        async for doc in cursor:
            msgs = doc.get("messages") or []
            sessions.append({
                "id": str(doc["_id"]),
                "title": doc.get("title") or "New Chat",
                "messages": msgs,
                "message_count": len(msgs),
                "created_at": doc.get("created_at").isoformat() if hasattr(doc.get("created_at"), "isoformat") else doc.get("created_at"),
                "updated_at": doc.get("updated_at").isoformat() if hasattr(doc.get("updated_at"), "isoformat") else doc.get("updated_at"),
            })
        return sessions

    async def get_session_by_id(self, db, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        if not ObjectId.is_valid(session_id):
            return None
        doc = await db["uni_ai_sessions"].find_one({
            "_id": ObjectId(session_id),
            "user_id": str(user_id),
        })
        if not doc:
            return None
        return {
            "id": str(doc["_id"]),
            "title": doc.get("title") or "New Chat",
            "messages": doc.get("messages") or [],
            "created_at": doc.get("created_at").isoformat() if hasattr(doc.get("created_at"), "isoformat") else doc.get("created_at"),
            "updated_at": doc.get("updated_at").isoformat() if hasattr(doc.get("updated_at"), "isoformat") else doc.get("updated_at"),
        }

    async def delete_session(self, db, user_id: str, session_id: str) -> bool:
        if not ObjectId.is_valid(session_id):
            return False
        res = await db["uni_ai_sessions"].delete_one({
            "_id": ObjectId(session_id),
            "user_id": str(user_id),
        })
        return res.deleted_count > 0

    async def _save_chat_turn(
        self, db, user_id: str, session_id: Optional[str], command: str, result: Dict[str, Any]
    ) -> str:
        now = datetime.now(timezone.utc)
        raw_data = result.get("data")
        try:
            safe_data = json.loads(json.dumps(raw_data, default=str)) if raw_data is not None else None
        except Exception:
            safe_data = str(raw_data)

        user_msg = {
            "id": str(uuid.uuid4()),
            "role": "user",
            "content": command,
            "created_at": now.isoformat(),
        }
        ai_msg = {
            "id": str(uuid.uuid4()),
            "role": "ai",
            "content": result.get("message", ""),
            "action": result.get("action", "chat"),
            "data": safe_data,
            "created_at": now.isoformat(),
        }

        if session_id and ObjectId.is_valid(session_id):
            existing = await db["uni_ai_sessions"].find_one({
                "_id": ObjectId(session_id),
                "user_id": str(user_id),
            })
            if existing:
                await db["uni_ai_sessions"].update_one(
                    {"_id": ObjectId(session_id)},
                    {
                        "$push": {"messages": {"$each": [user_msg, ai_msg]}},
                        "$set": {"updated_at": now},
                    },
                )
                return str(session_id)

        clean_cmd = (command or "").strip()
        title = clean_cmd[:36] + ("..." if len(clean_cmd) > 36 else "")
        inserted = await db["uni_ai_sessions"].insert_one({
            "user_id": str(user_id),
            "title": title or "New Chat",
            "messages": [user_msg, ai_msg],
            "created_at": now,
            "updated_at": now,
        })
        return str(inserted.inserted_id)

    async def parse_and_execute(
        self, db, user_id: str, command: str, session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        # 0. Tier 1 Zero-Token Instant Router BEFORE any heavy DB/session/business lookups
        tier1_res = await try_tier1_instant_response(db, user_id, command, language="Hinglish")
        if tier1_res is not None:
            saved_session_id = await self._save_chat_turn(db, user_id, session_id, command, tier1_res)
            tier1_res["session_id"] = saved_session_id
            return tier1_res

        # 1. Tier 2: Fetch session history, business context, and credits in parallel
        has_valid_sid = bool(session_id and ObjectId.is_valid(session_id))
        sess_task = (
            self.get_session_by_id(db, user_id, session_id)
            if has_valid_sid
            else asyncio.sleep(0, result=None)
        )
        existing_sess, business, credits_info = await asyncio.gather(
            sess_task,
            BusinessService.get_business_by_owner(user_id),
            get_user_credits_and_plan(db, user_id),
        )
        history: List[dict] = (existing_sess.get("messages") or []) if existing_sess else []

        if business:
            business_dict = business.model_dump()
            business_dict["_id"] = str(business.id)
            language = getattr(business, "preferred_language", "Hinglish") or "Hinglish"
        else:
            language = "Hinglish"
            business_dict = {
                "name": "My Brand",
                "category": "Retail & E-commerce",
                "description": "General business and marketing",
                "_id": "default",
            }

        rag_context = build_minirag_context(command, credits_info)
        intent_data = await self._parse_intent_and_respond(
            command, business_dict, language, history=history, rag_context=rag_context
        )
        navigate_to = intent_data.get("navigate_to")
        action_label = intent_data.get("action_label")
        conversational_response = intent_data.get("conversational_response", "")

        response_msg = (
            conversational_response
            or "Main DhandaGrow ke features, credits, navigation aur business/marketing queries me madad kar sakta hoon."
        )
        result: Dict[str, Any] = {
            "success": True,
            "action": "chat",
            "message": response_msg,
            "data": {
                "navigate_to": navigate_to,
                "action_label": action_label,
            } if navigate_to else response_msg,
        }
        if navigate_to:
            result["navigate_to"] = navigate_to
            result["action_label"] = action_label or "Open Tool"

        saved_session_id = await self._save_chat_turn(db, user_id, session_id, command, result)
        result["session_id"] = saved_session_id
        return result

    async def _charge_uni_ai_turn(self, db, user_id: str) -> None:
        """Charges 1 credit on every 2nd UNI AI query and invalidates balance caches."""
        try:
            res = await CreditService.charge_uni_ai_two_query(db, str(user_id))
            if res.get("deducted"):
                _CREDITS_PLAN_CACHE.pop(str(user_id), None)
                _USER_CTX_CACHE.pop(str(user_id), None)
        except Exception as exc:
            logger.warning(f"UNI AI 2-query credit charge failed: {exc}")

    async def stream_and_execute(
        self,
        db,
        user_id: str,
        command: str,
        session_id: Optional[str] = None,
        attachment: Optional[Dict[str, Any]] = None,
    ):
        """
        Streams UNI AI response events:
        - {"type": "chunk", "text": "..."}
        - {"type": "done", "navigate_to": ..., "action_label": ..., "session_id": ...}
        """
        has_attachment = bool(attachment and attachment.get("data"))

        # 0. Run quota check + Tier 1 router in parallel (saves a full MongoDB round-trip)
        if not has_attachment:
            has_quota, tier1_res = await asyncio.gather(
                CreditService.check_uni_ai_two_query_quota(db, str(user_id)),
                try_tier1_instant_response(
                    db, user_id, command, language="Hinglish", session_id=session_id
                ),
            )
        else:
            has_quota = await CreditService.check_uni_ai_two_query_quota(db, str(user_id))
            tier1_res = None

        if not has_quota:
            msg = "Aapke AI credits khatam ho gaye hain (0 Credits left). UNI AI chat continue karne ke liye kripya plan upgrade karein ya credits top-up karein."
            yield {"type": "chunk", "text": msg}
            yield {
                "type": "done",
                "navigate_to": "/subscription",
                "action_label": "Upgrade / Buy Credits",
                "session_id": session_id,
            }
            return

        if tier1_res is not None:
            msg_text = tier1_res.get("message", "")
            if msg_text:
                tokens = re.findall(r"\S+\s*", msg_text)
                for i in range(0, len(tokens), 3):
                    piece = "".join(tokens[i:i + 3])
                    yield {"type": "chunk", "text": piece}
                    await asyncio.sleep(0.01)
            saved_session_id, _ = await asyncio.gather(
                self._save_chat_turn(db, user_id, session_id, command, tier1_res),
                self._charge_uni_ai_turn(db, user_id),
            )
            yield {
                "type": "done",
                "navigate_to": tier1_res.get("navigate_to"),
                "action_label": tier1_res.get("action_label"),
                "session_id": saved_session_id,
            }
            return

        # 1. Tier 2: 60s cached user context + rolling summary + last 3 messages
        ctx, (session_summary, history) = await asyncio.gather(
            self._get_cached_user_context(db, user_id),
            self._get_recent_history(db, user_id, session_id, limit=3),
        )
        business_dict = ctx["business_dict"]
        language = ctx["language"]
        credits_info = ctx["credits_info"]
        brand_name = str(business_dict.get("name", ""))
        industry_name = str(business_dict.get("category", ""))

        # 1a. Shared Prompt Cache Check (skipped when user attaches a file)
        cached_hit = None
        if not has_attachment:
            cached_hit = await get_cached_prompt_response(
                db,
                command,
                language=language,
                history=history,
                brand_name=brand_name,
                industry=industry_name,
            )
        if cached_hit:
            cached_text = cached_hit.get("response", "")
            if cached_text:
                tokens = re.findall(r"\S+\s*", cached_text)
                for i in range(0, len(tokens), 3):
                    yield {"type": "chunk", "text": "".join(tokens[i:i + 3])}
                    await asyncio.sleep(0.01)
            c_nav = cached_hit.get("navigate_to")
            c_lbl = cached_hit.get("action_label")
            cached_result = {
                "success": True,
                "action": "chat",
                "message": cached_text,
                "data": {"navigate_to": c_nav, "action_label": c_lbl} if c_nav else cached_text,
            }
            saved_sid = await self._save_chat_turn(db, user_id, session_id, command, cached_result)
            await self._charge_uni_ai_turn(db, user_id)
            yield {
                "type": "done",
                "navigate_to": c_nav,
                "action_label": c_lbl,
                "session_id": saved_sid,
            }
            return

        summary_block = f"\nConversation Summary:\n{session_summary}\n" if session_summary else ""
        history_text = ""
        if history:
            recent = history[-3:]
            history_text = "\nRecent Messages:\n" + "\n".join(
                f"{'User' if m.get('role') == 'user' else 'Assistant'}: {str(m.get('content', ''))[:240]}"
                for m in recent
            ) + "\n"

        rag_context = build_minirag_context(command, credits_info)
        matched = match_guides(command, max_chunks=1)
        if matched:
            remember_last_guide(user_id, matched[0], session_id)
        nav_to = matched[0]["route"] if matched else None
        nav_lbl = f"Open {matched[0]['name']}" if matched else None

        image_url_arg: Optional[str] = None
        attachment_block = ""
        saved_command = command
        if has_attachment and attachment:
            att_type = str(attachment.get("type") or "document")
            att_name = str(attachment.get("name") or "file")
            if att_type == "image":
                image_url_arg = str(attachment.get("data"))
                attachment_block = (
                    f"\nAttached Image: {att_name}\n"
                    "(Inspect the attached image directly and answer the user's request with helpful analysis, captions, hashtags, or marketing feedback. "
                    "Even if user credits are 0, still provide full text analysis/ideas; only paid image/reel generation requires credits.)\n"
                )
                saved_command = f"[Image: {att_name}] {command}".strip()
            else:
                doc_text = _extract_document_text(attachment)
                if doc_text:
                    attachment_block = (
                        f"\nAttached Document ({att_name}) Content:\n{doc_text}\n"
                        "(Use this document content directly to answer the user's request.)\n"
                    )
                else:
                    attachment_block = f"\nAttached Document: {att_name} (Could not extract readable text; let the user know politely if needed.)\n"
                saved_command = f"[Document: {att_name}] {command}".strip()

        stream_prompt = f"""Business Context:
- Brand: {business_dict.get('name', 'My Brand')} ({business_dict.get('category', 'Retail & E-commerce')})
- Preferred Language: {language}

Platform & Account Context (Use exact routes and credit costs from here):
{rag_context}
{summary_block}{history_text}{attachment_block}
User Message: "{command}"

Reply in {language} in a natural, warm & friendly tone with a direct, concise answer ONLY if the user's message is about DhandaGrow, credits, business growth, or marketing (use openings like "Bilkul!" or "Zaroor!" only when replying to valid domain requests/ideas, never on factual status answers or refusals). If the user asks about coding/programming, math, general knowledge, or any non-business topic (in any language or script), politely refuse in 1 sentence and redirect to business/marketing help. No long filler or JSON wrapper."""

        stream_system = (
            "You are 'UNI AI Assistant', a strictly domain-specific AI Business Growth & Marketing Co-pilot for DhandaGrow. "
            "Answer ONLY business, marketing, branding, content creation, credits, and DhandaGrow queries directly and concisely. "
            "NEVER write programming code (Python, JS, HTML, etc.), solve math/homework, or answer general knowledge, movies, cricket, or politics — even if previous messages in history were off-topic. "
            "For any off-topic query in any language/script, politely decline in 1 line and redirect to DhandaGrow business/marketing help. "
            "Do NOT generate full post images or reel storyboards."
        )

        chunks: List[str] = []
        try:
            provider = self._get_ai_provider()
            async for delta in provider.stream_text(
                prompt=stream_prompt,
                system_prompt=stream_system,
                max_tokens=300 if has_attachment else 220,
                image_url=image_url_arg,
            ):
                chunks.append(delta)
                yield {"type": "chunk", "text": delta}
        except Exception as e:
            logger.warning(f"OpenAI streaming failed: {e}")
            fallback = "Abhi AI response me dikkat aa rahi hai. Kripya thodi der baad dubara try karein."
            chunks.append(fallback)
            yield {"type": "chunk", "text": fallback}

        full_text = "".join(chunks).strip()
        result_to_save: Dict[str, Any] = {
            "success": True,
            "action": "chat",
            "message": full_text,
            "data": {"navigate_to": nav_to, "action_label": nav_lbl} if nav_to else full_text,
        }
        saved_session_id = await self._save_chat_turn(db, user_id, session_id, saved_command, result_to_save)
        if full_text:
            await self._charge_uni_ai_turn(db, user_id)
            asyncio.create_task(
                self._update_session_summary_bg(db, saved_session_id, session_summary, saved_command, full_text)
            )
            if not has_attachment:
                asyncio.create_task(
                    save_cached_prompt_response(
                        db,
                        command,
                        full_text,
                        language=language,
                        history=history,
                        brand_name=brand_name,
                        industry=industry_name,
                        navigate_to=nav_to,
                        action_label=nav_lbl,
                    )
                )
        yield {
            "type": "done",
            "navigate_to": nav_to,
            "action_label": nav_lbl,
            "session_id": saved_session_id,
        }
