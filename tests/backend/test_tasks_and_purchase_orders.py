"""
Tests for task and purchase order API endpoints.
"""
import pytest

import main


@pytest.fixture(autouse=True)
def reset_records():
    """Tasks and purchase orders are module-level in-memory state; isolate each test.

    purchase_orders is seeded from JSON, so restore that snapshot rather than clearing it.
    """
    seeded_pos = list(main.purchase_orders)
    main.tasks.clear()
    yield
    main.tasks.clear()
    main.purchase_orders[:] = seeded_pos


def make_task(client, **overrides):
    payload = {"title": "Check Q4 stock", "priority": "high", "dueDate": "2025-12-15", **overrides}
    response = client.post("/api/tasks", json=payload)
    assert response.status_code == 201
    return response.json()


def first_backlog_item_without_po(client):
    items = client.get("/api/backlog").json()
    return next(item for item in items if not item["has_purchase_order"])


def make_po(client, backlog_item_id, **overrides):
    payload = {
        "backlog_item_id": backlog_item_id,
        "supplier_name": "Acme Supply",
        "quantity": 350,
        "unit_cost": 12.5,
        **overrides,
    }
    return client.post("/api/purchase-orders", json=payload)


class TestTaskEndpoints:
    """Test suite for task endpoints."""

    def test_get_all_tasks_empty(self, client):
        """Test that no tasks exist before any are created."""
        response = client.get("/api/tasks")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_task(self, client):
        """Test creating a task returns it as pending with an id."""
        task = make_task(client)
        assert task["title"] == "Check Q4 stock"
        assert task["priority"] == "high"
        assert task["dueDate"] == "2025-12-15"
        assert task["status"] == "pending"
        assert task["id"].startswith("task-")

    def test_get_tasks_newest_first(self, client):
        """Test that tasks are listed newest first."""
        first = make_task(client, title="First")
        second = make_task(client, title="Second")
        ids = [t["id"] for t in client.get("/api/tasks").json()]
        assert ids == [second["id"], first["id"]]

    def test_create_task_default_priority(self, client):
        """Test that priority defaults to medium."""
        response = client.post("/api/tasks", json={"title": "No priority", "dueDate": "2025-12-15"})
        assert response.status_code == 201
        assert response.json()["priority"] == "medium"

    @pytest.mark.parametrize("payload", [
        {"title": "", "dueDate": "2025-12-15"},
        {"title": "Bad priority", "priority": "urgent", "dueDate": "2025-12-15"},
        {"title": "No due date"},
    ])
    def test_create_task_invalid(self, client, payload):
        """Test that invalid task payloads are rejected."""
        response = client.post("/api/tasks", json=payload)
        assert response.status_code == 422

    def test_toggle_task(self, client):
        """Test that toggling flips a task between pending and completed."""
        task = make_task(client)
        response = client.patch(f"/api/tasks/{task['id']}")
        assert response.status_code == 200
        assert response.json()["status"] == "completed"

        response = client.patch(f"/api/tasks/{task['id']}")
        assert response.json()["status"] == "pending"

    def test_delete_task(self, client):
        """Test that a deleted task no longer appears in the list."""
        task = make_task(client)
        response = client.delete(f"/api/tasks/{task['id']}")
        assert response.status_code == 200
        assert client.get("/api/tasks").json() == []

    @pytest.mark.parametrize("method", ["patch", "delete"])
    def test_nonexistent_task(self, client, method):
        """Test that toggling or deleting an unknown task returns 404."""
        response = getattr(client, method)("/api/tasks/task-999")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()


class TestPurchaseOrderEndpoints:
    """Test suite for purchase order endpoints."""

    def test_backlog_includes_purchase_order_id(self, client):
        """Test that backlog items expose purchase_order_id alongside has_purchase_order."""
        for item in client.get("/api/backlog").json():
            assert "purchase_order_id" in item
            assert (item["purchase_order_id"] is not None) == item["has_purchase_order"]

    def test_create_purchase_order(self, client):
        """Test creating a PO for a backlog item."""
        item = first_backlog_item_without_po(client)
        response = make_po(client, item["id"], notes="Rush order")
        assert response.status_code == 201

        po = response.json()
        assert po["backlog_item_id"] == item["id"]
        assert po["supplier_name"] == "Acme Supply"
        assert po["quantity"] == 350
        assert abs(po["unit_cost"] - 12.5) < 0.01
        assert po["status"] == "pending"
        assert po["notes"] == "Rush order"
        assert po["id"].startswith("PO-")
        # Defaults to an ISO date when the client doesn't supply one
        assert len(po["expected_delivery_date"]) == 10
        assert "T" in po["created_date"]

    def test_create_purchase_order_keeps_delivery_date(self, client):
        """Test that a client-supplied delivery date is stored as-is."""
        item = first_backlog_item_without_po(client)
        response = make_po(client, item["id"], expected_delivery_date="2026-01-31")
        assert response.json()["expected_delivery_date"] == "2026-01-31"

    def test_created_purchase_order_is_linked_to_backlog(self, client):
        """Test that the backlog and lookup endpoints reflect a newly created PO."""
        item = first_backlog_item_without_po(client)
        po = make_po(client, item["id"]).json()

        backlog = {b["id"]: b for b in client.get("/api/backlog").json()}
        assert backlog[item["id"]]["has_purchase_order"] is True
        assert backlog[item["id"]]["purchase_order_id"] == po["id"]

        response = client.get(f"/api/purchase-orders/{item['id']}")
        assert response.status_code == 200
        assert response.json() == po

    def test_create_duplicate_purchase_order(self, client):
        """Test that a second PO for the same backlog item is rejected."""
        item = first_backlog_item_without_po(client)
        assert make_po(client, item["id"]).status_code == 201
        response = make_po(client, item["id"])
        assert response.status_code == 409

    def test_create_purchase_order_unknown_backlog_item(self, client):
        """Test that a PO for an unknown backlog item returns 404."""
        response = make_po(client, "nonexistent-999")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    @pytest.mark.parametrize("overrides", [
        {"supplier_name": ""},
        {"quantity": 0},
        {"unit_cost": -1},
    ])
    def test_create_purchase_order_invalid(self, client, overrides):
        """Test that invalid PO payloads are rejected."""
        item = first_backlog_item_without_po(client)
        response = make_po(client, item["id"], **overrides)
        assert response.status_code == 422

    def test_get_nonexistent_purchase_order(self, client):
        """Test that looking up a PO for a backlog item without one returns 404."""
        item = first_backlog_item_without_po(client)
        response = client.get(f"/api/purchase-orders/{item['id']}")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()
