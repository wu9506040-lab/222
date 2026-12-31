/** 统一后端 API 客户端（全链路 /api/v1/*，自动解包 {code, data, message}，支持超时、取消与幂等 GET 重试）。 */

export interface ApiEnvelope<T> {
  code: string;
  data: T;
  message: string;
}

export interface ApiRequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
  retries?: number;
  noCache?: boolean;
  silent?: boolean;
}

const BASE = '/api/v1';
const DEFAULT_GET_TIMEOUT_MS = 30_000;
const DEFAULT_MUTATION_TIMEOUT_MS = 60_000;

interface GetCacheEntry {
  expiresAt: number;
  data: unknown;
}
const _GET_CACHE = new Map<string, GetCacheEntry>();
const _GET_INFLIGHT = new Map<string, Promise<unknown>>();
const _GET_CACHE_TTL_MS = 120_000;
const _GET_CACHE_MAX = 120;
let _cacheEpoch = 0;
const _STATIC_CACHE_PATHS = ['/api/v1/meta', '/api/v1/platform/capabilities'];
let _activeRequests = 0;
const _netListeners = new Set<(activeCount: number) => void>();

function _emitNet(delta: number): void {
  _activeRequests = Math.max(0, _activeRequests + delta);
  _netListeners.forEach((fn) => fn(_activeRequests));
}

export function subscribeNetActivity(fn: (activeCount: number) => void): () => void {
  _netListeners.add(fn);
  fn(_activeRequests);
  return () => { _netListeners.delete(fn); };
}

export function clearGetCache(prefix?: string): void {
  _cacheEpoch += 1;
  if (!prefix) {
    _GET_CACHE.clear();
    return;
  }
  for (const k of Array.from(_GET_CACHE.keys())) {
    if (k.includes(prefix)) _GET_CACHE.delete(k);
  }
}

/** 写操作后定向失效缓存（#152）：保留低频静态接口 /meta、/platform/capabilities（除非写操作本身修改了系统能力/行业包/配置）。 */
function invalidateMutatedCache(mutationPath: string): void {
  _cacheEpoch += 1;
  const mutatesStatic =
    mutationPath.includes('/platform/capabilities') ||
    mutationPath.includes('/industry-pack') ||
    mutationPath.includes('/onboarding') ||
    mutationPath.includes('/auth');
  if (mutatesStatic) {
    _GET_CACHE.clear();
    return;
  }
  for (const k of Array.from(_GET_CACHE.keys())) {
    if (!_STATIC_CACHE_PATHS.some((sp) => k.includes(sp))) {
      _GET_CACHE.delete(k);
    }
  }
}


export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const name = (err as { name?: string }).name;
  if (name === 'AbortError') return true;
  const msg = (err as { message?: string }).message;
  return typeof msg === 'string' && /(?:operation was aborted|signal is aborted|\baborted\b)/i.test(msg);
}

export function getActiveTenant(): string {
  if (typeof window === 'undefined') return 'default';
  return (window.localStorage.getItem('platform_active_tenant') || 'default').trim() || 'default';
}

export function setActiveTenant(slug: string, newToken?: string): void {
  if (typeof window === 'undefined') return;
  const clean = (slug || 'default').trim().toLowerCase() || 'default';
  window.localStorage.setItem('platform_active_tenant', clean);
  if (newToken) {
    window.localStorage.setItem('platform_auth_token', newToken);
  }
  clearGetCache();
}

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = typeof window !== 'undefined' ? window.localStorage.getItem('platform_auth_token') : null;
  const tenant = getActiveTenant();
  const headers: Record<string, string> = { ...extra };
  if (token) headers['X-Platform-Token'] = token;
  if (tenant && tenant !== 'default') headers['X-Tenant-Id'] = tenant;
  return headers;
}

