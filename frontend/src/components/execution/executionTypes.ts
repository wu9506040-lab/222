export interface CustomerRow {
  customer_code: string;
  customer_name: string;
  channel: string;
  tier: string;
  credit_limit_yuan: number;
  payment_terms_days: number;
}

export interface SalesOrderRow {
  order_id: string;
  header_id: string;
  customer: string;
  channel: string;
  sku_id: string;
  sku_name: string;
  qty: number;
  unit: string;
  order_date: string;
  due_date: string;
  priority: string;
  status: string;
  linked_mo: string;
  shipped_qty: number;
  shipped_at: string;
  notes: string;
}

export interface SalesDeclarationRow {
  decl_id: string;
  sku_id: string;
  week_start: string;
  channel: string;
  declared_qty: number;
  actor: string;
  notes: string;
  created_at: string;
}

export interface SupplierRow {
  supplier_code: string;
  supplier_name: string;
  material_id: string;
  lead_time_days: number;
  moq: number;
  unit_price: number;
  weekly_capacity: number;
  contact: string;
}

export interface PurchaseOrderRow {
  po_id: string;
  supplier_code: string;
  supplier_name: string;
  material_id: string;
  material_name: string;
  ordered_qty: number;
  received_qty: number;
  qc_passed_qty: number;
  unit_cost: number;
  unit: string;
  eta_date: string;
  status: string;
  created_at: string;
}

export interface WorkOrderExecRow {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  plan_qty: number;
  completed_qty: number;
  received_qty: number;
  exec_status: string;
  due_date: string;
}

export interface OutboxRow {
  outbox_id: string;
  connector_id: string;
  status: string;
  retry_count: number;
  last_http_code: number;
  last_error: string;
  created_at: string;
  delivered_at: string;
}

export interface AndonRow {
  andon_id: string;
  line_code: string;
  mo_id: string;
  incident_type: string;
  severity: string;
  description: string;
  status: string;
  reporter: string;
  created_at: string;
}

export interface ExecutionLoopOverview {
  real_otd: {
    shipped_count: number;
    on_time_count: number;
    real_shipment_otd_pct: number | null;
    notice: string;
  };
  sales_orders: SalesOrderRow[];
  customers: CustomerRow[];
  sales_declarations: SalesDeclarationRow[];
  suppliers: SupplierRow[];
  purchase_orders: PurchaseOrderRow[];
  work_orders: WorkOrderExecRow[];
  outbox: OutboxRow[];
  andon_reports: AndonRow[];
  skus: Array<{ sku_id: string; sku_name: string; unit: string }>;
  materials: Array<{ material_id: string; material_name: string; unit: string; on_hand: number; in_transit: number; supplier: string; lead_time_days: number }>;
  kpis: {
    open_so_count: number;
    open_po_count: number;
    active_wo_count: number;
    dead_outbox_count: number;
    open_andon_count: number;
    real_shipment_otd_pct: number | null;
    shipped_count: number;
  };
}

export interface InventoryBookItem {
  sku_id: string;
  sku_name: string;
  unit: string;
  warehouse_total: number;
  fg_master: number;
  released_batches: number;
  max_diff: number;
  in_sync: boolean;
}

export interface StockLedgerRow {
  ledger_id: string;
  move_type: string;
  ref_id: string;
  sku_id: string;
  material_id: string;
  batch_no: string;
  warehouse_code: string;
  qty: number;
  occurred_at: string;
  notes: string;
}

export interface InventoryBookResponse {
  items: InventoryBookItem[];
  ledgers: StockLedgerRow[];
  synced_count: number;
  total_count: number;
}
