<template>
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="isOpen && backlogItem" class="modal-overlay" @click="close">
        <div class="modal-container" @click.stop>
          <div class="modal-header">
            <h3 class="modal-title">{{ mode === 'create' ? t('purchaseOrder.createTitle') : t('purchaseOrder.viewTitle') }}</h3>
            <button class="close-button" @click="close" :aria-label="t('common.close')">
              <svg width="20" height="20" viewBox="0 0 20 20" fill="none">
                <path d="M15 5L5 15M5 5L15 15" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
              </svg>
            </button>
          </div>

          <div class="modal-body">
            <div class="item-summary">
              <div class="item-name">{{ translateProductName(backlogItem.item_name) }}</div>
              <div class="item-meta">{{ backlogItem.item_sku }} &middot; {{ backlogItem.order_id }}</div>
            </div>

            <div v-if="error" class="error-banner" role="alert">{{ error }}</div>

            <!-- Create mode -->
            <form v-if="mode === 'create'" class="po-form" @submit.prevent="submit" novalidate>
              <div class="form-field">
                <label for="po-supplier">{{ t('purchaseOrder.supplier') }} *</label>
                <input id="po-supplier" v-model="form.supplier_name" type="text" maxlength="120" />
                <span v-if="fieldErrors.supplier_name" class="field-error">{{ fieldErrors.supplier_name }}</span>
              </div>
              <div class="form-row">
                <div class="form-field">
                  <label for="po-quantity">{{ t('purchaseOrder.quantity') }} *</label>
                  <input id="po-quantity" v-model.number="form.quantity" type="number" min="1" step="1" />
                  <span v-if="fieldErrors.quantity" class="field-error">{{ fieldErrors.quantity }}</span>
                </div>
                <div class="form-field">
                  <label for="po-unit-cost">{{ t('purchaseOrder.unitCost') }} (USD) *</label>
                  <input id="po-unit-cost" v-model.number="form.unit_cost" type="number" min="0" step="0.01" />
                  <span v-if="fieldErrors.unit_cost" class="field-error">{{ fieldErrors.unit_cost }}</span>
                </div>
              </div>
              <div class="form-field">
                <label for="po-date">{{ t('purchaseOrder.expectedDelivery') }}</label>
                <input id="po-date" v-model="form.expected_delivery_date" type="date" />
              </div>
              <div class="form-field">
                <label for="po-notes">{{ t('purchaseOrder.notes') }}</label>
                <textarea id="po-notes" v-model="form.notes" rows="3"></textarea>
              </div>
              <div class="total-line" v-if="createTotal > 0">
                <span>{{ t('purchaseOrder.total') }}</span>
                <strong>{{ formatCurrency(createTotal, currentCurrency) }}</strong>
              </div>
            </form>

            <!-- View mode -->
            <div v-else>
              <div v-if="loadingPO" class="loading-text">{{ t('purchaseOrder.loadingPO') }}</div>
              <div v-else-if="po" class="info-grid">
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.poId') }}</div>
                  <div class="info-value mono">{{ po.id }}</div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.status') }}</div>
                  <div class="info-value"><span class="badge info">{{ po.status }}</span></div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.supplier') }}</div>
                  <div class="info-value">{{ po.supplier_name }}</div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.quantity') }}</div>
                  <div class="info-value">{{ po.quantity }}</div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.unitCost') }}</div>
                  <div class="info-value">{{ formatCurrencyWithDecimals(po.unit_cost, currentCurrency, 2) }}</div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.total') }}</div>
                  <div class="info-value"><strong>{{ formatCurrency(po.quantity * po.unit_cost, currentCurrency) }}</strong></div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.expectedDelivery') }}</div>
                  <div class="info-value">{{ formatDate(po.expected_delivery_date) }}</div>
                </div>
                <div class="info-item">
                  <div class="info-label">{{ t('purchaseOrder.createdDate') }}</div>
                  <div class="info-value">{{ formatDate(po.created_date) }}</div>
                </div>
                <div class="info-item full" v-if="po.notes">
                  <div class="info-label">{{ t('purchaseOrder.notes') }}</div>
                  <div class="info-value">{{ po.notes }}</div>
                </div>
              </div>
            </div>
          </div>

          <div class="modal-footer">
            <button class="btn-secondary" type="button" @click="close">
              {{ mode === 'create' ? t('common.cancel') : t('common.close') }}
            </button>
            <button v-if="mode === 'create'" class="btn-primary" type="button" :disabled="submitting" @click="submit">
              {{ submitting ? t('purchaseOrder.submitting') : t('purchaseOrder.submit') }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { ref, reactive, computed, watch } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const props = defineProps({
  isOpen: { type: Boolean, default: false },
  backlogItem: { type: Object, default: null },
  mode: { type: String, default: 'create' } // 'create' | 'view'
})

const emit = defineEmits(['close', 'po-created'])

const { t, translateProductName, currentCurrency, currentLocale } = useI18n()

const form = reactive({
  supplier_name: '',
  quantity: 1,
  unit_cost: null,
  expected_delivery_date: '',
  notes: ''
})
const fieldErrors = reactive({})
const error = ref('')
const submitting = ref(false)
const po = ref(null)
const loadingPO = ref(false)

const createTotal = computed(() => {
  const q = Number(form.quantity)
  const c = Number(form.unit_cost)
  return q > 0 && c > 0 ? q * c : 0
})

const resetForm = () => {
  const item = props.backlogItem
  // Default order quantity covers the shortfall
  const shortage = item ? item.quantity_needed - item.quantity_available : 1
  form.supplier_name = ''
  form.quantity = shortage > 0 ? shortage : 1
  form.unit_cost = null
  form.expected_delivery_date = ''
  form.notes = ''
  Object.keys(fieldErrors).forEach(k => delete fieldErrors[k])
  error.value = ''
  submitting.value = false
}

const loadPO = async () => {
  po.value = null
  error.value = ''
  loadingPO.value = true
  try {
    po.value = await api.getPurchaseOrderByBacklogItem(props.backlogItem.id)
  } catch (err) {
    error.value = err.response?.status === 404 ? t('purchaseOrder.errNotFound') : t('purchaseOrder.errLoad')
  } finally {
    loadingPO.value = false
  }
}

// Reset/load whenever the modal opens (or switches item/mode while open)
watch(
  () => [props.isOpen, props.backlogItem?.id, props.mode],
  () => {
    if (!props.isOpen || !props.backlogItem) return
    if (props.mode === 'view') loadPO()
    else resetForm()
  },
  { immediate: true }
)

const validate = () => {
  Object.keys(fieldErrors).forEach(k => delete fieldErrors[k])
  if (!form.supplier_name.trim()) fieldErrors.supplier_name = t('purchaseOrder.errSupplier')
  if (!(Number(form.quantity) > 0)) fieldErrors.quantity = t('purchaseOrder.errQuantity')
  if (!(Number(form.unit_cost) > 0)) fieldErrors.unit_cost = t('purchaseOrder.errUnitCost')
  return Object.keys(fieldErrors).length === 0
}

const submit = async () => {
  error.value = ''
  if (!validate()) return
  submitting.value = true
  const payload = {
    backlog_item_id: props.backlogItem.id,
    supplier_name: form.supplier_name.trim(),
    quantity: Number(form.quantity),
    unit_cost: Number(form.unit_cost)
  }
  if (form.expected_delivery_date) payload.expected_delivery_date = form.expected_delivery_date
  if (form.notes.trim()) payload.notes = form.notes.trim()

  try {
    const created = await api.createPurchaseOrder(payload)
    emit('po-created', created)
  } catch (err) {
    const status = err.response?.status
    if (status === 404) error.value = t('purchaseOrder.errNotFound')
    else if (status === 409) error.value = t('purchaseOrder.errConflict')
    else if (status === 422) {
      const detail = err.response?.data?.detail
      error.value = Array.isArray(detail)
        ? detail.map(d => d.msg).join('; ')
        : (detail || t('purchaseOrder.errGeneric'))
    } else error.value = t('purchaseOrder.errGeneric')
  } finally {
    submitting.value = false
  }
}

const close = () => emit('close')

const formatDate = (value) => {
  if (!value) return '-'
  const d = new Date(value)
  if (isNaN(d.getTime())) return '-'
  return d.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
    year: 'numeric', month: 'short', day: 'numeric'
  })
}
</script>