async function parseResponse<T>(resp: Response): Promise<T> {
  const contentType = resp.headers.get('content-type') || '';
  if (!contentType.includes('application/json')) {
    const rawText = await resp.text().catch(() => '');
    const snippet = rawText.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120);
    if (!resp.ok) {
      throw new Error(
        resp.status === 502 || resp.status === 503 || resp.status === 504
          ? `后端服务暂时不可用 (${resp.status})，请稍后重试`
          : snippet || `服务返回非 JSON 响应 (${resp.status})`,
      );
    }
    throw new Error(snippet || `服务返回了意外的数据格式 (${resp.status})`);
  }

  let payload: ApiEnvelope<T> & { detail?: string | { message?: string } };
  try {
    payload = (await resp.json()) as ApiEnvelope<T> & { detail?: string | { message?: string } };
  } catch {
    throw new Error(`响应 JSON 解析失败 (${resp.status})`);
  }

  if (!resp.ok || payload.code !== 'OK') {
    const detailMsg =
      typeof payload.detail === 'string'
        ? payload.detail
        : payload.detail && typeof payload.detail === 'object'
          ? payload.detail.message
          : '';
    throw new Error(payload.message || detailMsg || `请求失败 (${resp.status})`);
  }
  return payload.data;
}

async function fetchWithTimeout(
  input: string,
  init: RequestInit,
  timeoutMs: number,
  externalSignal?: AbortSignal,
): Promise<Response> {
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } catch (err) {
    if (timedOut) {
      throw new Error(`请求超时（超过 ${Math.round(timeoutMs / 1000)} 秒），请稍后重试`);
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
}

function isRetryableStatus(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

export async function apiGet<T>(
  path: string,
  params?: Record<string, string | number | boolean | undefined>,
  options?: ApiRequestOptions,
): Promise<T> {
  const url = new URL(`${BASE}${path}`, window.location.origin);
  if (params) {
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== '') url.searchParams.set(k, String(v));
    });
  }
  const cacheKey = url.toString();
  const useCache = !options?.noCache && !path.startsWith('/jobs') && !path.startsWith('/auth');
  if (useCache) {
    const hit = _GET_CACHE.get(cacheKey);
    if (hit && hit.expiresAt > Date.now()) {
      return hit.data as T;
    }
    const inflight = _GET_INFLIGHT.get(cacheKey);
    if (inflight && !options?.signal) {
      return inflight as Promise<T>;
    }
  }

  const timeoutMs = options?.timeoutMs ?? DEFAULT_GET_TIMEOUT_MS;
  const maxRetries = options?.retries ?? 1;
  const silent = Boolean(options?.silent);
  const reqEpoch = _cacheEpoch;
  if (!silent) _emitNet(1);

  const runFetch = async (): Promise<T> => {
    let attempt = 0;
    try {
      while (true) {
        try {
          const resp = await fetchWithTimeout(
            cacheKey,
            { headers: authHeaders() },
            timeoutMs,
            options?.signal,
          );
          if (isRetryableStatus(resp.status) && attempt < maxRetries) {
            attempt += 1;
            await new Promise((r) => window.setTimeout(r, 350 * attempt));
            continue;
          }
          const data = await parseResponse<T>(resp);
          if (useCache && reqEpoch === _cacheEpoch) {
            if (_GET_CACHE.size >= _GET_CACHE_MAX) {
              const firstKey = _GET_CACHE.keys().next().value;
              if (firstKey !== undefined) _GET_CACHE.delete(firstKey);
            }
            _GET_CACHE.set(cacheKey, { expiresAt: Date.now() + _GET_CACHE_TTL_MS, data });
          }
          return data;
        } catch (err) {
          if (isAbortError(err) || options?.signal?.aborted) throw err;
          const isNetworkErr = err instanceof TypeError;
          if (isNetworkErr && attempt < maxRetries) {
            attempt += 1;
            await new Promise((r) => window.setTimeout(r, 350 * attempt));
            continue;
          }
          throw err;
        }
      }
    } finally {
      _GET_INFLIGHT.delete(cacheKey);
      if (!silent) _emitNet(-1);
    }
  };

  const promise = runFetch();
  if (useCache && !options?.signal) {
    _GET_INFLIGHT.set(cacheKey, promise);
  }
  return promise;
}

export function prefetchGet(
  path: string,
  params?: Record<string, string | number | boolean | undefined>,
): void {
  void apiGet<unknown>(path, params, { silent: true, retries: 0 }).catch(() => {});
}

