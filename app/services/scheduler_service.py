import logging
import asyncio
import os
import time
from datetime import datetime, timezone, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from motor.motor_asyncio import AsyncIOMotorClient
from app.core.config import settings

logger = logging.getLogger(__name__)


class SchedulerService:
    def __init__(self):
        self.scheduler = AsyncIOScheduler()
        self.db = None
        self.client = None

    async def start(self):
        logger.info("Starting Autopilot Scheduler Service...")
        self.client = AsyncIOMotorClient(settings.MONGO_URI)
        self.db = self.client[settings.DATABASE_NAME]

        # Job 1: Executor - Runs every 5 minutes to publish pending queued items
        self.scheduler.add_job(
            self.execute_pending_posts,
            IntervalTrigger(minutes=5),
            id="execute_pending_posts",
            name="Execute pending social posts across IG, FB, and LinkedIn",
            replace_existing=True,
        )

        # Job 2: Planner - Runs daily at 1:00 AM to plan and schedule future posts
        self.scheduler.add_job(
            self.plan_upcoming_posts,
            CronTrigger(hour=1, minute=0),
            id="plan_upcoming_posts",
            name="Plan and generate AI posts for autopilot businesses",
            replace_existing=True,
        )

        # Job 3: Temp Cleanup - Runs daily at 3:00 AM
        self.scheduler.add_job(
            self.cleanup_temp_files,
            CronTrigger(hour=3, minute=0),
            id="cleanup_temp_files",
            name="Delete temporary media files older than 24 hours",
            replace_existing=True,
        )

        # Job 4: Festival Engine - Runs every Monday at 2:00 AM
        self.scheduler.add_job(
            self.run_festival_engine,
            CronTrigger(hour=2, minute=0, day_of_week="mon"),
            id="festival_engine",
            name="Detect upcoming Indian festivals and generate campaigns",
            replace_existing=True,
        )

        # Job 5: Stuck AI Jobs Recovery & Credit Refund - Runs every 15 minutes
        self.scheduler.add_job(
            self.recover_stuck_ai_jobs,
            IntervalTrigger(minutes=15),
            id="recover_stuck_ai_jobs",
            name="Mark timed-out AI jobs as failed and refund credits",
            replace_existing=True,
        )

        # Job 6: Cashfree Payment Reconciliation - Runs every 15 minutes
        self.scheduler.add_job(
            self.reconcile_pending_payments,
            IntervalTrigger(minutes=15),
            id="reconcile_pending_payments",
            name="Verify pending Cashfree orders and subscriptions",
            replace_existing=True,
        )

        # Job 7: Subscription Expiry & Renewal Reminders - Runs daily at 12:05 AM
        self.scheduler.add_job(
            self.sync_subscription_expiries,
            CronTrigger(hour=0, minute=5),
            id="sync_subscription_expiries",
            name="Mark expired subscriptions and send renewal reminders",
            replace_existing=True,
        )

        # Job 8: Social OAuth Token Refresh & Re-Auth Alerts - Runs every 6 hours
        self.scheduler.add_job(
            self.refresh_and_audit_social_tokens,
            IntervalTrigger(hours=6),
            id="refresh_and_audit_social_tokens",
            name="Refresh Instagram tokens and flag expiring FB/LinkedIn connections",
            replace_existing=True,
        )

        # Job 9: Social Analytics Pre-Sync & Old Data Pruning - Runs every 12 hours
        self.scheduler.add_job(
            self.sync_analytics_and_prune_data,
            IntervalTrigger(hours=12),
            id="sync_analytics_and_prune_data",
            name="Pre-sync social analytics metrics and prune old notifications",
            replace_existing=True,
        )

        self.scheduler.start()
        logger.info("Autopilot Scheduler Service started successfully (9 jobs registered).")

        # Re-register exact-time DateTriggers for any future pending post_queue items
        try:
            now = datetime.now(timezone.utc)
            future_cursor = self.db["post_queue"].find({
                "status": "pending",
                "scheduled_for": {"$gt": now},
            })
            future_items = await future_cursor.to_list(length=200)
            for item in future_items:
                run_at = item.get("scheduled_for")
                if isinstance(run_at, datetime):
                    self.schedule_exact_post(str(item["_id"]), run_at)
        except Exception as reg_err:
            logger.warning(f"Failed to re-register exact post triggers on startup: {reg_err}")

    def schedule_exact_post(self, queue_id: str, run_at: datetime):
        """Schedules a one-shot exact-time trigger for a queued post/reel."""
        if not self.scheduler or not self.scheduler.running:
            return
        if run_at.tzinfo is None:
            run_at = run_at.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        effective_run = run_at if run_at > now else (now + timedelta(seconds=2))
        job_id = f"exact_post_{queue_id}"
        self.scheduler.add_job(
            self.execute_pending_posts,
            DateTrigger(run_date=effective_run),
            id=job_id,
            name=f"Exact-time publish for queue {queue_id}",
            replace_existing=True,
            misfire_grace_time=300,
        )
        logger.info(f"Registered exact-time job {job_id} for {effective_run.isoformat()}")

    def cancel_exact_post(self, queue_id: str):
        """Cancels an existing exact-time trigger if unscheduled or deleted."""
        if not self.scheduler or not self.scheduler.running:
            return
        job_id = f"exact_post_{queue_id}"
        try:
            if self.scheduler.get_job(job_id):
                self.scheduler.remove_job(job_id)
        except Exception:
            pass

    async def stop(self):
        logger.info("Stopping Autopilot Scheduler Service...")
        if self.scheduler.running:
            self.scheduler.shutdown()
        if self.client:
            self.client.close()
        logger.info("Autopilot Scheduler Service stopped.")

    async def execute_pending_posts(self):
        """
        Runs every 5 minutes: Publishes scheduled `post_queue` items across
        Instagram, Facebook, and LinkedIn (including Festival Engine assets).
        """
        if self.db is None:
            return {"published": 0, "failed": 0}

        now = datetime.now(timezone.utc)
        logger.info(f"Running executor job at {now.isoformat()}")
        published_count = 0
        failed_count = 0

        try:
            cursor = self.db["post_queue"].find({
                "status": "pending",
                "scheduled_for": {"$lte": now},
            })
            pending_items = await cursor.to_list(length=100)
            if not pending_items:
                return {"published": 0, "failed": 0}

            from app.services.social_service import SocialService
            from app.services.instagram_service import InstagramService
            from app.services.facebook_service import FacebookService
            from app.services.linkedin_service import LinkedInService as LinkedinService

            social_svc = SocialService()

            for item in pending_items:
                item_id = item["_id"]
                claimed = await self.db["post_queue"].find_one_and_update(
                    {"_id": item_id, "status": "pending"},
                    {"$set": {"status": "publishing", "updated_at": now}},
                )
                if not claimed:
                    continue

                content_id = str(item.get("content_id") or "").strip() or None
                user_id = str(item.get("user_id") or "").strip()
                business_id = str(item.get("business_id") or user_id).strip()
                platform = str(item.get("platform") or "instagram").strip().lower()
                media_type = str(item.get("media_type") or item.get("asset_type") or "image").strip().lower()

                asset_content = item.get("asset_content") if isinstance(item.get("asset_content"), dict) else {}
                caption = (
                    item.get("caption")
                    or asset_content.get("caption")
                    or asset_content.get("post_text")
                    or ""
                )
                image_url = (
                    item.get("image_url")
                    or asset_content.get("image_url")
                    or asset_content.get("media_url")
                    or ""
                )
                video_url = item.get("video_url") or asset_content.get("video_url") or ""

                if content_id and (not image_url or not caption):
                    try:
                        doc = await social_svc._find_content_or_reel(self.db, content_id)
                        if doc:
                            image_url = image_url or doc.get("image_url") or doc.get("thumbnail_url") or doc.get("media_url") or ""
                            video_url = video_url or doc.get("video_url") or ""
                            caption = caption or doc.get("caption") or ""
                    except Exception:
                        pass

                logger.info(f"Autopilot publishing item={item_id} user={user_id} on {platform}")

                try:
                    if platform == "instagram":
                        ig_conn = await self.db["instagram_connections"].find_one({
                            "user_id": user_id,
                            "platform": "instagram",
                            "connected": True,
                        })
                        if ig_conn:
                            if media_type == "reel" and video_url:
                                await InstagramService.publish_reel(
                                    db=self.db,
                                    user_id=user_id,
                                    video_url=video_url,
                                    caption=caption,
                                    content_id=content_id,
                                )
                            elif image_url:
                                await InstagramService.publish_image(
                                    db=self.db,
                                    user_id=user_id,
                                    image_url=image_url,
                                    caption=caption,
                                    content_id=content_id,
                                )
                            else:
                                raise Exception("No image or video URL available for Instagram post")
                        elif content_id:
                            await social_svc.publish_to_instagram(self.db, business_id, content_id)
                        else:
                            raise Exception("Instagram account not connected")

                    elif platform == "facebook":
                        if content_id and not image_url and not video_url:
                            await social_svc.publish_to_facebook(self.db, business_id, content_id)
                        else:
                            await FacebookService.publish_post(
                                db=self.db,
                                user_id=user_id,
                                caption=caption,
                                image_url=image_url or None,
                                video_url=video_url or None,
                                content_id=content_id,
                                business_id=business_id or None,
                            )

                    elif platform == "linkedin":
                        await LinkedinService.publish_post(
                            db=self.db,
                            user_id=user_id,
                            caption=caption,
                            image_url=image_url or None,
                            content_id=content_id,
                            business_id=business_id or None,
                        )
                    else:
                        raise Exception(f"Unsupported scheduled platform: {platform}")
                    await self.db["post_queue"].update_one(
                        {"_id": item_id},
                        {"$set": {"status": "published", "error_message": None, "published_at": now}},
                    )
                    if content_id:
                        try:
                            from bson import ObjectId
                            if ObjectId.is_valid(content_id):
                                await self.db["contents"].update_one(
                                    {"_id": ObjectId(content_id)},
                                    {"$set": {"status": "Published", "updated_at": now}},
                                )
                        except Exception:
                            pass
                    published_count += 1
                except Exception as post_err:
                    failed_count += 1
                    logger.error(f"Failed to auto-publish item {item_id}: {post_err}")
                    safe_error = str(post_err)
                    if "access_token" in safe_error.lower():
                        safe_error = "Publishing failed due to authentication error"
                    await self.db["post_queue"].update_one(
                        {"_id": item_id},
                        {"$set": {"status": "failed", "error_message": safe_error}},
                    )

        except Exception as e:
            logger.error(f"Executor job failed: {e}")

        return {"published": published_count, "failed": failed_count}

    async def plan_upcoming_posts(self):
        """
        Daily 1:00 AM job: Generates and queues upcoming AI posts (next 3 days)
        for businesses with `auto_publish_enabled=True` when slots are empty.
        """
        if self.db is None:
            return {"businesses_checked": 0, "posts_scheduled": 0}

        logger.info("Running nightly planner job...")
        now_utc = datetime.now(timezone.utc)
        businesses_checked = 0
        posts_scheduled = 0

        try:
            from app.ai.services.post_generation import PostGenerationService
            from app.services.credit_service import CreditService

            post_gen = PostGenerationService()
            businesses = await self.db["businesses"].find({
                "auto_publish_enabled": True
            }).to_list(length=100)

            for business in businesses:
                businesses_checked += 1
                schedule = business.get("autopilot_schedule") or {}
                if not schedule:
                    continue

                biz_id = str(business["_id"])
                user_id = str(
                    business.get("owner_id") or business.get("user_id") or business.get("ownerId") or ""
                ).strip()
                if not user_id:
                    continue

                platforms = schedule.get("platforms") or ["instagram"]
                if isinstance(platforms, str):
                    platforms = [platforms]
                preferred_hour = int(schedule.get("hour", 10))
                preferred_min = int(schedule.get("minute", 0))
                language = schedule.get("language") or business.get("language") or "Hinglish"
                objective = schedule.get("objective") or "engagement"

                brand_kit = await self.db["brand_kits"].find_one({
                    "$or": [{"owner_id": user_id}, {"user_id": user_id}, {"business_id": biz_id}]
                }) or {}
                product = await self.db["products"].find_one({
                    "$or": [{"business_id": biz_id}, {"user_id": user_id}]
                }) or {
                    "name": business.get("business_name") or business.get("name") or "Featured Product",
                    "category": business.get("business_category") or business.get("category") or "Business",
                    "description": business.get("business_description") or "",
                }

                for day_offset in range(1, 4):
                    target_dt = (now_utc + timedelta(days=day_offset)).replace(
                        hour=preferred_hour, minute=preferred_min, second=0, microsecond=0
                    )
                    day_start = target_dt.replace(hour=0, minute=0)
                    day_end = day_start + timedelta(days=1)

                    for plat in platforms:
                        plat_clean = str(plat).strip().lower()
                        existing = await self.db["post_queue"].find_one({
                            "user_id": user_id,
                            "platform": plat_clean,
                            "scheduled_for": {"$gte": day_start, "$lt": day_end},
                            "status": {"$in": ["pending", "publishing", "published"]},
                        })
                        if existing:
                            continue

                        try:
                            await CreditService.check_credits(self.db, user_id, "ai_post")
                            generated = await post_gen.generate_post(
                                business=business,
                                brand=brand_kit,
                                product=product,
                                platform=plat_clean,
                                objective=objective,
                                language=language,
                                use_brand_kit=bool(brand_kit),
                                aspect_ratio="1:1",
                            )
                            image_url = generated.get("image_url") or ""
                            caption = generated.get("caption") or ""
                            hashtags = generated.get("hashtags") or []
                            if isinstance(hashtags, list) and hashtags:
                                tags_str = " ".join(h if h.startswith("#") else f"#{h}" for h in hashtags)
                                full_caption = f"{caption}\n\n{tags_str}".strip()
                            else:
                                full_caption = caption

                            if not image_url:
                                continue

                            await CreditService.deduct_credits(self.db, user_id, "ai_post")

                            content_doc = {
                                "user_id": user_id,
                                "business_id": biz_id,
                                "platform": plat_clean,
                                "content_type": "post",
                                "image_url": image_url,
                                "caption": full_caption,
                                "hashtags": hashtags,
                                "status": "scheduled",
                                "source": "autopilot_planner",
                                "created_at": now_utc,
                                "updated_at": now_utc,
                            }
                            c_res = await self.db["contents"].insert_one(content_doc)

                            await self.db["post_queue"].insert_one({
                                "business_id": biz_id,
                                "user_id": user_id,
                                "content_id": str(c_res.inserted_id),
                                "platform": plat_clean,
                                "media_type": "image",
                                "image_url": image_url,
                                "caption": full_caption,
                                "scheduled_for": target_dt,
                                "status": "pending",
                                "source": "autopilot_planner",
                                "created_at": now_utc,
                            })
                            posts_scheduled += 1
                        except Exception as gen_err:
                            logger.warning(f"Autopilot planner skipped biz={biz_id} plat={plat_clean}: {gen_err}")
                            break

            logger.info(
                f"Autopilot Planner finished: businesses={businesses_checked}, scheduled={posts_scheduled}"
            )
        except Exception as e:
            logger.error(f"Planner job failed: {e}")

        return {"businesses_checked": businesses_checked, "posts_scheduled": posts_scheduled}

    async def cleanup_temp_files(self, max_age_hours: int = 24):
        """
        Daily 3 AM job: Delete temporary files inside 'uploads/temp' older than 24 hours.
        """
        temp_dir = os.path.join("uploads", "temp")
        if not os.path.isdir(temp_dir):
            return 0

        cutoff = time.time() - (max_age_hours * 3600)
        deleted_count = 0
        freed_bytes = 0

        def _scan_and_clean():
            nonlocal deleted_count, freed_bytes
            for root, _, files in os.walk(temp_dir):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    try:
                        st = os.stat(fpath)
                        if st.st_mtime < cutoff:
                            freed_bytes += st.st_size
                            os.remove(fpath)
                            deleted_count += 1
                    except Exception as file_err:
                        logger.warning(f"Could not delete temp file {fpath}: {file_err}")

        await asyncio.to_thread(_scan_and_clean)
        logger.info(f"Temp Cleanup: Removed {deleted_count} old file(s), freed {freed_bytes / (1024 * 1024):.2f} MB.")
        return deleted_count

    async def recover_stuck_ai_jobs(self, stale_minutes: int = 30):
        """
        Runs every 15 minutes: Marks AI jobs stuck >30 minutes as failed,
        safely refunds credits for interrupted reel jobs, and notifies users.
        """
        if self.db is None:
            return {"reels_recovered": 0, "photoshoots_recovered": 0}

        now_utc = datetime.now(timezone.utc)
        cutoff_naive = datetime.utcnow() - timedelta(minutes=stale_minutes)
        cutoff_aware = now_utc - timedelta(minutes=stale_minutes)
        reels_recovered = 0
        photoshoots_recovered = 0

        try:
            from app.services.credit_service import CreditService
            from app.services.notification_helper import notify_user

            stale_reels = await self.db["reel_jobs"].find({
                "status": {"$nin": ["completed", "failed", "cancelled"]},
                "updated_at": {"$lt": cutoff_naive},
            }).to_list(length=50)

            for job in stale_reels:
                job_oid = job["_id"]
                job_id = str(job_oid)
                user_id = str(job.get("user_id") or "")
                updated = await self.db["reel_jobs"].find_one_and_update(
                    {
                        "_id": job_oid,
                        "status": {"$nin": ["completed", "failed", "cancelled"]},
                    },
                    {
                        "$set": {
                            "status": "failed",
                            "progress": 0,
                            "stage": "Failed: Generation timed out and was recovered automatically",
                            "updated_at": datetime.utcnow(),
                        }
                    },
                )
                if not updated:
                    continue

                reels_recovered += 1
                if user_id:
                    try:
                        await CreditService.refund_credits(
                            self.db, user_id=user_id, action="ai_reel", job_id=job_id
                        )
                    except Exception as ref_err:
                        logger.error(f"Stuck job refund error for reel {job_id}: {ref_err}")

                    try:
                        await notify_user(
                            user_id=user_id,
                            notif_type="ai_reel_failed",
                            title="Reel Generation Timed Out",
                            message="Your reel generation timed out. Deducted credits have been automatically refunded.",
                            action_url="/create/reel",
                            dedupe_key=f"reel_fail_{job_id}",
                            db=self.db,
                        )
                    except Exception as notif_err:
                        logger.warning(f"Stuck job notification error for reel {job_id}: {notif_err}")

            ps_res = await self.db["photoshoot_jobs"].update_many(
                {
                    "status": {"$in": ["pending", "processing"]},
                    "created_at": {"$lt": cutoff_aware},
                },
                {
                    "$set": {
                        "status": "failed",
                        "error": "Photoshoot job timed out automatically.",
                        "updated_at": now_utc,
                    }
                },
            )
            photoshoots_recovered = int(ps_res.modified_count or 0)
            logger.info(
                f"Stuck Job Recovery: reels={reels_recovered}, photoshoots={photoshoots_recovered}"
            )
        except Exception as e:
            logger.error(f"Stuck Job Recovery failed: {e}")

        return {"reels_recovered": reels_recovered, "photoshoots_recovered": photoshoots_recovered}

    async def reconcile_pending_payments(self):
        """
        Runs every 15 minutes: Reconciles pending Cashfree orders and subscriptions
        (5 min to 48 hours old) in case webhook delivery failed or user closed tab early.
        """
        if self.db is None:
            return {"orders_checked": 0, "subscriptions_checked": 0, "activated": 0}

        if not getattr(settings, "CASHFREE_APP_ID", None) or not getattr(settings, "CASHFREE_SECRET_KEY", None):
            return {"orders_checked": 0, "subscriptions_checked": 0, "activated": 0}

        now_utc = datetime.now(timezone.utc)
        min_age = now_utc - timedelta(minutes=5)
        max_age = now_utc - timedelta(hours=48)
        orders_checked = 0
        subs_checked = 0
        activated = 0

        try:
            from app.services.cashfree_service import CashfreeService

            pending_txs = await self.db["payment_transactions"].find({
                "status": {"$in": ["pending", "PENDING", "initiated", "INITIALIZED"]},
                "created_at": {"$gte": max_age, "$lte": min_age},
            }).to_list(length=30)

            for tx in pending_txs:
                oid = str(tx.get("order_id") or tx.get("subscription_id") or "").strip()
                uid = str(tx.get("user_id") or "").strip()
                if not oid:
                    continue
                orders_checked += 1
                try:
                    res = await CashfreeService.verify_order(self.db, oid, current_user_id=uid or None)
                    if isinstance(res, dict) and res.get("status") == "success":
                        activated += 1
                except Exception as tx_err:
                    logger.debug(f"Pending order reconcile skipped for {oid}: {tx_err}")

            pending_subs = await self.db["payment_subscriptions"].find({
                "status": {"$in": ["INITIALIZED", "PENDING", "BANK_APPROVAL_PENDING", "initialized", "pending"]},
                "created_at": {"$gte": max_age, "$lte": min_age},
            }).to_list(length=30)

            for sub in pending_subs:
                sid = str(sub.get("subscription_id") or sub.get("order_id") or "").strip()
                uid = str(sub.get("user_id") or "").strip()
                if not sid or not uid:
                    continue
                subs_checked += 1
                try:
                    res = await CashfreeService.get_subscription_status(self.db, sid, current_user_id=uid)
                    if isinstance(res, dict) and str(res.get("status", "")).upper() == "ACTIVE":
                        activated += 1
                except Exception as sub_err:
                    logger.debug(f"Pending subscription reconcile skipped for {sid}: {sub_err}")

            logger.info(
                f"Cashfree Reconcile: orders={orders_checked}, subs={subs_checked}, activated={activated}"
            )
        except Exception as e:
            logger.error(f"Cashfree Reconcile failed: {e}")

        return {"orders_checked": orders_checked, "subscriptions_checked": subs_checked, "activated": activated}

    async def sync_subscription_expiries(self):
        """
        Daily 12:05 AM job: Marks past-due active subscriptions as expired and sends
        renewal reminders 3 days, 1 day, and 0 days before expiry.
        """
        if self.db is None:
            return {"expired_marked": 0, "reminders_sent": 0}

        now_utc = datetime.now(timezone.utc)
        expired_marked = 0
        reminders_sent = 0

        try:
            from app.services.notification_helper import notify_user

            active_subs = await self.db["subscriptions"].find({
                "status": "active",
                "expires_at": {"$ne": None},
            }).to_list(length=None)

            for sub in active_subs:
                plan_id = str(sub.get("plan_id") or "FREE").upper().strip()
                if plan_id == "FREE":
                    continue

                raw_exp = sub.get("expires_at")
                exp_dt = None
                if isinstance(raw_exp, datetime):
                    exp_dt = raw_exp if raw_exp.tzinfo else raw_exp.replace(tzinfo=timezone.utc)
                elif isinstance(raw_exp, str):
                    try:
                        parsed = datetime.fromisoformat(raw_exp)
                        exp_dt = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                    except Exception:
                        exp_dt = None

                if not exp_dt:
                    continue

                uid = str(sub.get("user_id") or "").strip()
                exp_date_str = exp_dt.strftime("%Y-%m-%d")

                if exp_dt < now_utc:
                    await self.db["subscriptions"].update_one(
                        {"_id": sub["_id"], "status": "active"},
                        {"$set": {"status": "expired", "updated_at": now_utc}},
                    )
                    expired_marked += 1
                    if uid:
                        try:
                            await notify_user(
                                user_id=uid,
                                notif_type="subscription_expired",
                                title="Subscription Expired",
                                message=f"Your {plan_id} plan expired on {exp_date_str}. Renew now to keep creating with AI.",
                                action_url="/subscription",
                                dedupe_key=f"sub_expired_{exp_date_str}",
                                db=self.db,
                            )
                        except Exception as n_err:
                            logger.warning(f"Expiry notification failed for user {uid}: {n_err}")
                else:
                    days_left = (exp_dt.date() - now_utc.date()).days
                    if days_left in (0, 1, 3) and uid:
                        try:
                            day_msg = "today" if days_left == 0 else f"in {days_left} day{'s' if days_left > 1 else ''}"
                            await notify_user(
                                user_id=uid,
                                notif_type="subscription_reminder",
                                title="Subscription Renewal Reminder",
                                message=f"Your {plan_id} plan expires {day_msg} ({exp_date_str}). Renew to avoid interruption.",
                                action_url="/subscription",
                                dedupe_key=f"sub_expiring_{days_left}d_{exp_date_str}",
                                db=self.db,
                            )
                            reminders_sent += 1
                        except Exception as r_err:
                            logger.warning(f"Reminder notification failed for user {uid}: {r_err}")

            logger.info(
                f"Subscription Expiry Sync: expired_marked={expired_marked}, reminders_sent={reminders_sent}"
            )
        except Exception as e:
            logger.error(f"Subscription Expiry Sync failed: {e}")

        return {"expired_marked": expired_marked, "reminders_sent": reminders_sent}

    async def refresh_and_audit_social_tokens(self):
        """
        Runs every 6 hours: Auto-refreshes aging Instagram long-lived tokens and
        flags expiring Facebook/LinkedIn tokens with a user reconnect notification.
        """
        if self.db is None:
            return {"ig_refreshed": 0, "reauth_flagged": 0}

        now_utc = datetime.now(timezone.utc)
        warn_cutoff = now_utc + timedelta(days=5)
        ig_refreshed = 0
        reauth_flagged = 0

        def _norm_dt(val):
            if isinstance(val, datetime):
                return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
            if isinstance(val, str):
                try:
                    p = datetime.fromisoformat(val)
                    return p if p.tzinfo else p.replace(tzinfo=timezone.utc)
                except Exception:
                    return None
            return None

        try:
            import httpx
            from app.services.instagram_service import safe_decrypt_token, encrypt_token
            from app.services.notification_helper import notify_user

            ig_conns = await self.db["instagram_connections"].find({"connected": True}).to_list(length=None)
            async with httpx.AsyncClient(timeout=15.0) as client:
                for conn in ig_conns:
                    uid = str(conn.get("user_id") or "").strip()
                    exp_dt = _norm_dt(conn.get("token_expires_at"))
                    upd_dt = _norm_dt(conn.get("updated_at")) or now_utc
                    needs_refresh = (
                        (exp_dt is not None and exp_dt <= warn_cutoff)
                        or ((now_utc - upd_dt).days >= 45)
                    )
                    if not needs_refresh:
                        continue

                    raw_tok = safe_decrypt_token(conn.get("encrypted_access_token"))
                    if not raw_tok:
                        continue

                    try:
                        res = await client.get(
                            "https://graph.instagram.com/refresh_access_token",
                            params={"grant_type": "ig_refresh_token", "access_token": raw_tok},
                        )
                        if res.status_code == 200 and res.json().get("access_token"):
                            payload = res.json()
                            new_tok = payload["access_token"]
                            new_exp = now_utc + timedelta(seconds=int(payload.get("expires_in") or 5184000))
                            await self.db["instagram_connections"].update_one(
                                {"_id": conn["_id"]},
                                {"$set": {
                                    "encrypted_access_token": encrypt_token(new_tok),
                                    "token_expires_at": new_exp,
                                    "reauthorization_required": False,
                                    "updated_at": now_utc,
                                }},
                            )
                            ig_refreshed += 1
                            continue
                    except Exception as ig_err:
                        logger.warning(f"Instagram token refresh error for user {uid}: {ig_err}")

                    if exp_dt is not None and exp_dt <= warn_cutoff:
                        await self.db["instagram_connections"].update_one(
                            {"_id": conn["_id"]},
                            {"$set": {"reauthorization_required": True, "updated_at": now_utc}},
                        )
                        reauth_flagged += 1
                        if uid:
                            await notify_user(
                                user_id=uid,
                                notif_type="social_reauth",
                                title="Reconnect Instagram Account",
                                message="Your Instagram connection is expiring soon. Reconnect to keep scheduled reels & posts active.",
                                action_url="/social-platforms",
                                dedupe_key=f"reauth_ig_{now_utc.strftime('%Y-%m-%d')}",
                                db=self.db,
                            )

            li_conns = await self.db["linkedin_connections"].find({"connected": True}).to_list(length=None)
            for conn in li_conns:
                uid = str(conn.get("user_id") or "").strip()
                exp_dt = _norm_dt(conn.get("token_expires_at"))
                if exp_dt and exp_dt <= warn_cutoff and not conn.get("reauthorization_required"):
                    await self.db["linkedin_connections"].update_one(
                        {"_id": conn["_id"]},
                        {"$set": {"reauthorization_required": True, "updated_at": now_utc}},
                    )
                    reauth_flagged += 1
                    if uid:
                        await notify_user(
                            user_id=uid,
                            notif_type="social_reauth",
                            title="Reconnect LinkedIn Account",
                            message="Your LinkedIn access token is expiring soon. Please reconnect in Social Platforms.",
                            action_url="/social-platforms",
                            dedupe_key=f"reauth_li_{now_utc.strftime('%Y-%m-%d')}",
                            db=self.db,
                        )

            fb_businesses = await self.db["businesses"].find({
                "fb_connected": True,
                "fb_token_expires_at": {"$ne": None},
            }).to_list(length=None)
            for biz in fb_businesses:
                uid = str(biz.get("owner_id") or biz.get("user_id") or "").strip()
                exp_dt = _norm_dt(biz.get("fb_token_expires_at"))
                if exp_dt and exp_dt <= warn_cutoff and uid:
                    await self.db["facebook_connections"].update_many(
                        {"user_id": uid, "platform": "facebook"},
                        {"$set": {"reauthorization_required": True, "updated_at": now_utc}},
                    )
                    reauth_flagged += 1
                    await notify_user(
                        user_id=uid,
                        notif_type="social_reauth",
                        title="Reconnect Facebook Page",
                        message="Your Facebook token is expiring soon. Please reconnect your Page in Social Platforms.",
                        action_url="/social-platforms",
                        dedupe_key=f"reauth_fb_{now_utc.strftime('%Y-%m-%d')}",
                        db=self.db,
                    )

            logger.info(
                f"Social Token Audit: ig_refreshed={ig_refreshed}, reauth_flagged={reauth_flagged}"
            )
        except Exception as e:
            logger.error(f"Social Token Audit failed: {e}")

        return {"ig_refreshed": ig_refreshed, "reauth_flagged": reauth_flagged}

    async def sync_analytics_and_prune_data(self):
        """
        Runs every 12 hours: Pre-syncs social metrics cache for connected businesses
        and prunes old read notifications (>90d) and influencer activities (>60d).
        """
        if self.db is None:
            return {"analytics_synced": 0, "notifications_pruned": 0, "activities_pruned": 0}

        now_utc = datetime.now(timezone.utc)
        analytics_synced = 0
        notifications_pruned = 0
        activities_pruned = 0

        try:
            from app.services.social_analytics_service import SocialAnalyticsService

            analytics_svc = SocialAnalyticsService(self.db)
            connected_businesses = await self.db["businesses"].find({
                "$or": [
                    {"ig_connected": True},
                    {"instagram_connected": True},
                    {"fb_connected": True},
                ]
            }).to_list(length=50)

            for biz in connected_businesses:
                biz_id = str(biz["_id"])
                uid = str(
                    biz.get("owner_id") or biz.get("user_id") or biz.get("ownerId") or ""
                ).strip()
                if not uid:
                    continue
                try:
                    metrics_res = await analytics_svc.get_external_metrics(biz_id, uid, days=30)
                    if isinstance(metrics_res, dict) and metrics_res.get("status") not in (None, "not_connected"):
                        analytics_synced += 1
                except Exception as sync_err:
                    logger.debug(f"Analytics sync skipped for biz={biz_id}: {sync_err}")

            notif_cutoff = now_utc - timedelta(days=90)
            notif_res = await self.db["user_notifications"].delete_many({
                "is_read": True,
                "created_at": {"$lt": notif_cutoff},
            })
            notifications_pruned = int(notif_res.deleted_count or 0)

            act_cutoff = now_utc - timedelta(days=60)
            act_res = await self.db["influencer_activities"].delete_many({
                "created_at": {"$lt": act_cutoff},
            })
            activities_pruned = int(act_res.deleted_count or 0)

            logger.info(
                f"Analytics & Pruning: synced={analytics_synced}, notifs_pruned={notifications_pruned}, acts_pruned={activities_pruned}"
            )
        except Exception as e:
            logger.error(f"Analytics & Pruning job failed: {e}")

        return {
            "analytics_synced": analytics_synced,
            "notifications_pruned": notifications_pruned,
            "activities_pruned": activities_pruned,
        }

    async def run_festival_engine(self):
        """
        Weekly job: Detect upcoming Indian festivals and auto-generate
        draft campaigns for all businesses that don't have one yet.
        """
        logger.info("Running Festival Engine job...")
        try:
            from app.services.festival_service import generate_all_upcoming_campaigns
            count = await generate_all_upcoming_campaigns(self.db)
            logger.info(f"Festival Engine: Generated {count} new campaign(s).")
        except Exception as e:
            logger.error(f"Festival Engine job failed: {e}")


scheduler_service = SchedulerService()