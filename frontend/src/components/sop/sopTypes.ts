export interface WarehouseTopSku {
  sku_id: string;
  sku_name: string;
  on_hand: number;
  share_pct: number;
}

export interface WarehouseInfo {
  warehouse_code: string;
  warehouse_name: string;
  role: string;
  region: string;
  capacity_cases: number;
  used_cases: number;
  free_cases?: number;
  saturation_pct: number;
  status: string;
  freight_per_truck: number;
  cases_per_truck: number;
  top_skus?: WarehouseTopSku[];
}

export interface HealthBucket {
  key: string;
  label: string;
  color: string;
  count: number;
  pct: number;
  hint: string;
}

export interface AgingBucket {
  key: string;
  label: string;
  color: string;
  pct: number;
}

export interface WarehouseLevel {
  warehouse_code: string;
  warehouse_name: string;
  role: string;
  on_hand: number;
  in_transit: number;
  safety_stock: number;
  avg_wk_demand: number;
  daily_demand: number;
  dos_days: number;
  min_shelf_life_days: number;
  total_shelf_life_days: number;
  shelf_life_ratio: number;
  max_transferable: number;
  base_safety_stock?: number;
  ss_source?: 'model' | 'manual' | 'default';
  ss_expires_at?: string;
  ss_model_ready?: boolean;
  safety_schedule?: { effective_from: string; effective_to: string; safety_stock_qty: number; reason: string } | null;
}

export interface TransferPlan {
  from_warehouse_code: string;
  from_warehouse_name: string;
  from_on_hand: number;
  from_safety_stock: number;
  from_daily_demand: number;
  max_transfer_qty: number;
  recommended_transfer_qty: number;
  recommended_produce_qty: number;
  cases_per_truck: number;
  freight_per_truck_yuan: number;
  transfer_floor_days?: number;
  transfer_skip_reason?: string;
}

export interface ProjectionPoint {
  week: string;
  week_start?: string;
  beg_no?: number;
  inflow_no?: number;
  demand?: number;
  no_action: number;
  shortage_depth?: number;
  beg_yes?: number;
  inflow_yes?: number;
  with_plan: number;
  safety_line: number;
  replenish_order_qty?: number;
  transfer_inflow?: number;
}

export interface RecommendedOption {
  option_id: string;
  title: string;
  subtitle: string;
  transfer_qty: number;
  produce_qty: number;
  promo_discount_pct?: number;
  tag: string;
  recommended?: boolean;
}

export interface InventoryAlert {
  alert_id: string;
  sku_id: string;
  sku_name: string;
  category: string;
  demand_class: string;
  unit: string;
  main_line?: string;
  severity: 'shortage' | 'expiry' | 'overstock';
  warehouse_code: string;
  warehouse_name: string;
  title: string;
  subtitle: string;
  gap_qty: number;
  days_to_out?: number | null;
  crossing_label?: string;
  pallet_moq?: { pallet_qty: number; moq_qty: number; transfer_pallets: number; produce_batches: number };
  economics?: { gross_margin_yuan: number; freight_yuan: number; produce_extra_yuan: number; net_benefit_yuan: number; trucks: number; formula: string };
  impact_revenue_wan: number;
  impact_margin_wan: number;
  unit_price: number;
  unit_cost: number;
  unit_margin: number;
  min_shelf_life_days: number;
  total_shelf_life_days: number;
  warehouse_levels: WarehouseLevel[];
  transfer_plan: TransferPlan;
  projection_8w: ProjectionPoint[];
  recommended_options?: RecommendedOption[];
}

export interface ProductSummary {
  sku_id: string;
  sku_name: string;
  category: string;
  demand_class: string;
  unit: string;
  on_hand: number;
  in_transit: number;
  safety_stock: number;
  avg_wk_demand: number;
  dos_days: number;
  min_shelf_life_days: number;
  total_shelf_life_days: number;
  near_expiry: boolean;
  stock_value_wan: number;
  status: string;
  shortage_wh_hint?: string;
  warehouse_levels: WarehouseLevel[];
}

export interface ChannelShelfLifeAlert {
  sku_id: string;
  sku_name: string;
  warehouse_name: string;
  on_hand: number;
  remain_days: number;
  total_days: number;
  ratio_pct: number;
  tier_label: string;
  recommended_action: string;
  tone: 'risk' | 'warn' | 'info';
}

export interface SopPolicyUi {
  enable_shelf_life_control: boolean;
  channel_shelf_life_ka_pct: number;
  channel_shelf_life_ecom_pct: number;
  channel_shelf_life_clearance_pct: number;
  warehouse_mode: string;
  primary_unit: string;
  template_name: string;
}

