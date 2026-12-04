"""Unit/integration tests for tools.support API routes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.core.security import CurrentUser, get_current_user, require_admin
from app.main import app
from tools.support.services.support_service import SupportService


class _FakeInsertResult:
    def __init__(self, inserted_id: ObjectId):
        self.inserted_id = inserted_id


class _FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]):
        self._docs = docs

    def sort(self, field: str, direction: int):
        reverse = direction < 0
        self._docs.sort(key=lambda d: d.get(field, ""), reverse=reverse)
        return self

    async def to_list(self, length: int = 200) -> List[Dict[str, Any]]:
        return self._docs[:length]


class _FakeCollection:
    def __init__(self):
        self.docs: List[Dict[str, Any]] = []

    @staticmethod
    def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for key, val in query.items():
            if key == "$or":
                if not any(_FakeCollection._matches(doc, sub) for sub in val):
                    return False
            elif isinstance(val, dict) and "$regex" in val:
                import re

                flags = re.IGNORECASE if "i" in val.get("$options", "") else 0
                if not re.search(val["$regex"], str(doc.get(key, "")), flags):
                    return False
            else:
                if doc.get(key) != val:
                    return False
        return True

    async def insert_one(self, doc: Dict[str, Any]) -> _FakeInsertResult:
        oid = ObjectId()
        stored = {**doc, "_id": oid}
        self.docs.append(stored)
        return _FakeInsertResult(oid)

    async def find_one(self, query: Dict[str, Any]) -> Dict[str, Any] | None:
        for doc in self.docs:
            if self._matches(doc, query):
                return doc
        return None

    def find(self, query: Dict[str, Any]) -> _FakeCursor:
        matched = [d for d in self.docs if self._matches(d, query)]
        return _FakeCursor(matched)

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any]) -> None:
        doc = await self.find_one(query)
        if not doc:
            return
        if "$set" in update:
            doc.update(update["$set"])
        if "$push" in update:
            for field, value in update["$push"].items():
                lst = doc.setdefault(field, [])
                if isinstance(value, dict) and "$each" in value:
                    lst.extend(value["$each"])
                else:
                    lst.append(value)

    async def delete_one(self, query: Dict[str, Any]) -> None:
        self.docs = [d for d in self.docs if not self._matches(d, query)]


@pytest.fixture()
def support_client(monkeypatch):
    fake_col = _FakeCollection()
    monkeypatch.setattr(SupportService, "_collection", staticmethod(lambda: fake_col))

    regular_user = CurrentUser(
        {
            "_id": "user-123",
            "full_name": "Sejal Gupta",
            "email": "sejal@example.com",
            "role": "user",
            "business_name": "Sejal Studio",
        }
    )
    admin_user = CurrentUser(
        {
            "_id": "admin-1",
            "full_name": "Kratika Sharma",
            "email": "admin@dhandagrow.com",
            "role": "admin",
        }
    )

    app.dependency_overrides[get_current_user] = lambda: regular_user
    app.dependency_overrides[require_admin] = lambda: admin_user

    with TestClient(app) as client:
        yield client, fake_col

    app.dependency_overrides.clear()


def test_user_and_admin_and_category_mapping(support_client):
    client, _ = support_client

    # 1. User creates a ticket with refund details
    create_res = client.post(
        "/api/v1/support/tickets",
        json={
            "subject": "Double charge on Pro plan",
            "description": "Charged twice via Cashfree during renewal.",
            "category": "Refund Request",
            "priority": "Critical",
            "refund": {
                "amount": 1999,
                "currency": "INR",
                "transactionId": "txn_12345",
                "gateway": "Cashfree",
                "reason": "Duplicate renewal charge",
            },
        },
    )
    assert create_res.status_code == 201
    ticket = create_res.json()
    ticket_number = ticket["ticketNumber"]
    assert ticket_number.startswith("TKT-")
    assert ticket["status"] == "Open"
    assert len(ticket["messages"]) == 2
    assert "human support agent" in ticket["messages"][1]["text"].lower()
    assert ticket["internalNotes"] == []

    # 2. User lists their tickets
    list_res = client.get("/api/v1/support/tickets")
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1

    # 3. Admin adds an internal note (hidden from user)
    note_res = client.post(
        f"/api/v1/support/admin/tickets/{ticket_number}/notes",
        json={"text": "Verified duplicate charge in gateway logs."},
    )
    assert note_res.status_code == 200
    assert len(note_res.json()["internalNotes"]) == 1

    # User view still hides internal notes
    user_get = client.get(f"/api/v1/support/tickets/{ticket_number}")
    assert user_get.status_code == 200
    assert user_get.json()["internalNotes"] == []

    # 4. Admin replies & assigns
    reply_res = client.post(
        f"/api/v1/support/admin/tickets/{ticket_number}/reply",
        json={"text": "We have initiated your refund.", "status": "In Progress"},
    )
    assert reply_res.status_code == 200
    assert reply_res.json()["status"] == "In Progress"
    assert len(reply_res.json()["messages"]) == 3

    # 5. Admin processes refund -> marks ticket Resolved
    refund_res = client.patch(
        f"/api/v1/support/admin/tickets/{ticket_number}/refund",
        json={"status": "Processed", "note": "Refunded via Cashfree"},
    )
    assert refund_res.status_code == 200
    assert refund_res.json()["refund"]["status"] == "Processed"
    assert refund_res.json()["status"] == "Resolved"

    # 6. Admin stats reflect the resolved ticket
    stats_res = client.get("/api/v1/support/admin/stats")
    assert stats_res.status_code == 200
    assert stats_res.json()["total"] == 1
    assert stats_res.json()["resolved"] == 1

    # 7. User rates the resolved ticket
    rate_res = client.post(
        f"/api/v1/support/tickets/{ticket_number}/rate",
        json={"rating": 5},
    )
    assert rate_res.status_code == 200
    assert rate_res.json()["rating"] == 5

    cases = [
        ("Billing & Plans", "Payment & Billing"),
        ("Website Builder", "Storefront & Domain"),
        ("AI Reel & Post Generation", "AI Generation Issue"),
        ("Account & Login", "General Complaint"),
    ]
    for feature, expected_category in cases:
        res = client.post(
            "/api/v1/support/tickets",
            json={
                "subject": f"Issue with {feature}",
                "description": "Need assistance with this feature.",
                "relatedFeature": feature,
            },
        )
        assert res.status_code == 201
        assert res.json()["category"] == expected_category
