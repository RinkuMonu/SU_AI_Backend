from datetime import datetime, timedelta, timezone
import bcrypt
import jwt
from typing import Optional, Union, Any

from app.core.config import settings

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))
    except Exception:
        return False

def get_password_hash(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def create_access_token(
    subject: Union[str, Any],
    expires_delta: Optional[timedelta] = None,
    session_id: Optional[str] = None
) -> str:
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode = {"exp": expire, "sub": str(subject)}
    if session_id:
        to_encode["sid"] = str(session_id)
    encoded_jwt = jwt.encode(to_encode, settings.JWT_ACCESS_SECRET, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt

def decode_access_token(token: str) -> Optional[dict]:
    try:
        decoded_token = jwt.decode(
            token,
            settings.JWT_ACCESS_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"verify_exp": False}  # Persistent session until explicit logout
        )
        return decoded_token
    except jwt.InvalidTokenError:
        return None

from fastapi import Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from bson import ObjectId
from app.models.user import User

class CurrentUser(dict):
    def __getattr__(self, attr):
        if attr in self:
            return self[attr]
        raise AttributeError(f"'CurrentUser' object has no attribute '{attr}'")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)

# [OLD] — original helper, kept for reference
# def get_token_from_header_or_cookie(request: Request) -> str:
#     # Check header
#     auth_header = request.headers.get("Authorization")
#     if auth_header and auth_header.startswith("Bearer "):
#         return auth_header.split(" ")[1]
#
#     # Check cookie (if some implementations prefer access token in cookie, but usually it's refresh)
#     # The prompt says refresh token in HTTP-only cookie.
#     raise HTTPException(status_code=401, detail="Not authenticated")


def get_token_from_header_or_cookie(request: Request) -> str:
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header.split(" ")[1]

    cookie_token = request.cookies.get("access_token")
    if cookie_token:
        return cookie_token

    raise HTTPException(status_code=401, detail="Not authenticated")

from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

security = HTTPBearer(auto_error=False)