<style scoped>
.modal-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 2000;
  padding: 1rem;
}

.modal-container {
  background: white;
  border-radius: 12px;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.15);
  max-width: 600px;
  width: 100%;
  max-height: 90vh;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1.25rem 1.5rem;
  border-bottom: 1px solid #e2e8f0;
}

.modal-title {
  font-size: 1.25rem;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: -0.025em;
}

.close-button {
  background: none;
  border: none;
  color: #64748b;
  cursor: pointer;
  padding: 0.5rem;
  display: flex;
  border-radius: 6px;
}

.close-button:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.modal-body {
  flex: 1;
  overflow-y: auto;
  padding: 1.5rem;
}

.item-summary {
  padding-bottom: 1rem;
  margin-bottom: 1.25rem;
  border-bottom: 1px solid #e2e8f0;
}

.item-name {
  font-size: 1.125rem;
  font-weight: 700;
  color: #0f172a;
}

.item-meta {
  font-size: 0.813rem;
  color: #64748b;
  font-family: 'Monaco', 'Courier New', monospace;
  margin-top: 0.25rem;
}

.error-banner {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  padding: 0.75rem 1rem;
  border-radius: 8px;
  font-size: 0.875rem;
  margin-bottom: 1rem;
}

.po-form {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 1rem;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.form-field label {
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #64748b;
}

.form-field input,
.form-field textarea {
  padding: 0.625rem 0.75rem;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 0.875rem;
  font-family: inherit;
  color: #0f172a;
}

.form-field input:focus,
.form-field textarea:focus {
  outline: none;
  border-color: #3b82f6;
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.15);
}

