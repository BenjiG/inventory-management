<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="initializing" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="loadError && !recommendations" class="error">{{ loadError }}</div>
    <div v-else>
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.budgetTitle') }}</h3>
        </div>
        <div class="budget-control">
          <label class="budget-label" for="budget-slider">{{ t('restocking.budgetLabel') }}</label>
          <input
            id="budget-slider"
            v-model.number="budget"
            type="range"
            min="0"
            :max="sliderMax"
            :step="SLIDER_STEP"
            class="budget-slider"
          />
          <div class="budget-readout">{{ formatCurrency(budget) }}</div>
        </div>
      </div>

      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.stats.budget') }}</div>
          <div class="stat-value">{{ formatCurrency(budget) }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.stats.plannedSpend') }}</div>
          <div class="stat-value">{{ formatCurrencyWithDecimals(totalCost, 2) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.stats.remaining') }}</div>
          <div class="stat-value">{{ formatCurrencyWithDecimals(remainingBudget, 2) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.stats.maxLeadTime') }}</div>
          <div class="stat-value">{{ t('restocking.days', { count: maxLeadTime }) }}</div>
        </div>
      </div>

      <div v-if="orderSuccess" class="banner banner-success" role="status">
        <span>
          {{ t('restocking.orderSuccess', {
            orderNumber: orderSuccess.order_number,
            total: formatCurrencyWithDecimals(orderSuccess.total_cost, 2),
            delivery: formatDate(orderSuccess.expected_delivery)
          }) }}
        </span>
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="banner banner-error" role="alert">{{ orderError }}</div>
      <div v-if="loadError" class="banner banner-error" role="alert">{{ loadError }}</div>

      <div class="card" :class="{ refreshing }">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ items.length }})</h3>
          <button
            type="button"
            class="place-order-btn"
            :disabled="items.length === 0 || submitting || refreshing || !!orderSuccess"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.submitting') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="items.length === 0" class="empty-state">{{ t('restocking.empty') }}</div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.needed') }}</th>
                <th class="num">{{ t('restocking.table.recommendedQty') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku">
                <td>
                  <div class="item-name">{{ translateProductName(item.name) }}</div>
                  <div class="item-sku">{{ item.sku }}</div>
                </td>
                <td>
                  <span :class="['badge', getTrendClass(item.trend)]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td class="num">{{ item.needed.toLocaleString('en-US') }}</td>
                <td class="num">
                  <strong>{{ item.quantity.toLocaleString('en-US') }}</strong>
                  <span v-if="item.quantity < item.needed" class="partial-marker">{{ t('restocking.partial') }}</span>
                </td>
                <td class="num">{{ formatCurrencyWithDecimals(item.unit_cost, 2) }}</td>
                <td class="num"><strong>{{ formatCurrencyWithDecimals(item.line_total, 2) }}</strong></td>
                <td class="num">{{ t('restocking.days', { count: item.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency as formatCurrencyUtil, formatCurrencyWithDecimals as formatDecimalsUtil } from '../utils/currency'

const SLIDER_STEP = 100
const DEBOUNCE_MS = 250
// Large enough that the backend never runs out of budget, so the response's
// max_useful_budget tells us the cost of covering every need.
const UNLIMITED_BUDGET = 1e9

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const initializing = ref(true)
    const refreshing = ref(false)
    const loadError = ref(null)
    const sliderMax = ref(0)
    const budget = ref(0)
    const recommendations = ref(null)

    const submitting = ref(false)
    const orderSuccess = ref(null)
    const orderError = ref(null)

    let debounceTimer = null
    // Incremented per request; only the latest response may update state, so a slow
    // earlier response cannot overwrite a newer one.
    let requestId = 0
    let unmounted = false

    const items = computed(() => recommendations.value?.items ?? [])
    const totalCost = computed(() => recommendations.value?.total_cost ?? 0)
    const remainingBudget = computed(() => recommendations.value?.remaining_budget ?? budget.value)
    const maxLeadTime = computed(() =>
      items.value.reduce((max, item) => Math.max(max, item.lead_time_days), 0)
    )

    const formatCurrency = (value) => formatCurrencyUtil(value, currentCurrency.value)
    const formatCurrencyWithDecimals = (value, decimals) =>
      formatDecimalsUtil(value, currentCurrency.value, decimals)

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return dateString
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return date.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' })
    }

    const getTrendClass = (trend) => {
      const trendMap = { increasing: 'success', stable: 'info', decreasing: 'warning' }
      return trendMap[trend] || 'info'
    }

    const loadRecommendations = async () => {
      const id = ++requestId
      refreshing.value = true
      try {
        const data = await api.getRestockRecommendations(budget.value)
        if (id !== requestId) return
        recommendations.value = data
        loadError.value = null
      } catch (err) {
        if (id !== requestId) return
        // Drop the stale plan so it can't be ordered under the new budget.
        recommendations.value = null
        loadError.value = t('restocking.loadError')
        console.error('Failed to load recommendations:', err)
      } finally {
        if (id === requestId) refreshing.value = false
      }
    }

    // Any budget change invalidates the previous order confirmation.
    watch(budget, () => {
      if (initializing.value) return
      orderSuccess.value = null
      orderError.value = null
      // Mark as refreshing during the debounce window too, so Place Order stays
      // disabled until the table reflects the slider's current budget.
      refreshing.value = true
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(loadRecommendations, DEBOUNCE_MS)
    })

    const initialize = async () => {
      try {
        const data = await api.getRestockRecommendations(UNLIMITED_BUDGET)
        if (unmounted) return
        // Round up to the next 1000 so the slider can always reach the full cost.
        sliderMax.value = Math.ceil(data.max_useful_budget / 1000) * 1000
        // Default to half the range, snapped to the slider step.
        budget.value = Math.round(sliderMax.value / 2 / SLIDER_STEP) * SLIDER_STEP
        // Let the budget watcher flush while `initializing` is still true, so the
        // programmatic default does not schedule a second, debounced fetch.
        await nextTick()
        if (unmounted) return
        initializing.value = false
        await loadRecommendations()
      } catch (err) {
        if (unmounted) return
        loadError.value = t('restocking.loadError')
        initializing.value = false
        console.error('Failed to initialize restocking:', err)
      }
    }

    const placeOrder = async () => {
      if (submitting.value || items.value.length === 0) return
      submitting.value = true
      orderSuccess.value = null
      orderError.value = null
      try {
        // Submit the budget the displayed plan was computed for, so the order
        // always matches what the user is looking at.
        orderSuccess.value = await api.createRestockingOrder(recommendations.value.budget)
      } catch (err) {
        // The server returns a 400 detail when the budget cannot buy any item.
        orderError.value = err.response?.data?.detail
          ? `${t('restocking.orderError')}: ${err.response.data.detail}`
          : t('restocking.orderError')
        console.error('Failed to place order:', err)
      } finally {
        submitting.value = false
      }
    }

    onMounted(initialize)

    onUnmounted(() => {
      unmounted = true
      clearTimeout(debounceTimer)
      // Invalidate in-flight requests so they cannot update an unmounted view.
      requestId++
    })

    return {
      t,
      SLIDER_STEP,
      initializing,
      refreshing,
      loadError,
      sliderMax,
      budget,
      recommendations,
      items,
      totalCost,
      remainingBudget,
      maxLeadTime,
      submitting,
      orderSuccess,
      orderError,
      formatCurrency,
      formatCurrencyWithDecimals,
      formatDate,
      getTrendClass,
      translateProductName,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-control {
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: center;
  gap: 1rem;
}

.budget-label {
  color: #64748b;
  font-size: 0.875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.budget-slider {
  width: 100%;
  accent-color: #0f172a;
}

.budget-readout {
  min-width: 7rem;
  text-align: right;
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: -0.025em;
}

.card.refreshing table {
  opacity: 0.6;
  transition: opacity 0.15s ease;
}

.place-order-btn {
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  padding: 0.5rem 1rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:hover:not(:disabled) {
  background: #1e293b;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.num {
  text-align: right;
}

.item-name {
  font-weight: 500;
  color: #0f172a;
}

.item-sku {
  font-size: 0.75rem;
  color: #64748b;
}

.partial-marker {
  display: inline-block;
  margin-left: 0.5rem;
  padding: 0.125rem 0.375rem;
  border-radius: 4px;
  background: #fed7aa;
  color: #92400e;
  font-size: 0.688rem;
  font-weight: 600;
  text-transform: uppercase;
}

.empty-state {
  text-align: center;
  padding: 2rem;
  color: #64748b;
  font-size: 0.938rem;
}

.banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.875rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.25rem;
  font-size: 0.938rem;
}

.banner-success {
  background: #d1fae5;
  border: 1px solid #a7f3d0;
  color: #065f46;
}

.banner-error {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

.banner-link {
  color: inherit;
  font-weight: 600;
  text-decoration: underline;
  white-space: nowrap;
}
</style>