async function _runMutation<T>(
  path: string,
  init: RequestInit,
  options?: ApiRequestOptions,
): Promise<T> {
  const silent = Boolean(options?.silent);
  if (!silent) _emitNet(1);
  try {
    const resp = await fetchWithTimeout(
      `${BASE}${path}`,
      init,
      options?.timeoutMs ?? DEFAULT_MUTATION_TIMEOUT_MS,
      options?.signal,
    );
    const out = await parseResponse<T>(resp);
    invalidateMutatedCache(path);
    return out;
  } finally {
    if (!silent) _emitNet(-1);
  }
}

export async function apiPost<T>(path: string, body?: unknown, options?: ApiRequestOptions): Promise<T> {
  return _runMutation<T>(
    path,
    {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: body !== undefined ? JSON.stringify(body) : '{}',
    },
    options,
  );
}

export async function apiPut<T>(path: string, body: unknown, options?: ApiRequestOptions): Promise<T> {
  return _runMutation<T>(
    path,
    {
      method: 'PUT',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    },
    options,
  );
}

export async function apiPatch<T>(path: string, body: unknown, options?: ApiRequestOptions): Promise<T> {
  return _runMutation<T>(
    path,
    {
      method: 'PATCH',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    },
    options,
  );
}

export async function apiDelete<T>(path: string, options?: ApiRequestOptions): Promise<T> {
  return _runMutation<T>(path, { method: 'DELETE', headers: authHeaders() }, options);
}

/** 统一 SSE/流式 POST 客户端（#144）：携带 X-Platform-Token、支持 AbortSignal 与网络进度条。 */
export async function apiStream(
  path: string,
  body: unknown,
  options?: { signal?: AbortSignal; silent?: boolean },
): Promise<Response> {
  const silent = Boolean(options?.silent);
  if (!silent) _emitNet(1);
  try {
    return await fetch(`${BASE}${path}`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
      signal: options?.signal,
    });
  } finally {
    if (!silent) _emitNet(-1);
  }
}

/** 多模态提交：一句话 + 可选附件（.xlsx/.csv/.pdf/图片），走 multipart。 */
export async function apiPostForm<T>(
  path: string,
  fields: Record<string, string>,
  files?: File[],
  options?: ApiRequestOptions,
): Promise<T> {
  const form = new FormData();
  Object.entries(fields).forEach(([k, v]) => form.append(k, v));
  (files || []).forEach((f) => form.append('files', f));
  return _runMutation<T>(path, { method: 'POST', headers: authHeaders(), body: form }, options);
}

export async function apiUpload<T>(
  path: string,
  file: File,
  extraFields?: Record<string, string>,
  options?: ApiRequestOptions,
): Promise<T> {
  const form = new FormData();
  form.append('file', file);
  if (extraFields) {
    Object.entries(extraFields).forEach(([k, v]) => form.append(k, v));
  }
  return _runMutation<T>(path, { method: 'POST', headers: authHeaders(), body: form }, options);
}

export function fmtNum(val: number | null | undefined, digits = 0): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  return Number(val).toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function exportDownloadUrl(
  reportType: 'forecast' | 'sop' | 'aps' | 'execution' | 'dispatch' | 'picking' | 'procurement',
  factory = 'all',
  version?: string,
): string {
  const qs = new URLSearchParams({ factory });
  if (version) qs.set('version', version);
  return `${BASE}/ops/exports/${reportType}?${qs.toString()}`;
}

/** 鉴权安全的导出下载（#154）：通过 fetch 携带 X-Platform-Token 获取 Blob 触发本地保存。 */
export async function downloadExportFile(
  reportType: 'forecast' | 'sop' | 'aps' | 'execution' | 'dispatch' | 'picking' | 'procurement',
  factory = 'all',
  version?: string,
): Promise<void> {
  _emitNet(1);
  try {
    const url = exportDownloadUrl(reportType, factory, version);
    const resp = await fetch(url, { headers: authHeaders() });
    if (!resp.ok) {
      throw new Error(`导出失败 (${resp.status})`);
    }
    const blob = await resp.blob();
    const disp = resp.headers.get('content-disposition') || '';
    const m = disp.match(/filename\*?=(?:UTF-8'')?["']?([^"';\r\n]+)["']?/i);
    const filename = m ? decodeURIComponent(m[1]) : `${reportType}_${factory}.xlsx`;
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
  } finally {
    _emitNet(-1);
  }
}