# async def get_current_user(credentials: Optional[HTTPAuthorizationCredentials] = Depends(security)) -> CurrentUser:
#     from app.core.database import get_database
#     db = get_database()
#
#     credentials_exception = HTTPException(
#         status_code=status.HTTP_401_UNAUTHORIZED,
#         detail="Could not validate credentials",
#         headers={"WWW-Authenticate": "Bearer"},
#     )
#
#     if not credentials or not credentials.credentials:
#         raise credentials_exception
#
#     token = credentials.credentials
#     payload = decode_access_token(token)
#     if payload is None:
#         raise credentials_exception
#     ... (rest unchanged)


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> CurrentUser:
    from app.core.database import get_database
    db = get_database()

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    token: Optional[str] = None
    if credentials and credentials.credentials:
        token = credentials.credentials
    if not token:
        token = request.cookies.get("access_token")
    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    if payload.get("system_admin") is True:
        return CurrentUser({
            "id": str(payload.get("sub") or "6afc2246d7fbb9a519beb1b2"),
            "name": "System Admin",
            "fullName": "System Admin",
            "phone_number": None,
            "phone_verified": True,
            "email": "admin@dhandagrow.com",
            "role": "admin",
            "accountType": "admin",
            "email_verified": True,
            "emailVerified": True,
            "onboardingCompleted": True,
            "is_pending": False,
            "business_id": None,
        })

    user_id: str = payload.get("sub")
    if user_id is None or not ObjectId.is_valid(user_id):
        raise credentials_exception

    user_doc = await db["users"].find_one({"_id": ObjectId(user_id)})
    is_pending = False
    if user_doc is None:
        user_doc = await db["pending_users"].find_one({"_id": ObjectId(user_id)})
        is_pending = True
        if user_doc is None:
            if payload.get("system_admin") is True:
                return CurrentUser({
                    "id": user_id,
                    "name": "System Admin",
                    "fullName": "System Admin",
                    "phone_number": "",
                    "phone_verified": True,
                    "email": "admin@dhandagrow.com",
                    "role": "admin",
                    "accountType": "business",
                    "email_verified": True,
                    "emailVerified": True,
                    "onboardingCompleted": True,
                    "onboarding_completed_at": None,
                    "online_presence": None,
                    "business_type": None,
                    "onboarding_step": 1,
                    "onboarding_status": "completed",
                    "is_pending": False,
                    "business_id": None,
                })
            raise credentials_exception

    # Enforce Single Device Login Session Check (exempt admin accounts and system tokens)
    token_sid = payload.get("sid") or payload.get("session_id")
    active_sid = user_doc.get("active_session_id")
    if active_sid and user_doc.get("role") != "admin" and not payload.get("system_admin"):
        if not token_sid or str(token_sid) != str(active_sid):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Your session has expired because your account was logged in on another device.",
                headers={"WWW-Authenticate": "Bearer", "X-Session-Status": "LOGGED_OUT_BY_ANOTHER_DEVICE"}
            )

    user_phone = user_doc.get("phone_number")
    uid_str = str(user_doc["_id"])

    from app.services.team_service import TeamService
    membership = await TeamService.get_active_or_pending_membership(db, uid_str, user_phone)
    is_team_member = bool(membership)
    workspace_owner_id = str(membership["owner_user_id"]) if membership else uid_str

    business = await db["businesses"].find_one({"$or": [{"ownerId": workspace_owner_id}, {"owner_id": workspace_owner_id}, {"user_id": workspace_owner_id}, {"userId": workspace_owner_id}]})

    def normalize_role(role: Optional[str], account_type: Optional[str] = None) -> Optional[str]:
        if not role:
            return None
        r = str(role).lower().strip()
        if r in ["", "none", "null", "user"]:
            return None
        if r in ["businessman", "business", "merchant", "brand", "entrepreneur", "corporate"]:
            return "businessman"
        if r in ["influencer", "creator"]:
            return "influencer"
        if r in ["admin", "administrator", "superuser"]:
            return "admin"
        return r

    raw_role = user_doc.get("role")
    raw_account_type = user_doc.get("accountType")
    user_role = normalize_role(raw_role, raw_account_type)
    if not user_role and raw_role:
        user_role = raw_role
    if is_team_member and user_role not in ["businessman", "admin"]:
        user_role = "businessman"

    phone_verified = user_doc.get("phone_verified", False)
    if not user_phone or user_role in ["businessman", "influencer", "admin"]:
        phone_verified = True

    return CurrentUser({
        "id": uid_str,
        "workspace_owner_id": workspace_owner_id,
        "is_team_member": is_team_member,
        "team_role": membership.get("role", "employee") if membership else "owner",
        "can_publish": bool(membership.get("can_publish", False)) if membership else True,
        "allowed_brand_kit_ids": [str(x) for x in (membership.get("allowed_brand_kit_ids") or []) if x] if membership else None,
        "team_allocated_credits": int(membership.get("allocated_credits") or 0) if membership else 0,
        "team_used_credits": int(membership.get("used_credits") or 0) if membership else 0,
        "name": user_doc.get("name") or user_doc.get("fullName", "Unknown"),
        "fullName": user_doc.get("fullName") or user_doc.get("name", "Unknown"),
        "phone_number": user_phone,
        "phone_verified": phone_verified,
        "email": user_doc.get("email", ""),
        "role": user_role,
        "accountType": raw_account_type or ("business" if user_role == "businessman" else "personal"),
        "email_verified": user_doc.get("email_verified", user_doc.get("emailVerified", True)),
        "emailVerified": user_doc.get("emailVerified", user_doc.get("email_verified", True)),
        "onboardingCompleted": True if is_team_member else user_doc.get("onboardingCompleted", False),
        "onboarding_completed_at": user_doc.get("onboarding_completed_at"),
        "online_presence": user_doc.get("online_presence") or (business.get("online_presence") if business else None),
        "business_type": user_doc.get("business_type") or (business.get("business_type") if business else None),
        "onboarding_step": user_doc.get("onboarding_step", 1),
        "onboarding_status": "completed" if is_team_member else (user_doc.get("onboarding_status") or ("completed" if user_doc.get("onboardingCompleted") else ("in_progress" if (user_doc.get("online_presence") or user_doc.get("onboarding_step", 1) > 1) else "not_started"))),
        "is_pending": is_pending,
        "business_id": str(business["_id"]) if business else None
    })

async def require_admin(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions"
        )
    return current_user


