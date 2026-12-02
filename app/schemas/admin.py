from typing import Optional, List, Any, Dict
from pydantic import BaseModel
from datetime import datetime


class AIUsageStats(BaseModel):
    posts_generated: Optional[int] = None
    reels_generated: Optional[int] = None
    images_generated: Optional[int] = None
    photoshoots_generated: Optional[int] = None
    website_projects: Optional[int] = None
    website_analyses: Optional[int] = None
    total_generations: Optional[int] = None
    total_executions: Optional[int] = None
    requests_today: Optional[int] = None
    requests_24h: Optional[int] = None
    credits_consumed: Optional[int] = None


class DashboardStats(BaseModel):
    total_users: int
    active_users: int = 0
    total_businesses: int
    active_businesses: int = 0
    active_subscriptions: Optional[int] = None
    paid_subscriptions: int = 0
    credits_used: Optional[int] = None
    total_revenue: float = 0.0
    total_base_revenue: float = 0.0
    total_gst_collected: float = 0.0
    successful_transactions: int = 0
    total_transactions: int = 0
    payment_success_rate: float = 0.0
    avg_order_value: float = 0.0
    active_sessions: int = 0
    flagged_events_count: int = 0


class RecentRegistration(BaseModel):
    id: str
    name: str
    email: str
    role: Optional[str] = "businessman"
    plan: Optional[str] = "Free"
    revenue: float = 0.0
    status: Optional[str] = "active"
    created_at: Optional[datetime] = None


class RecentBusiness(BaseModel):
    id: str
    name: str
    owner_id: str
    owner_name: Optional[str] = None
    category: str
    location: str
    plan: Optional[str] = "Free"
    status: Optional[str] = "active"
    revenue: float = 0.0
    created_at: Optional[datetime] = None


class AdminDashboardOverview(BaseModel):
    stats: DashboardStats
    ai_usage: AIUsageStats
    recent_registrations: List[RecentRegistration]
    recent_businesses: List[RecentBusiness]
    revenue_trend: List[Dict[str, Any]] = []
    revenue_flow: Optional[Dict[str, Any]] = None
    ai_tools_breakdown: List[Dict[str, Any]] = []
    security_events: List[Dict[str, Any]] = []
    credit_analytics: Optional[Dict[str, Any]] = None
