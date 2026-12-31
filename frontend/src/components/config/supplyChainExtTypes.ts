export interface DealerChannelRow {
  id: number;
  dealer_code: string;
  dealer_name: string;
  region: string;
  channel: string;
  sku_id: string;
  sku_name: string;
  channel_on_hand_qty: number;
  sell_in_30d_qty: number;
  sell_out_30d_qty: number;
  sell_in_out_ratio: number;
  channel_dos_days: number;
  stuffing_alert_level: string;
  suggested_replenish_factor: number;
  updated_at: string;
}

export interface PromoCampaignRow {
  campaign_id: string;
  campaign_name: string;
  channel: string;
  sku_id: string;
  sku_name: string;
  start_date: string;
  end_date: string;
  discount_pct: number;
  price_elasticity: number;
  baseline_qty: number;
  incremental_uplift_qty: number;
  total_promo_qty: number;
  prebuild_weeks: number;
  post_promo_dip_pct: number;
  post_promo_dip_qty: number;
  net_lifecycle_gain_qty: number;
  gift_sku_id: string;
  gift_sku_name: string;
  gift_ratio: number;
  gift_planned_qty: number;
  status: string;
  notes: string;
}

export interface ToolingMoldRow {
  mold_id: string;
  mold_name: string;
  line_code: string;
  compatible_family_id: string;
  current_shots: number;
  max_shots: number;
  used_life_pct: number;
  remaining_shots: number;
  changeover_min: number;
  maintenance_window_start: string;
  maintenance_window_end: string;
  status: string;
  notes: string;
}

export interface LaborSkillRow {
  id: number;
  line_code: string;
  line_name: string;
  factory_code: string;
  skill_code: string;
  skill_name: string;
  required_per_shift: number;
  certified_headcount: number;
  headcount_gap: number;
  shift_pattern: string;
  shift_constraint_status: string;
  notes: string;
}

export interface UtilityConstraintRow {
  utility_id: string;
  factory_code: string;
  utility_type: string;
  utility_name: string;
  max_concurrent_capacity: number;
  unit: string;
  peak_tariff_yuan: number;
  flat_tariff_yuan: number;
  valley_tariff_yuan: number;
  peak_hours_desc: string;
  valley_hours_desc: string;
  current_peak_load: number;
  load_pct: number;
  is_over_threshold: boolean;
  valley_shift_saving_pct: number;
  bound_lines: string;
  notes: string;
}

export interface SupplierTierRow {
  id: number;
  material_id: string;
  material_name: string;
  supplier_code: string;
  supplier_name: string;
  tier_role: string;
  quota_split_pct: number;
  moq_qty: number;
  unit: string;
  tier1_max_qty: number;
  tier1_price: number;
  tier2_max_qty: number;
  tier2_price: number;
  tier3_price: number;
  avg_lead_days: number;
  lead_time_std_days: number;
  recommended_safety_lead_days: number;
  effective_lead_days_p95: number;
  on_time_rate_pct: number;
  notes: string;
}

export interface SupplierQuoteResponse {
  material_id: string;
  requested_qty: number;
  total_spend_yuan: number;
  quotes: Array<{
    supplier_code: string;
    supplier_name: string;
    tier_role: string;
    quota_split_pct: number;
    allocated_qty: number;
    effective_qty_after_moq: number;
    moq_triggered: boolean;
    tier_label: string;
    unit_price: number;
    total_cost_yuan: number;
    effective_lead_days_p95: number;
  }>;
}

export interface CoproductReworkRow {
  rule_id: string;
  main_sku_id: string;
  main_sku_name: string;
  coproduct_code: string;
  coproduct_name: string;
  rule_type: string;
  output_ratio_pct: number;
  rework_recovery_pct: number;
  effective_recovery_pct: number;
  scrap_loss_pct: number;
  unit: string;
  unit_value_yuan: number;
  notes: string;
}

export interface InterPlantTransferRow {
  transfer_id: string;
  from_factory: string;
  to_factory: string;
  sku_id: string;
  sku_name: string;
  transfer_qty: number;
  in_transit_qty: number;
  lead_time_days: number;
  freight_per_unit_yuan: number;
  total_freight_yuan: number;
  min_shipment_qty: number;
  eta_date: string;
  status: string;
  notes: string;
}

export interface SubcontractOrderRow {
  sub_order_id: string;
  vendor_code: string;
  vendor_name: string;
  sku_id: string;
  sku_name: string;
  supply_mode: string;
  plan_qty: number;
  completed_qty: number;
  progress_pct: number;
  unit_process_fee_yuan: number;
  total_fee_yuan: number;
  monthly_cap_qty: number;
  cap_util_pct: number;
  due_date: string;
  status: string;
  notes: string;
}
