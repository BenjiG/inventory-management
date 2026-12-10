"""
Tests for restocking recommendation and restocking order API endpoints.
"""
from datetime import datetime, timedelta

import pytest

import main

TREND_RANK = {"increasing": 0, "stable": 1, "decreasing": 2}


@pytest.fixture(autouse=True)
def reset_restocking_orders():
    """Restocking orders are module-level in-memory state; isolate each test."""
    main.restocking_orders.clear()
    yield
    main.restocking_orders.clear()


def get_recommendation(client, budget):
    response = client.get(f"/api/restocking/recommendations?budget={budget}")
    assert response.status_code == 200
    return response.json()


class TestRestockRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_recommendation_structure(self, client):
        """Test that the recommendation has all required fields and types."""
        data = get_recommendation(client, 5000)
        for field in ["budget", "items", "total_cost", "remaining_budget", "max_useful_budget"]:
            assert field in data
        assert len(data["items"]) > 0

        for item in data["items"]:
            assert isinstance(item["sku"], str)
            assert isinstance(item["name"], str)
            assert isinstance(item["needed"], int)
            assert isinstance(item["quantity"], int)
            assert isinstance(item["lead_time_days"], int)
            assert isinstance(item["unit_cost"], (int, float))
            assert 0 < item["quantity"] <= item["needed"]
            assert abs(item["line_total"] - item["quantity"] * item["unit_cost"]) < 0.01

    def test_zero_budget_returns_no_items(self, client):
        """Test that a zero budget recommends nothing."""
        data = get_recommendation(client, 0)
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["remaining_budget"] == 0

    @pytest.mark.parametrize("budget", [1, 50, 999.99, 5000, 12345.67, 30000])
    def test_total_cost_within_budget(self, client, budget):
        """Test that planned spend never exceeds the budget."""
        data = get_recommendation(client, budget)
        assert data["total_cost"] <= budget + 0.001
        assert abs(data["total_cost"] - sum(i["line_total"] for i in data["items"])) < 0.01
        assert abs(data["remaining_budget"] - (budget - data["total_cost"])) < 0.01

    def test_large_budget_fills_all_needs(self, client):
        """Test that a budget above max_useful_budget fully covers every item."""
        data = get_recommendation(client, 1_000_000_000)
        assert len(data["items"]) > 0
        for item in data["items"]:
            assert item["quantity"] == item["needed"]
        assert abs(data["total_cost"] - data["max_useful_budget"]) < 0.01
        assert data["remaining_budget"] >= 0

    def test_items_ordered_by_trend_priority(self, client):
        """Test that increasing-trend items come before stable, then decreasing."""
        data = get_recommendation(client, 1_000_000_000)
        ranks = [TREND_RANK[item["trend"]] for item in data["items"]]
        assert ranks == sorted(ranks)

    def test_small_budget_prioritizes_increasing_trend(self, client):
        """Test that with a tight budget, spend goes to increasing-trend items."""
        data = get_recommendation(client, 1000)
        assert len(data["items"]) > 0
        assert all(item["trend"] == "increasing" for item in data["items"])

    def test_needed_accounts_for_on_hand_inventory(self, client):
        """Test that needed = forecasted demand minus stock on hand (PSU-501 is stocked)."""
        forecast = next(f for f in client.get("/api/demand").json() if f["item_sku"] == "PSU-501")
        stock = next(i for i in client.get("/api/inventory").json() if i["sku"] == "PSU-501")
        expected_needed = max(forecast["forecasted_demand"] - stock["quantity_on_hand"], 0)

        data = get_recommendation(client, 1_000_000_000)
        psu = next((i for i in data["items"] if i["sku"] == "PSU-501"), None)
        if expected_needed == 0:
            assert psu is None
        else:
            assert psu["needed"] == expected_needed

    def test_negative_budget_rejected(self, client):
        """Test that a negative budget is a validation error."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422

    @pytest.mark.parametrize("budget", ["inf", "nan"])
    def test_non_finite_budget_rejected(self, client, budget):
        """Test that inf/NaN budgets are validation errors, not server crashes."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        assert response.status_code == 422

    def test_exact_budget_buys_affordable_units(self, client):
        """Test that float rounding never drops a unit the budget can exactly afford."""
        # Budget exactly equal to the first item's full cost must cover it completely.
        first = get_recommendation(client, 1_000_000_000)["items"][0]
        exact_budget = round(first["needed"] * first["unit_cost"], 2)
        data = get_recommendation(client, exact_budget)
        assert data["items"][0]["quantity"] == first["needed"]
        assert data["remaining_budget"] == 0

    def test_missing_budget_rejected(self, client):
        """Test that budget is a required parameter."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 422

    def test_demand_forecasts_include_cost_and_lead_time(self, client):
        """Test that demand forecasts expose the pricing fields restocking relies on."""
        for forecast in client.get("/api/demand").json():
            assert forecast["unit_cost"] > 0
            assert forecast["lead_time_days"] > 0


class TestRestockingOrders:
    """Test suite for /api/restocking-orders."""

    def test_no_orders_initially(self, client):
        """Test that the order list starts empty."""
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restocking_order(self, client):
        """Test submitting an order matches the recommendation for that budget."""
        budget = 8000
        recommendation = get_recommendation(client, budget)

        response = client.post("/api/restocking-orders", json={"budget": budget})
        assert response.status_code == 201

        order = response.json()
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert order["budget"] == budget
        assert order["items"] == recommendation["items"]
        assert abs(order["total_cost"] - recommendation["total_cost"]) < 0.01

    def test_order_lead_time_is_max_item_lead_time(self, client):
        """Test lead time is the slowest item's, and expected delivery follows from it."""
        order = client.post("/api/restocking-orders", json={"budget": 1_000_000_000}).json()

        assert order["lead_time_days"] == max(i["lead_time_days"] for i in order["items"])
        submitted = datetime.fromisoformat(order["submitted_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - submitted == timedelta(days=order["lead_time_days"])

    def test_submitted_order_appears_in_list_newest_first(self, client):
        """Test that submitted orders are listed, newest first, with unique numbers."""
        first = client.post("/api/restocking-orders", json={"budget": 1000}).json()
        second = client.post("/api/restocking-orders", json={"budget": 2000}).json()

        data = client.get("/api/restocking-orders").json()
        assert [o["id"] for o in data] == [second["id"], first["id"]]
        assert first["order_number"] != second["order_number"]

    def test_zero_budget_order_rejected(self, client):
        """Test that an order that would contain no items is rejected."""
        response = client.post("/api/restocking-orders", json={"budget": 0})
        assert response.status_code == 400
        assert "detail" in response.json()
        assert client.get("/api/restocking-orders").json() == []

    def test_negative_budget_order_rejected(self, client):
        """Test that a negative budget fails validation."""
        response = client.post("/api/restocking-orders", json={"budget": -100})
        assert response.status_code == 422

    def test_client_supplied_items_are_ignored(self, client):
        """Test that the server recomputes items rather than trusting the request."""
        response = client.post(
            "/api/restocking-orders",
            json={"budget": 1000, "items": [{"sku": "FAKE", "quantity": 1, "unit_cost": 0.01}]},
        )
        assert response.status_code == 201
        assert all(item["sku"] != "FAKE" for item in response.json()["items"])
