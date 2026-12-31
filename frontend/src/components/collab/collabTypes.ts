export interface CollabTodo {
  todo_id: string;
  title: string;
  category: string;
  target_type: string;
  target_id: string;
  target_route: string;
  assignee_username: string;
  assignee_name: string;
  assignee_role: string;
  creator: string;
  priority: string;
  due_at: string;
  status: string;
  resolution_note: string;
  created_at: string;
  completed_at: string;
  is_overdue: boolean;
  overdue_hours: number;
}

export interface CollabTodosPayload {
  items: CollabTodo[];
  summary: {
    mine_open: number;
    all_open: number;
    overdue_count: number;
    completed_count: number;
    total: number;
  };
}

export interface PlanChangeNotice {
  notice_id: string;
  event_type: string;
  target_obj: string;
  summary: string;
  detail: string;
  target_roles: string[];
  target_users: string[];
  ack_users: Array<{ username: string; display_name: string; acked_at: string }>;
  ack_count: number;
  acked_by_me: boolean;
  route: string;
  creator: string;
  created_at: string;
}

export interface CollabComment {
  comment_id: string;
  target_type: string;
  target_id: string;
  author_username: string;
  author_name: string;
  body: string;
  mentions: string[];
  attachment_name: string;
  attachment_note: string;
  is_pinned_decision: boolean;
  created_at: string;
}

export interface ManagedUser {
  user_id: string;
  username: string;
  display_name: string;
  role: string;
  factory_scope?: string;
  is_active: boolean;
  is_locked?: boolean;
  failed_attempts?: number;
  must_change_password?: boolean;
  created_at: string;
  allowed_routes: string[];
}

export interface RbacRoleRow {
  role: string;
  label: string;
  allowed_routes: string[];
  view_domains: string[];
  edit_domains: string[];
  approve_domains: string[];
  config_access: string;
}

export interface AuditLogRow {
  id: number;
  logged_at: string;
  actor: string;
  action_type: string;
  target_obj: string;
  before_val: string;
  after_val: string;
  approval_status: string;
  notes: string;
}

export interface AuditLogsPayload {
  items: AuditLogRow[];
  total: number;
  page: number;
  page_size: number;
  hide_login: boolean;
  hidden_login_count: number;
  facets: { actors: string[]; action_types: string[] };
}

export interface ChangeRequestItem {
  cr_no: string;
  created_at: string;
  scenario: string;
  scope: string;
  status: string;
  actor: string;
  note: string;
  kind: string;
  diff: Array<{ key: string; label?: string; before: unknown; after: unknown; text?: string }>;
}

export interface TenantItem {
  tenant_slug: string;
  display_name: string;
  industry_pack_id: string;
  tenant_type: string;
  status: string;
  is_default: boolean;
  storage_label: string;
  created_at: string;
}

export const ALL_ROLES = [
  '管理层',
  '需求计划员',
  '排程主管',
  '数据管理员',
  '销售专员',
  '采购专员',
  '仓库管理员',
  '车间班长',
  '高管只读',
] as const;
