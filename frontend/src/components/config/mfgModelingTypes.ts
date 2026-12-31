export interface FamilyVariantItem {
  sku_id: string;
  sku_name: string;
  flavor_attr: string;
  pack_spec: string;
  allergen_tag: string;
  main_line: string;
  on_hand_qty: number;
  moq_qty: number;
  order_multiple_qty: number;
}

export interface ProductFamilyGroup {
  family_id: string;
  family_name: string;
  category: string;
  parent_recipe_id: string;
  family_color: string;
  variant_count: number;
  total_on_hand_qty: number;
  allergens: string[];
  variants: FamilyVariantItem[];
}

export interface RepackTransferRecord {
  transfer_id: string;
  family_id: string;
  from_sku_id: string;
  to_sku_id: string;
  qty: number;
  repack_loss_pct: number;
  received_qty: number;
  reason: string;
  actor: string;
  created_at: string;
}

export interface FamilyImpactResponse {
  family_id: string;
  parent_recipe_id: string;
  impacted_sku_count: number;
  impacted_mo_count: number;
  impacted_skus: Array<{
    sku_id: string;
    sku_name: string;
    flavor_attr: string;
    pack_spec: string;
    allergen_tag: string;
    main_line: string;
  }>;
  impacted_mos: Array<{
    mo_id: string;
    sku_id: string;
    sku_name: string;
    line_code: string;
    plan_qty: number;
    due_date: string;
    is_frozen: number;
    bom_version_locked: string;
  }>;
}

export interface FamilySplitResponse {
  family_id: string;
  total_family_qty: number;
  reconciled_sum: number;
  splits: Array<{
    sku_id: string;
    sku_name: string;
    flavor_attr: string;
    pack_spec: string;
    share_pct: number;
    allocated_qty: number;
  }>;
}

export interface SfgInventoryRow {
  semi_sku_id: string;
  semi_sku_name: string;
  upstream_line_code: string;
  factory_code: string;
  on_hand_qty: number;
  reserved_qty: number;
  available_qty: number;
  safety_stock_qty: number;
  unit: string;
  updated_at: string;
}

export interface SfgWorkOrderRow {
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  line_name: string;
  factory_code: string;
  plan_qty: number;
  plan_hours: number;
  due_date: string;
  priority: string;
  stage_label: string;
  kitting_status: string;
}

export interface ValidVGroupRow {
  semi_sku_id: string;
  semi_sku_name: string;
  upstream_line_code: string;
  on_hand_qty: number;
  available_qty: number;
  downstream_fg_count: number;
  downstream_fgs: string[];
}

export interface ChangeoverCipRule {
  id: number;
  line_code: string;
  from_tag: string;
  to_tag: string;
  duration_min: number;
  needs_cip: number;
  changeover_type: string;
  allergen_from_rank: number;
  allergen_to_rank: number;
  cip_station_id: string;
  notes: string;
}

export interface LineOeeItem {
  line_code: string;
  line_name: string;
  factory_code: string;
  category: string;
  nominal_weekly_hours: number;
  oee_availability: number;
  oee_performance: number;
  oee_quality: number;
  oee_pct: number;
  effective_weekly_hours: number;
  std_rate: number;
  effective_net_rate: number;
  denominator_label: string;
}

export interface NearExpiryBatchRow {
  batch_no: string;
  sku_id: string;
  sku_name: string;
  warehouse_code: string;
  expiry_date: string;
  remaining_days: number;
  remaining_ratio_pct: number;
  remaining_qty: number;
  fefo_blocked_for_ka: boolean;
  recommended_pool: string;
}

export interface DisposalOrderRow {
  disposal_id: string;
  batch_no: string;
  sku_id: string;
  sku_name: string;
  qty: number;
  remaining_days: number;
  remaining_ratio_pct: number;
  pool_type: string;
  discount_pct: number;
  recovered_yuan: number;
  status: string;
  notes: string;
  created_by: string;
  created_at: string;
}

export interface CustomerRow {
  customer_code: string;
  customer_name: string;
  channel: string;
  tier: string;
  credit_limit_yuan: number;
  payment_terms_days: number;
  is_active: number;
}

export interface PoDeliveryRow {
  delivery_id: string;
  order_id: string;
  batch_seq: number;
  planned_date: string;
  planned_qty: number;
  shipped_qty: number;
  status: string;
  notes: string;
}

export interface PoLineRow {
  order_id: string;
  header_id: string;
  sku_id: string;
  sku_name: string;
  qty: number;
  unit: string;
  due_date: string;
  status: string;
  shipped_qty: number;
  remaining_qty: number;
  moq_qty: number;
  order_multiple_qty: number;
  deliveries: PoDeliveryRow[];
}

export interface PoHeaderRow {
  header_id: string;
  customer_code: string;
  customer_name: string;
  channel: string;
  order_date: string;
  due_date: string;
  priority: string;
  status: string;
  notes: string;
  line_count: number;
  total_qty: number;
  total_shipped_qty: number;
  lines: PoLineRow[];
}

export interface BomVersionGroup {
  bom_version: string;
  sku_id: string;
  sku_name: string;
  effective_from: string;
  effective_to: string;
  notes: string;
  items: Array<{
    material_id: string;
    material_name: string;
    usage_per_unit: number;
    unit: string;
    scrap_rate: number;
  }>;
}

export interface BatchGenealogyRow {
  id: number;
  fg_batch_no: string;
  fg_sku_id: string;
  mo_id: string;
  material_id: string;
  material_name: string;
  material_lot_no: string;
  consumed_qty: number;
  unit: string;
  recorded_at: string;
}

export interface CustomerBatchLockRow {
  lock_id: string;
  customer_code: string;
  customer_name: string;
  order_id: string;
  sku_id: string;
  batch_no: string;
  locked_qty: number;
  reason: string;
  status: string;
  created_by: string;
  created_at: string;
}
