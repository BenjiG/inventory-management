import math
import threading
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Optional
from pydantic import BaseModel, Field
from mock_data import inventory_items, orders, demand_forecasts, backlog_items, spending_summary, monthly_spending, category_spending, recent_transactions, purchase_orders

app = FastAPI(title="Factory Inventory Management System")

# Quarter mapping for date filtering
QUARTER_MAP = {
    'Q1-2025': ['2025-01', '2025-02', '2025-03'],
    'Q2-2025': ['2025-04', '2025-05', '2025-06'],
    'Q3-2025': ['2025-07', '2025-08', '2025-09'],
    'Q4-2025': ['2025-10', '2025-11', '2025-12']
}

def filter_by_month(items: list, month: Optional[str]) -> list:
    """Filter items by month/quarter based on order_date field"""
    if not month or month == 'all':
        return items

    if month.startswith('Q'):
        # Handle quarters
        if month in QUARTER_MAP:
            months = QUARTER_MAP[month]
            return [item for item in items if any(m in item.get('order_date', '') for m in months)]
    else:
        # Direct month match
        return [item for item in items if month in item.get('order_date', '')]

    return items

def apply_filters(items: list, warehouse: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> list:
    """Apply common filters to a list of items"""
    filtered = items

    if warehouse and warehouse != 'all':
        filtered = [item for item in filtered if item.get('warehouse') == warehouse]

    if category and category != 'all':
        filtered = [item for item in filtered if item.get('category', '').lower() == category.lower()]

    if status and status != 'all':
        filtered = [item for item in filtered if item.get('status', '').lower() == status.lower()]

    return filtered

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Data models
class InventoryItem(BaseModel):
    id: str
    sku: str
    name: str
    category: str
    warehouse: str
    quantity_on_hand: int
    reorder_point: int
    unit_cost: float
    location: str
    last_updated: str

class Order(BaseModel):
    id: str
    order_number: str
    customer: str
    items: List[dict]
    status: str
    order_date: str
    expected_delivery: str
    total_value: float
    actual_delivery: Optional[str] = None
    warehouse: Optional[str] = None
    category: Optional[str] = None

class DemandForecast(BaseModel):
    id: str
    item_sku: str
    item_name: str
    current_demand: int
    forecasted_demand: int
    trend: str
    period: str
    # Must be positive: restocking divides the budget by unit_cost.
    unit_cost: float = Field(gt=0)
    lead_time_days: int = Field(ge=0)

class BacklogItem(BaseModel):
    id: str
    order_id: str
    item_sku: str
    item_name: str
    quantity_needed: int
    quantity_available: int
    days_delayed: int
    priority: str
    has_purchase_order: Optional[bool] = False
    # The Dashboard shows "View PO" instead of "Create PO" when this is set.
    purchase_order_id: Optional[str] = None

class PurchaseOrder(BaseModel):
    id: str
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    status: str
    created_date: str
    notes: Optional[str] = None

class CreatePurchaseOrderRequest(BaseModel):
    backlog_item_id: str
    supplier_name: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    unit_cost: float = Field(gt=0)
    expected_delivery_date: Optional[str] = None
    notes: Optional[str] = None

class Task(BaseModel):
    id: str
    title: str
    priority: str
    dueDate: str
    status: str

class CreateTaskRequest(BaseModel):
    title: str = Field(min_length=1)
    priority: str = Field(default='medium', pattern='^(high|medium|low)$')
    dueDate: str

# In-memory stores for user-created records; they reset when the server restarts.
# purchase_orders.json seeds POs; tasks start empty (the client also shows
# its own mock tasks from useAuth). One lock guards both lists and their counters.
tasks: List[dict] = []
records_lock = threading.Lock()
_task_counter = 0
_po_counter = len(purchase_orders)

class RestockRecommendationItem(BaseModel):
    sku: str
    name: str
    trend: str
    needed: int
    quantity: int
    unit_cost: float
    line_total: float
    lead_time_days: int

class RestockRecommendation(BaseModel):
    budget: float
    items: List[RestockRecommendationItem]
    total_cost: float
    remaining_budget: float
    max_useful_budget: float

class CreateRestockingOrderRequest(BaseModel):
    # inf/NaN would pass ge=0 and then crash the cents arithmetic.
    budget: float = Field(ge=0, allow_inf_nan=False)

class RestockingOrder(BaseModel):
    id: str
    order_number: str
    items: List[RestockRecommendationItem]
    total_cost: float
    budget: float
    status: str
    submitted_date: str
    lead_time_days: int
    expected_delivery: str

# Submitted restocking orders live in memory only (reset on server restart),
# consistent with the rest of the mock-data backend.
restocking_orders: List[dict] = []
# Sync routes run in a threadpool; the lock keeps order numbering and the
# append atomic so concurrent submissions can't share an id.
restocking_orders_lock = threading.Lock()

# Lower rank = restocked first. Growing demand is the most urgent to cover,
# shrinking demand the least.
TREND_RANK = {'increasing': 0, 'stable': 1, 'decreasing': 2}

def compute_restock_recommendations(budget: float) -> dict:
    """Greedily allocate a budget across demand-forecast items that need restocking."""
    on_hand_by_sku = {item['sku']: item['quantity_on_hand'] for item in inventory_items}

    candidates = []
    for forecast in demand_forecasts:
        # Most forecast SKUs are not tracked in inventory; treat those as zero
        # stock so the full forecasted demand must be purchased.
        on_hand = on_hand_by_sku.get(forecast['item_sku'], 0)
        needed = max(forecast['forecasted_demand'] - on_hand, 0)
        if needed > 0:
            candidates.append((forecast, needed))

    # Priority: trend first, then the largest spend requirement within a trend,
    # so the most valuable gaps are covered before smaller ones.
    candidates.sort(key=lambda c: (TREND_RANK.get(c[0]['trend'], len(TREND_RANK)),
                                   -c[1] * c[0]['unit_cost']))

    # Allocate in integer cents: float division like 12.6 / 4.2 can yield
    # 2.9999999999999996 and silently drop a unit that the budget can afford.
    remaining_cents = math.floor(round(budget * 100, 6))
    items = []
    for forecast, needed in candidates:
        unit_cost = forecast['unit_cost']
        unit_cost_cents = round(unit_cost * 100)
        # Partial fills are allowed. If not even one unit fits, skip rather than
        # stop: a cheaper, lower-priority item may still fit in what's left.
        quantity = min(needed, remaining_cents // unit_cost_cents)
        if quantity <= 0:
            continue
        line_total_cents = quantity * unit_cost_cents
        remaining_cents -= line_total_cents
        line_total = line_total_cents / 100
        items.append({
            'sku': forecast['item_sku'],
            'name': forecast['item_name'],
            'trend': forecast['trend'],
            'needed': needed,
            'quantity': quantity,
            'unit_cost': unit_cost,
            'line_total': line_total,
            'lead_time_days': forecast['lead_time_days'],
        })

    total_cost = round(sum(i['line_total'] for i in items), 2)
    return {
        'budget': budget,
        'items': items,
        'total_cost': total_cost,
        'remaining_budget': round(budget - total_cost, 2),
        'max_useful_budget': round(sum(n * f['unit_cost'] for f, n in candidates), 2),
    }

# API endpoints
@app.get("/")
def root():
    return {"message": "Factory Inventory Management System API", "version": "1.0.0"}

@app.get("/api/inventory", response_model=List[InventoryItem])
def get_inventory(
    warehouse: Optional[str] = None,
    category: Optional[str] = None
):
    """Get all inventory items with optional filtering"""
    return apply_filters(inventory_items, warehouse, category)

@app.get("/api/inventory/{item_id}", response_model=InventoryItem)
def get_inventory_item(item_id: str):
    """Get a specific inventory item"""
    item = next((item for item in inventory_items if item["id"] == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.get("/api/orders", response_model=List[Order])
def get_orders(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get all orders with optional filtering"""
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)
    return filtered_orders

@app.get("/api/orders/{order_id}", response_model=Order)
def get_order(order_id: str):
    """Get a specific order"""
    order = next((order for order in orders if order["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/api/demand", response_model=List[DemandForecast])
def get_demand_forecasts():
    """Get demand forecasts"""
    return demand_forecasts

@app.get("/api/backlog", response_model=List[BacklogItem])
def get_backlog():
    """Get backlog items with purchase order status"""
    # Add has_purchase_order flag to each backlog item
    result = []
    for item in backlog_items:
        item_dict = dict(item)
        # Check if this backlog item has a purchase order
        po = next((po for po in purchase_orders if po["backlog_item_id"] == item["id"]), None)
        item_dict["has_purchase_order"] = po is not None
        item_dict["purchase_order_id"] = po["id"] if po else None
        result.append(item_dict)
    return result

@app.post("/api/purchase-orders", response_model=PurchaseOrder, status_code=201)
def create_purchase_order(request: CreatePurchaseOrderRequest):
    """Create a purchase order for a backlog item (one PO per backlog item)"""
    global _po_counter
    if not any(item["id"] == request.backlog_item_id for item in backlog_items):
        raise HTTPException(status_code=404, detail="Backlog item not found")
    now = datetime.now().replace(microsecond=0)
    with records_lock:
        if any(po["backlog_item_id"] == request.backlog_item_id for po in purchase_orders):
            raise HTTPException(status_code=409, detail="A purchase order already exists for this backlog item")
        _po_counter += 1
        po = {
            'id': f"PO-{now.year}-{_po_counter:04d}",
            'backlog_item_id': request.backlog_item_id,
            'supplier_name': request.supplier_name,
            'quantity': request.quantity,
            'unit_cost': request.unit_cost,
            # Default to two weeks out when the client doesn't pick a date.
            'expected_delivery_date': request.expected_delivery_date or (now + timedelta(days=14)).date().isoformat(),
            'status': 'pending',
            'created_date': now.isoformat(),
            'notes': request.notes,
        }
        purchase_orders.append(po)
    return po

@app.get("/api/purchase-orders/{backlog_item_id}", response_model=PurchaseOrder)
def get_purchase_order_by_backlog_item(backlog_item_id: str):
    """Get the purchase order attached to a backlog item"""
    po = next((po for po in purchase_orders if po["backlog_item_id"] == backlog_item_id), None)
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    return po

@app.get("/api/tasks", response_model=List[Task])
def get_tasks():
    """List user-created tasks, newest first"""
    return list(reversed(tasks))

@app.post("/api/tasks", response_model=Task, status_code=201)
def create_task(request: CreateTaskRequest):
    """Create a pending task"""
    global _task_counter
    with records_lock:
        _task_counter += 1
        # Prefixed ids can't collide with the client's numeric mock task ids.
        task = {'id': f"task-{_task_counter}", 'status': 'pending', **request.model_dump()}
        tasks.append(task)
    return task

@app.patch("/api/tasks/{task_id}", response_model=Task)
def toggle_task(task_id: str):
    """Toggle a task between pending and completed"""
    with records_lock:
        task = next((t for t in tasks if t['id'] == task_id), None)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        task['status'] = 'pending' if task['status'] == 'completed' else 'completed'
    return task

@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str):
    """Delete a task"""
    with records_lock:
        index = next((i for i, t in enumerate(tasks) if t['id'] == task_id), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Task not found")
        tasks.pop(index)
    return {"deleted": task_id}

@app.get("/api/restocking/recommendations", response_model=RestockRecommendation)
def get_restock_recommendations(budget: float = Query(..., ge=0, allow_inf_nan=False)):
    """Recommend restock quantities from the demand forecast within a budget"""
    return compute_restock_recommendations(budget)

@app.post("/api/restocking-orders", response_model=RestockingOrder, status_code=201)
def create_restocking_order(request: CreateRestockingOrderRequest):
    """Submit a restocking order for the current recommendation at the given budget"""
    # Recompute server-side so prices and quantities can't be tampered with by the client.
    recommendation = compute_restock_recommendations(request.budget)
    if not recommendation['items']:
        raise HTTPException(status_code=400, detail="Budget is too small to restock any item")

    submitted = datetime.now().replace(microsecond=0)
    # An order arrives only when its slowest item does.
    lead_time_days = max(item['lead_time_days'] for item in recommendation['items'])
    with restocking_orders_lock:
        sequence = len(restocking_orders) + 1
        order = {
            'id': f"rst-{sequence}",
            'order_number': f"RST-{submitted.year}-{sequence:04d}",
            'items': recommendation['items'],
            'total_cost': recommendation['total_cost'],
            'budget': request.budget,
            'status': 'Submitted',
            'submitted_date': submitted.isoformat(),
            'lead_time_days': lead_time_days,
            'expected_delivery': (submitted + timedelta(days=lead_time_days)).isoformat(),
        }
        restocking_orders.append(order)
    return order

@app.get("/api/restocking-orders", response_model=List[RestockingOrder])
def get_restocking_orders():
    """List submitted restocking orders, newest first"""
    return list(reversed(restocking_orders))

@app.get("/api/dashboard/summary")
def get_dashboard_summary(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get summary statistics for dashboard with optional filtering"""
    # Filter inventory
    filtered_inventory = apply_filters(inventory_items, warehouse, category)

    # Filter orders
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)

    total_inventory_value = sum(item["quantity_on_hand"] * item["unit_cost"] for item in filtered_inventory)
    low_stock_items = len([item for item in filtered_inventory if item["quantity_on_hand"] <= item["reorder_point"]])
    pending_orders = len([order for order in filtered_orders if order["status"] in ["Processing", "Backordered"]])
    total_backlog_items = len(backlog_items)

    return {
        "total_inventory_value": round(total_inventory_value, 2),
        "low_stock_items": low_stock_items,
        "pending_orders": pending_orders,
        "total_backlog_items": total_backlog_items,
        "total_orders_value": sum(order["total_value"] for order in filtered_orders)
    }

@app.get("/api/spending/summary")
def get_spending_summary():
    """Get spending summary statistics"""
    return spending_summary

@app.get("/api/spending/monthly")
def get_monthly_spending():
    """Get monthly spending breakdown"""
    return monthly_spending

@app.get("/api/spending/categories")
def get_category_spending():
    """Get spending by category"""
    return category_spending

@app.get("/api/spending/transactions")
def get_recent_transactions():
    """Get recent transactions"""
    return recent_transactions

@app.get("/api/reports/quarterly")
def get_quarterly_reports():
    """Get quarterly performance reports"""
    # Calculate quarterly statistics from orders
    quarters = {}

    for order in orders:
        order_date = order.get('order_date', '')
        # Determine quarter
        if '2025-01' in order_date or '2025-02' in order_date or '2025-03' in order_date:
            quarter = 'Q1-2025'
        elif '2025-04' in order_date or '2025-05' in order_date or '2025-06' in order_date:
            quarter = 'Q2-2025'
        elif '2025-07' in order_date or '2025-08' in order_date or '2025-09' in order_date:
            quarter = 'Q3-2025'
        elif '2025-10' in order_date or '2025-11' in order_date or '2025-12' in order_date:
            quarter = 'Q4-2025'
        else:
            continue

        if quarter not in quarters:
            quarters[quarter] = {
                'quarter': quarter,
                'total_orders': 0,
                'total_revenue': 0,
                'delivered_orders': 0,
                'avg_order_value': 0
            }

        quarters[quarter]['total_orders'] += 1
        quarters[quarter]['total_revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            quarters[quarter]['delivered_orders'] += 1

    # Calculate averages and fulfillment rate
    result = []
    for q, data in quarters.items():
        if data['total_orders'] > 0:
            data['avg_order_value'] = round(data['total_revenue'] / data['total_orders'], 2)
            data['fulfillment_rate'] = round((data['delivered_orders'] / data['total_orders']) * 100, 1)
        result.append(data)

    # Sort by quarter
    result.sort(key=lambda x: x['quarter'])
    return result

@app.get("/api/reports/monthly-trends")
def get_monthly_trends():
    """Get month-over-month trends"""
    months = {}

    for order in orders:
        order_date = order.get('order_date', '')
        if not order_date:
            continue

        # Extract month (format: YYYY-MM-DD)
        month = order_date[:7]  # Gets YYYY-MM

        if month not in months:
            months[month] = {
                'month': month,
                'order_count': 0,
                'revenue': 0,
                'delivered_count': 0
            }

        months[month]['order_count'] += 1
        months[month]['revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            months[month]['delivered_count'] += 1

    # Convert to list and sort
    result = list(months.values())
    result.sort(key=lambda x: x['month'])
    return result

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
