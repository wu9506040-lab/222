export interface QualityMrbRow {
  mrb_id: string;
  inspect_stage: string;
  batch_no: string;
  sku_id: string;
  sku_name: string;
  defect_code: string;
  defect_desc: string;
  hold_qty: number;
  mrb_disposition: string;
  complaint_ref: string;
  root_cause_8d: string;
  status: string;
  actor: string;
  updated_at: string;
}

export interface CostVarianceRow {
  sku_id: string;
  sku_name: string;
  factory_code: string;
  std_material_cost: number;
  std_pack_cost: number;
  std_labor_overhead: number;
  std_changeover_energy: number;
  std_total_cost: number;
  actual_unit_cost: number;
  selling_price_yuan: number;
  monthly_sales_qty: number;
  unit_variance_yuan: number;
  monthly_variance_yuan: number;
  gross_margin_pct: number;
  monthly_contribution_yuan: number;
  margin_alert: boolean;
  notes: string;
  updated_at: string;
}

export interface NpiEolRow {
  lifecycle_id: string;
  lifecycle_type: string;
  sku_id: string;
  sku_name: string;
  replacement_sku_id: string;
  milestone_date: string;
  ramp_up_pct_w1: number;
  ramp_up_pct_w4: number;
  trial_yield_pct: number;
  initial_launch_qty: number;
  eol_remaining_mat_yuan: number;
  status: string;
  notes: string;
  updated_at: string;
}

export interface LogisticsLoadRow {
  load_id: string;
  route_desc: string;
  carrier_name: string;
  dispatch_date: string;
  temp_zone: string;
  truck_capacity_cbm: number;
  loaded_cbm: number;
  truck_capacity_tons: number;
  loaded_tons: number;
  sla_hours: number;
  status: string;
  notes: string;
  cbm_fill_pct: number;
  ton_fill_pct: number;
  effective_fill_pct: number;
  needs_consolidation: boolean;
  updated_at: string;
}

export interface EquipmentPmRow {
  equip_id: string;
  equip_name: string;
  line_code: string;
  factory_code: string;
  pm_cycle_days: number;
  next_pm_date: string;
  pm_downtime_hours: number;
  mtbf_hours: number;
  mttr_hours: number;
  inherent_availability_pct: number;
  critical_spare_name: string;
  spare_on_hand: number;
  spare_safety_min: number;
  spare_gap_qty: number;
  status: string;
  updated_at: string;
}

export interface EsgCarbonRow {
  record_id: string;
  factory_code: string;
  period_month: string;
  scope1_gas_tco2e: number;
  scope2_elec_tco2e: number;
  total_tco2e: number;
  output_k_cases: number;
  carbon_intensity_kg: number;
  target_intensity_kg: number;
  is_over_target: boolean;
  green_power_pct: number;
  compliance_cert_status: string;
  cert_expiry_date: string;
  notes: string;
  updated_at: string;
}