async def require_workspace_owner(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if current_user.get("is_team_member"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the Business Owner can perform this action."
        )
    return current_user


async def require_publish_permission(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if current_user.get("is_team_member") and not current_user.get("can_publish"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Draft-Only mode: Ask your Business Owner to enable publishing permission."
        )
    return current_user


# async def get_current_user_optional(credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False))) -> Optional[CurrentUser]:
#     if not credentials:
#         return None
#     try:
#         payload = decode_access_token(credentials.credentials)
#         ...


async def get_current_user_optional(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
) -> Optional[CurrentUser]:
    
    token: Optional[str] = None
    if credentials and credentials.credentials:
        token = credentials.credentials
    if not token:
        token = request.cookies.get("access_token")
    if not token:
        return None
    try:
        payload = decode_access_token(token)
        if not payload or not payload.get("sub"):
            return None
        from app.core.database import get_database
        db = get_database()
        user_id = payload.get("sub")
        if not ObjectId.is_valid(user_id):
            return None
        user_doc = await db["users"].find_one({"_id": ObjectId(user_id)})
        is_pending = False
        if not user_doc:
            user_doc = await db["pending_users"].find_one({"_id": ObjectId(user_id)})
            is_pending = True
            if not user_doc:
                return None

        # Enforce Single Device Login Session Check
        token_sid = payload.get("sid") or payload.get("session_id")
        active_sid = user_doc.get("active_session_id")
        if active_sid and (not token_sid or str(token_sid) != str(active_sid)):
            return None
        user_phone = user_doc.get("phone_number")
        uid_str = str(user_doc["_id"])

        from app.services.team_service import TeamService
        membership = await TeamService.get_active_or_pending_membership(db, uid_str, user_phone)
        is_team_member = bool(membership)
        workspace_owner_id = str(membership["owner_user_id"]) if membership else uid_str

        business = await db["businesses"].find_one({"$or": [{"ownerId": workspace_owner_id}, {"owner_id": workspace_owner_id}, {"user_id": workspace_owner_id}, {"userId": workspace_owner_id}]})

        def normalize_role(role: Optional[str], account_type: Optional[str] = None) -> Optional[str]:
            if not role:
                return None
            r = str(role).lower().strip()
            if r in ["", "none", "null", "user"]:
                return None
            if r in ["businessman", "business", "merchant", "brand", "entrepreneur", "corporate"]:
                return "businessman"
            if r in ["influencer", "creator"]:
                return "influencer"
            if r in ["admin", "administrator", "superuser"]:
                return "admin"
            return r

        user_phone = user_doc.get("phone_number")
        raw_role = user_doc.get("role")
        raw_account_type = user_doc.get("accountType")
        user_role = normalize_role(raw_role, raw_account_type)
        if not user_role and raw_role:
            user_role = raw_role

        phone_verified = user_doc.get("phone_verified", False)
        if not user_phone or user_role in ["businessman", "influencer", "admin"]:
            phone_verified = True

        return CurrentUser({
            "id": str(user_doc["_id"]),
            "name": user_doc.get("name") or user_doc.get("fullName", "Unknown"),
            "fullName": user_doc.get("fullName") or user_doc.get("name", "Unknown"),
            "phone_number": user_phone,
            "phone_verified": phone_verified,
            "email": user_doc.get("email", ""),
            "role": user_role,
            "accountType": raw_account_type or ("business" if user_role == "businessman" else "personal"),
            "onboardingCompleted": user_doc.get("onboardingCompleted", False),
            "onboarding_completed_at": user_doc.get("onboarding_completed_at"),
            "online_presence": user_doc.get("online_presence") or (business.get("online_presence") if business else None),
            "business_type": user_doc.get("business_type") or (business.get("business_type") if business else None),
            "onboarding_step": user_doc.get("onboarding_step", 1),
            "onboarding_status": user_doc.get("onboarding_status") or ("completed" if user_doc.get("onboardingCompleted") else ("in_progress" if (user_doc.get("online_presence") or user_doc.get("onboarding_step", 1) > 1) else "not_started")),
            "is_pending": is_pending,
            "business_id": str(business["_id"]) if business else None
        })
    except Exception:
        return None

def normalize_role_helper(role: Optional[str], account_type: Optional[str] = None) -> Optional[str]:
    if not role:
        return None
    r = str(role).lower().strip()
    if r in ["", "none", "null", "user"]:
        return None
    if r in ["businessman", "business", "merchant", "brand", "entrepreneur", "corporate"]:
        return "businessman"
    if r in ["influencer", "creator"]:
        return "influencer"
    if r in ["admin", "administrator", "superuser"]:
        return "admin"
    return r

def require_role(*allowed_roles: str):
    normalized_allowed = {normalize_role_helper(r) for r in allowed_roles if r}

    async def dependency(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        user_role = normalize_role_helper(current_user.get("role"))
        if not user_role and current_user.get("business_id"):
            user_role = "businessman"

        if not user_role:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Role selection required before accessing this resource."
            )

        if user_role == "admin" or user_role in normalized_allowed:
            return current_user

        detail_msg = f"Access denied. Required role: {', '.join(allowed_roles)}."
        if "businessman" in normalized_allowed and "influencer" not in normalized_allowed:
            detail_msg = "Access denied. Businessman role required."
        elif "influencer" in normalized_allowed and "businessman" not in normalized_allowed:
            detail_msg = "Access denied. Influencer/Creator role required."

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail_msg
        )
    return dependency

require_businessman = require_role("businessman")
require_influencer = require_role("influencer")

async def require_completed_onboarding(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """
    Enforces authorization on protected businessman dashboard APIs.
    If the user has role 'businessman' but has not completed onboarding,
    access is forbidden with HTTP 403.
    """
    user_role = normalize_role_helper(current_user.get("role"))
    if not user_role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Role selection required before accessing this resource."
        )

    if user_role == "businessman":
        is_completed = bool(
            current_user.get("onboardingCompleted") or
            current_user.get("onboarding_completed_at")
        )
        if not is_completed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Onboarding incomplete. Please complete business onboarding before accessing dashboard."
            )
    return current_user