export interface InventoryHealthResponse {
  date_range?: {
    start_date: string;
    end_date: string;
    horizon_weeks: number;
    days: number;
  };
  warehouses: WarehouseInfo[];
  categories: string[];
  policy_ui?: SopPolicyUi;
  channel_shelf_life_alerts?: ChannelShelfLifeAlert[];
  kpis: {
    total_stock_qty: number;
    on_hand_qty: number;
    in_transit_qty: number;
    total_stock_value_wan: number;
    on_hand_value_wan: number;
    in_transit_value_wan: number;
    dos_days: number;
    dos_target_days: number;
    health_total_slots?: number;
    health_buckets: HealthBucket[];
    expiry_risk: {
      near_expiry_count: number;
      near_expiry_qty: number;
      near_expiry_value_wan: number;
      shelf_life_rule: string;
      aging_buckets: AgingBucket[];
    };
    capacity_summary: {
      avg_saturation_pct: number;
      congested_count: number;
      material_kitting_rate_pct: number;
      blocked_wo_count: number;
    };
  };
  alerts: InventoryAlert[];
  products: ProductSummary[];
  updated_at: string;
}

export interface MaterialAlternate {
  alt_material_id: string;
  alt_material_name: string;
  supplier: string;
  available_qty: number;
  unit: string;
  cost_delta_pct: number;
  is_enabled: boolean;
  approved_by: string;
  can_release_count: number;
}

export interface MaterialItemV3 {
  material_id: string;
  material_name: string;
  material_type: string;
  unit: string;
  supplier: string;
  lead_time_days: number;
  on_hand: number;
  usable_onhand?: number;
  qms_quarantined_qty?: number;
  safety_stock: number;
  in_transit: number;
  in_transit_covered?: boolean;
  eta_date: string;
  plan_week_demand: number;
  raw_gap: number;
  effective_gap: number;
  true_effective_gap?: number;
  kitting_pct: number;
  status: string;
  truth_status?: string;
  affected_mo: string[];
  qms_blocked_mos?: string[];
  alternate: MaterialAlternate | null;
}

export interface MaterialTruthSummary {
  true_shortage_count: number;
  in_transit_covered_count: number;
  qms_blocked_mo_count: number;
  qms_blocked_mos: string[];
  fefo_enabled: boolean;
}

export interface MaterialsV3Response {
  kpis: {
    kitting_rate_pct: number;
    base_kitting_rate_pct: number;
    kitting_delta_pct: number;
    shortage_material_count: number;
    blocked_wo_count: number;
    released_wo_count: number;
    active_alternate_count: number;
    total_alt_available_qty: number;
    total_work_orders: number;
    kitting_reconciliation?: {
      gross_shortage_materials: number;
      in_transit_covered_materials: number;
      net_true_shortage_materials: number;
      qms_hold_blocked_mos: number;
      bom_blocked_mos: number;
      one_line_summary: string;
    };
    truth_summary?: MaterialTruthSummary;
  };
  materials: MaterialItemV3[];
  updated_at: string;
}

export interface ExpiryBoardData {
  summary?: {
    total_on_hand_qty?: number;
    effective_available_qty?: number;
    at_risk_expiry_qty?: number;
    effective_ratio_pct?: number;
    blocked_sku_count?: number;
    potential_scrap_loss_wan?: number;
    clearance_recovery_wan?: number;
  };
  items?: Array<{
    sku_id: string;
    sku_name: string;
    category: string;
    main_channel: string;
    total_shelf_life_days: number;
    remaining_days: number;
    remaining_ratio_pct: number;
    channel_min_ratio_pct: number;
    gate_desc: string;
    on_hand_qty: number;
    effective_available_qty: number;
    at_risk_expiry_qty: number;
    status: string;
    clearance_channel: string;
    clearance_recovery_yuan: number;
    scrap_loss_yuan: number;
    net_saved_yuan: number;
  }>;
}

export type ViewTab = 'balance' | 'product' | 'material';

export interface SopBalancePoint {
  week: string;
  label: string;
  phase: 'history' | 'forecast';
  forecast_need: number;
  effective_capacity: number;
  planned_output: number;
  planned_output_with_prebuild?: number;
  prebuild_in_qty?: number;
  prebuild_use_qty?: number;
  gap: number;
  net_gap_after_prebuild?: number;
  bottleneck_line?: string;
}

export interface SopInvTrendPoint {
  week: string;
  inventory: number;
  network_dos_days?: number;
}

export interface SopBalanceOverview {
  balance_trend: SopBalancePoint[];
  inventory_trend?: SopInvTrendPoint[];
}
export type MetricUnit = 'qty' | 'amount';
export type SeverityFilter = 'all' | 'shortage' | 'expiry' | 'overstock';