.field-error {
  font-size: 0.75rem;
  color: #dc2626;
}

.total-line {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.75rem 1rem;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 0.875rem;
  color: #475569;
}

.total-line strong {
  color: #0f172a;
  font-size: 1rem;
}

.loading-text {
  text-align: center;
  color: #64748b;
  padding: 1.5rem;
  font-size: 0.875rem;
}

.info-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 1.25rem;
}

.info-item {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.info-item.full {
  grid-column: 1 / -1;
}

.info-label {
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #64748b;
}

.info-value {
  font-size: 0.938rem;
  color: #0f172a;
  font-weight: 500;
}

.info-value.mono {
  font-family: 'Monaco', 'Courier New', monospace;
  color: #2563eb;
}

.modal-footer {
  padding: 1rem 1.5rem;
  border-top: 1px solid #e2e8f0;
  display: flex;
  justify-content: flex-end;
  gap: 0.75rem;
}

.btn-secondary,
.btn-primary {
  padding: 0.625rem 1.25rem;
  border-radius: 8px;
  font-weight: 500;
  font-size: 0.875rem;
  cursor: pointer;
  transition: all 0.15s ease;
  font-family: inherit;
}

.btn-secondary {
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  color: #334155;
}

.btn-secondary:hover {
  background: #e2e8f0;
}

.btn-primary {
  background: #3b82f6;
  border: 1px solid #3b82f6;
  color: white;
}

.btn-primary:hover:not(:disabled) {
  background: #2563eb;
}

.btn-primary:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.modal-enter-active,
.modal-leave-active {
  transition: opacity 0.2s ease;
}

.modal-enter-from,
.modal-leave-to {
  opacity: 0;
}

@media (max-width: 520px) {
  .form-row,
  .info-grid {
    grid-template-columns: 1fr;
  }
}
</style>
