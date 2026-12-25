import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { apiGet, apiPost, fmtNum } from '../api/client';
import { useAppContext } from '../store/AppContext';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from './PlanBranchDiffModal';
import { SlideDrawer } from './SlideDrawer';

interface WeatherLocation {
  name?: string;
  display_name?: string;
  latitude?: number | null;
  longitude?: number | null;
  timezone?: string;
}

interface WeatherSource {
  name?: string;
  status?: string;
  message?: string;
  fetched_at?: string;
  observed_at?: string;
  segments?: { kind?: string; status?: string; source?: string; message?: string }[];
}

interface WeatherCurrent {
  date: string;
  temperature: number;
  feels_like?: number;
  humidity?: number;
  precip?: number;
  wind_speed?: number;
  weather_code?: number;
  weather_label?: string;
  tmax?: number;
  tmin?: number;
}

interface CurrentWeatherResponse {
  location: WeatherLocation;
  current: WeatherCurrent | null;
  source: WeatherSource;
  error?: string;
}

interface WeatherDay {
  date: string;
  tmax: number;
  tmin: number;
  tmean: number;
  precip: number;
  wind_max: number;
  weather_code: number;
  weather_label: string;
  data_kind: string;
}

interface WeatherQueryResponse {
  location: WeatherLocation;
  start_date: string;
  end_date: string;
  days: WeatherDay[];
  summary: {
    days: number;
    avg_temp: number;
    avg_max: number;
    avg_min: number;
    total_precip: number;
    rain_days: number;
    max_wind: number;
    dominant_label: string;
  };
  data_kind: string;
  data_kind_label: string;
  is_forecast: boolean;
  source: WeatherSource;
  error?: string;
}

interface CategoryImpact {
  category: string;
  delta_qty: number;
  avg_uplift_pct: number;
  weeks?: number;
}

interface SkuImpact {
  sku_id: string;
  sku_name: string;
  category: string;
  factory_code?: string;
  week_start?: string;
  location?: string;
  uplift_pct: number;
  delta_qty: number;
  avg_temp?: number;
  max_temp?: number;
  min_temp?: number;
  precip_mm?: number;
  data_kind?: string;
  source_status?: string;
  rule_note?: string;
}

interface FactoryWeatherCtx {
  factory_code: string;
  factory_name: string;
  location: string;
  source_status: string;
  source_message?: string;
  data_kind?: string;
  data_kind_label?: string;
  weekly: {
    week_start: string;
    week_end: string;
    avg_temp: number;
    max_temp: number;
    min_temp: number;
    precip_mm: number;
    rain_days: number;
    data_kind?: string;
    source_status?: string;
    delta_qty: number;
    category_impacts?: CategoryImpact[];
  }[];
}

interface BusinessContextResponse {
  version?: string;
  as_of_date?: string;
  factory_scope?: string;
  factor_name?: string;
  factor_whitelisted?: boolean;
  source?: { name?: string; status?: string; message?: string; updated_at?: string };
  factories?: FactoryWeatherCtx[];
  weeks?: string[];
  category_impacts?: CategoryImpact[];
  top_sku_impacts?: SkuImpact[];
  totals?: {
    total_delta_qty?: number;
    pos_delta_qty?: number;
    neg_delta_qty?: number;
    net_pct?: number;
    affected_sku_count?: number;
  };
  aps_analysis?: { notes?: string[] };
  computed_at?: string;
  cached?: boolean;
}

const STATUS_LABEL: Record<string, string> = {
  live: '实时在线',
  cached: '本地缓存',
  degraded: '降级运行',
  offline: '离线估算',
};

const STATUS_TONE: Record<string, string> = {
  live: 'ok',
  cached: 'info',
  degraded: 'warn',
  offline: 'warn',
};

function localYmd(offsetDays = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

const QUICK_LOCATIONS = ['东莞', '佛山', '广州', '深圳', '上海', '北京', '香港'];

const FACTORY_DEFAULT_CITY: Record<string, string> = {
  DG: '东莞',
  FS: '佛山',
  SZ: '苏州',
};

function resolveFactoryCity(factory: string): string {
  return FACTORY_DEFAULT_CITY[String(factory || '').trim().toUpperCase()] || '东莞';
}

export default function WeatherCenterDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { factory, meta, importBasketItems, pushToast } = useAppContext();
  const factoryCity = resolveFactoryCity(factory);
  const [locationInput, setLocationInput] = useState(factoryCity);
  const [queryLocation, setQueryLocation] = useState(factoryCity);
  const [startDate, setStartDate] = useState(() => localYmd(0));
  const [endDate, setEndDate] = useState(() => localYmd(6));

  const [current, setCurrent] = useState<CurrentWeatherResponse | null>(null);
  const [currentLoading, setCurrentLoading] = useState(false);
  const [currentError, setCurrentError] = useState('');

  const [queryResult, setQueryResult] = useState<WeatherQueryResponse | null>(null);
  const [queryLoading, setQueryLoading] = useState(false);
  const [queryError, setQueryError] = useState('');

  const [ctx, setCtx] = useState<BusinessContextResponse | null>(null);
  const [ctxLoading, setCtxLoading] = useState(false);
  const [ctxError, setCtxError] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [weatherBranch, setWeatherBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [importing, setImporting] = useState(false);

  const loadCurrent = useCallback(
    async (loc: string, force = false) => {
      setCurrentLoading(true);
      setCurrentError('');
      try {
        const res = await apiGet<CurrentWeatherResponse>('/weather/current', {
          location: loc,
          factory,
          force: force ? true : undefined,
        });
        setCurrent(res);
        if (res.error && !res.current) setCurrentError(res.error);
      } catch (err) {
        setCurrentError(err instanceof Error ? err.message : '实时天气获取失败');
      } finally {
        setCurrentLoading(false);
      }
    },
    [factory],
  );

  const loadContext = useCallback(
    async (force = false) => {
      setCtxLoading(true);
      setCtxError('');
      try {
        const res = await apiGet<BusinessContextResponse>('/weather/business-context', {
          factory,
          force: force ? true : undefined,
        });
        setCtx(res);
      } catch (err) {
        setCtxError(err instanceof Error ? err.message : '业务天气联动获取失败');
      } finally {
        setCtxLoading(false);
      }
    },
    [factory],
  );

  const runQuery = useCallback(
    async (loc: string, start: string, end: string, force = false) => {
      const qLoc = (loc || '').trim();
      if (!qLoc) {
        pushToast('warn', '请先填写要查询的地点，例如：东莞、哈尔滨、三亚');
        return;
      }
      if (!start || !end) {
        pushToast('warn', '请选择起始日期与结束日期');
        return;
      }
      if (start > end) {
        pushToast('warn', '起始日期不能晚于结束日期');
        return;
      }
      setQueryLoading(true);
      setQueryError('');
      try {
        const res = await apiGet<WeatherQueryResponse>('/weather/query', {
          location: qLoc,
          start_date: start,
          end_date: end,
          factory,
          force: force ? true : undefined,
        });
        setQueryLocation(qLoc);
        setQueryResult(res);
      } catch (err) {
        const msg = err instanceof Error ? err.message : '天气查询失败';
        setQueryError(msg);
        setQueryResult(null);
      } finally {
        setQueryLoading(false);
      }
    },
    [factory, pushToast],
  );

  useEffect(() => {
    setLocationInput(factoryCity);
    setQueryLocation(factoryCity);
  }, [factoryCity]);

  useEffect(() => {
    if (!open) return;
    void loadCurrent(factoryCity);
    void loadContext();
    void runQuery(factoryCity, startDate, endDate);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, factory, factoryCity]);

  const handleRefreshWeather = async () => {
    setRefreshing(true);
    try {
      const res = await apiPost<{ via_branch?: boolean; branch?: PlanBranchDiffRecord }>('/weather/refresh', {
        factory,
        via_branch: true,
      });
      if (res.branch) {
        setWeatherBranch(res.branch);
        pushToast('ok', `已生成天气刷新预览分支 ${res.branch.branch_id}（主分支未改动，请查看对比后确认合并）`);
      } else {
        pushToast('ok', '已刷新天气数据并重新核验预测/排产天气修正');
        await Promise.all([
          loadCurrent(locationInput || factoryCity, true),
          loadContext(true),
          runQuery(queryLocation || locationInput || factoryCity, startDate, endDate, true),
        ]);
      }
    } catch (err) {
      pushToast('warn', `实时刷新未完成，已保留本地缓存并继续降级：${err instanceof Error ? err.message : '外部源暂不可用'}`);
      await loadCurrent(locationInput || factoryCity);
    } finally {
      setRefreshing(false);
    }
  };

  const setRangePreset = (preset: 'history' | 'next7' | 'far' | 'today') => {
    if (preset === 'history') {
      setStartDate(localYmd(-14));
      setEndDate(localYmd(-8));
    } else if (preset === 'next7') {
      setStartDate(localYmd(0));
      setEndDate(localYmd(6));
    } else if (preset === 'far') {
      setStartDate(localYmd(30));
      setEndDate(localYmd(36));
    } else {
      setStartDate(localYmd(0));
      setEndDate(localYmd(0));
    }
  };

  const handleImportWeather = async () => {
    const loc = queryResult?.location?.name || queryLocation || locationInput || factoryCity;
    const start = queryResult?.start_date || startDate;
    const end = queryResult?.end_date || endDate;
    setImporting(true);
    try {
      const res = await importBasketItems([
        {
          source_type: 'weather',
          location: loc,
          start_date: start,
          end_date: end,
        },
      ]);
      if (res) onClose();
    } finally {
      setImporting(false);
    }
  };

  const sourceStatus = current?.source?.status || 'offline';
  const sourceTone = STATUS_TONE[sourceStatus] || 'warn';
  const queryKind = queryResult?.data_kind || '';
  const isClimateFallback = queryKind === 'climate_reference' || queryKind === 'fallback_climate';

  const chartData = useMemo(
    () =>
      (queryResult?.days || []).map((d) => ({
        date: d.date?.slice(5) || '',
        '最高温℃': d.tmax,
        '最低温℃': d.tmin,
        '降水mm': d.precip,
      })),
    [queryResult],
  );

  const totals = ctx?.totals || {};
  const apsNotes = ctx?.aps_analysis?.notes || [];

  return (
    <SlideDrawer
      open={open}
      onClose={onClose}
      title="天气中心 · 实时与业务联动"
      subtitle="任意地点 × 任意时间点只读查询；未手动确认应用前不会自动改动全站预测数据"
      width={640}
    >
      <div className="wx-drawer" data-weather-drawer="1">
        {/* 1. 实时天气 */}
        <section className="wx-section">
          <div className="wx-sec-head">
            <div>
              <div className="wx-sec-title">当前实时天气</div>
              <div className="wx-sec-sub">可查任意城市/区县；默认关联当前工厂范围</div>
            </div>
            <span className={`pill wx-status-pill is-${sourceTone}`} data-weather-source-status={sourceStatus}>
              {STATUS_LABEL[sourceStatus] || sourceStatus}
            </span>
          </div>

          <div className="wx-current-bar">
            <input
              className="text-input wx-input"
              value={locationInput}
              onChange={(e) => setLocationInput(e.target.value)}
              placeholder="输入地点，如 东莞 / 哈尔滨 / 香港"
              onKeyDown={(e) => {
                if (e.key === 'Enter') void loadCurrent(locationInput.trim() || factoryCity);
              }}
            />
            <button
              type="button"
              className="btn"
              onClick={() => void loadCurrent(locationInput.trim() || factoryCity)}
              disabled={currentLoading}
            >
              {currentLoading ? '查询中…' : '查实时'}
            </button>
          </div>
          <div className="wx-quick-row">
            {QUICK_LOCATIONS.map((loc) => (
              <button
                key={loc}
                type="button"
                className={`wx-chip ${locationInput === loc ? 'is-on' : ''}`}
                onClick={() => {
                  setLocationInput(loc);
                  void loadCurrent(loc);
                }}
              >
                {loc}
              </button>
            ))}
          </div>

          {currentError && !current?.current && (
            <div className="wx-alert is-warn">
              外部天气源暂不可用：{currentError}。核心预测与排产仍可正常使用；系统已记录降级原因。
            </div>
          )}

          {current?.current ? (
            <div className="wx-current-card" data-weather-current="1">
              <div className="wx-current-main">
                <div>
                  <div className="wx-current-loc">
                    {current.location?.display_name || current.location?.name || locationInput}
                    {typeof current.location?.latitude === 'number' && (
                      <span className="wx-geo">
                        {current.location.latitude.toFixed(2)}°, {current.location.longitude?.toFixed(2)}°
                      </span>
                    )}
                  </div>
                  <div className="wx-current-date">观测/预报日期：{current.current.date}</div>
                </div>
                <div className="wx-temp-big">
                  {fmtNum(current.current.temperature, 1)}
                  <span>℃</span>
                </div>
              </div>
              <div className="wx-current-metrics">
                <span className="wx-weather-label">{current.current.weather_label || '—'}</span>
                <span>体感 {fmtNum(current.current.feels_like, 1)}℃</span>
                <span>最高 {fmtNum(current.current.tmax, 1)}℃ / 最低 {fmtNum(current.current.tmin, 1)}℃</span>
                <span>湿度 {fmtNum(current.current.humidity, 0)}%</span>
                <span>风速 {fmtNum(current.current.wind_speed, 1)} km/h</span>
                <span>降水 {fmtNum(current.current.precip, 1)} mm</span>
              </div>
              <div className="wx-source-line">
                数据源：{current.source?.name || 'Open-Meteo'} · {STATUS_LABEL[sourceStatus] || sourceStatus}
                {current.source?.observed_at ? ` · 观测 ${current.source.observed_at.replace('T', ' ').slice(0, 16)}` : ''}
                {current.source?.message ? ` · ${current.source.message}` : ''}
              </div>
            </div>
          ) : (
            !currentLoading && (
              <div className="wx-empty">暂无实时天气数据，可点击「查实时」重试；不影响预测与排产主流程。</div>
            )
          )}
        </section>

        {/* 2. 任意地点 × 任意时间查询 */}
        <section className="wx-section">
          <div className="wx-sec-head">
            <div>
              <div className="wx-sec-title">任意地点 × 任意时间点查询</div>
              <div className="wx-sec-sub">支持历史气象、实时/未来 16 天预报，以及更远期历史同期气候参考（单次跨度 ≤ 31 天）</div>
            </div>
          </div>

          <div className="wx-query-grid">
            <label className="wx-field">
              <span>地点</span>
              <input
                className="text-input"
                value={queryLocation}
                onChange={(e) => setQueryLocation(e.target.value)}
                placeholder="任意城市/区县，如 东莞、漠河、三亚"
              />
            </label>
            <label className="wx-field">
              <span>起始日期</span>
              <input className="text-input" type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </label>
            <label className="wx-field">
              <span>结束日期</span>
              <input className="text-input" type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
            </label>
            <button
              type="button"
              className="btn btn-primary wx-query-btn"
              data-weather-query-btn="1"
              disabled={queryLoading}
              onClick={() => void runQuery(queryLocation, startDate, endDate)}
            >
              {queryLoading ? '查询中…' : '查询天气趋势'}
            </button>
          </div>
          <div className="wx-quick-row">
            <span className="wx-quick-label">快捷时段</span>
            <button type="button" className="wx-chip" onClick={() => setRangePreset('history')}>一周前（历史）</button>
            <button type="button" className="wx-chip" onClick={() => setRangePreset('next7')}>未来 7 天</button>
            <button type="button" className="wx-chip" onClick={() => setRangePreset('far')}>30 天后（气候参考）</button>
            <button type="button" className="wx-chip" onClick={() => setRangePreset('today')}>今天</button>
          </div>

          {queryError && <div className="wx-alert is-warn">{queryError}</div>}

          {queryResult && (
            <div className="wx-query-result" data-weather-query-result="1">
              <div className="wx-result-head">
                <div>
                  <strong>{queryResult.location?.display_name || queryResult.location?.name}</strong>
                  <span className="wx-result-range">
                    {queryResult.start_date} ~ {queryResult.end_date}（{queryResult.summary?.days ?? queryResult.days?.length ?? 0} 天）
                  </span>
                </div>
                <span className={`pill ${isClimateFallback ? 'pill-warn' : 'pill-info'}`} data-weather-data-kind={queryKind}>
                  {queryResult.data_kind_label || queryKind || '天气数据'}
                </span>
              </div>

              {queryResult.days?.length > 0 ? (
                <>
                  <div className="wx-summary-strip">
                    <div><span>平均气温</span><b>{fmtNum(queryResult.summary.avg_temp, 1)}℃</b></div>
                    <div><span>最高 / 最低</span><b>{fmtNum(queryResult.summary.avg_max, 1)} / {fmtNum(queryResult.summary.avg_min, 1)}℃</b></div>
                    <div><span>累计降水</span><b>{fmtNum(queryResult.summary.total_precip, 1)} mm</b></div>
                    <div><span>降水天数</span><b>{fmtNum(queryResult.summary.rain_days, 0)} 天</b></div>
                    <div><span>主导天气</span><b>{queryResult.summary.dominant_label || '—'}</b></div>
                  </div>
                  <div className="wx-chart-box">
                    <ResponsiveContainer width="100%" height={200}>
                      <ComposedChart data={chartData} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
                        <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
                        <XAxis dataKey="date" tick={{ fontSize: 11, fill: '#64748b' }} interval="preserveStartEnd" />
                        <YAxis yAxisId="temp" tick={{ fontSize: 11, fill: '#64748b' }} unit="℃" />
                        <YAxis yAxisId="rain" orientation="right" tick={{ fontSize: 11, fill: '#94a3b8' }} unit="mm" domain={[0, (dataMax: number) => Math.max(10, Math.ceil((dataMax || 10) * 1.25))]} />
                        <Tooltip contentStyle={{ fontSize: 12, borderRadius: 8 }} />
                        <Legend wrapperStyle={{ fontSize: 11 }} />
                        <Bar isAnimationActive={false} yAxisId="rain" dataKey="降水mm" fill="#93c5fd" radius={[3, 3, 0, 0]} maxBarSize={18} />
                        <Line isAnimationActive={false} yAxisId="temp" type="monotone" dataKey="最高温℃" stroke="#ea580c" strokeWidth={2} dot={{ r: 2 }} />
                        <Line isAnimationActive={false} yAxisId="temp" type="monotone" dataKey="最低温℃" stroke="#2563eb" strokeWidth={2} dot={{ r: 2 }} />
                      </ComposedChart>
                    </ResponsiveContainer>
                  </div>
                  <div className="wx-days-table-wrap">
                    <table className="wx-days-table">
                      <thead>
                        <tr>
                          <th>日期</th>
                          <th>天气</th>
                          <th>最高/最低℃</th>
                          <th>平均℃</th>
                          <th>降水mm</th>
                          <th>风速km/h</th>
                          <th>数据性质</th>
                        </tr>
                      </thead>
                      <tbody>
                        {queryResult.days.slice(0, 16).map((d) => (
                          <tr key={d.date}>
                            <td className="tnum">{d.date}</td>
                            <td>{d.weather_label}</td>
                            <td className="tnum">{fmtNum(d.tmax, 1)} / {fmtNum(d.tmin, 1)}</td>
                            <td className="tnum">{fmtNum(d.tmean, 1)}</td>
                            <td className="tnum">{fmtNum(d.precip, 1)}</td>
                            <td className="tnum">{fmtNum(d.wind_max, 1)}</td>
                            <td>
                              <span className="wx-kind-tag">{d.data_kind || queryKind}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {isClimateFallback && (
                    <div className="wx-alert is-warn">
                      该时段超出实时预报范围，当前展示「历史同期气候均值/离线估算」，仅作趋势参考；在推演沙箱中也会按参考性质参与测算。
                    </div>
                  )}
                  <div className="wx-source-line">
                    数据来源：{queryResult.source?.name || 'Open-Meteo'} · {STATUS_LABEL[queryResult.source?.status || ''] || queryResult.source?.status || '—'}
                    {queryResult.source?.message ? ` · ${queryResult.source.message}` : ''}
                  </div>
                  <div className="wx-actions-row">
                    <button
                      type="button"
                      className="btn btn-primary"
                      data-weather-import-btn="1"
                      disabled={importing}
                      onClick={() => void handleImportWeather()}
                    >
                      {importing ? '带入中…' : '把当前查询天气带入推演沙箱'}
                    </button>
                    <span className="wx-hint">带入后会在事件篮子中显示原始查询与解析后的品类影响，可随时停用或删除</span>
                  </div>
                </>
              ) : (
                <div className="wx-empty">该时间点/地点暂无日级明细数据，请调整日期范围或地点后重试。</div>
              )}
            </div>
          )}
        </section>

        {/* 3. 业务联动 */}
        <section className="wx-section">
          <div className="wx-sec-head">
            <div>
              <div className="wx-sec-title">自动业务联动：天气因子已进入预测与排产</div>
              <div className="wx-sec-sub">
                后台每 30 分钟自动按工厂关联地点抓取天气并重算修正；当前基准日 {ctx?.as_of_date || meta?.enterprise?.as_of_date || '—'}
                {ctx?.version ? ` · 预测版本 ${ctx.version}` : ''}
              </div>
            </div>
            <button
              type="button"
              className="btn"
              disabled={refreshing || ctxLoading}
              onClick={() => void handleRefreshWeather()}
            >
              {refreshing ? '刷新中…' : '刷新天气与修正'}
            </button>
          </div>

          {ctxError && (
            <div className="wx-alert is-warn">
              业务天气上下文加载失败：{ctxError}。预测与排产主链路不受影响。
            </div>
          )}
          {ctxLoading && !ctx && <div className="wx-empty">正在读取预测/排产天气因子与修正结果…</div>}

          {ctx && (
            <div className="wx-biz" data-weather-business-context="1">
              <div className="wx-biz-summary">
                <div className="wx-biz-kpi">
                  <span>天气修正净影响</span>
                  <b className={(totals.total_delta_qty || 0) >= 0 ? 'is-up' : 'is-down'}>
                    {(totals.total_delta_qty || 0) >= 0 ? '+' : ''}
                    {fmtNum(totals.total_delta_qty || 0, 0)} 箱
                  </b>
                  <small>
                    占基线 {totals.net_pct || 0}% · 影响 {totals.affected_sku_count || 0} 个 SKU · {ctx.weeks?.length || 0} 周
                  </small>
                </div>
                <div className="wx-biz-kpi">
                  <span>来源状态</span>
                  <b>{STATUS_LABEL[ctx.source?.status || ''] || ctx.source?.status || '—'}</b>
                  <small>
                    {ctx.factor_name || '实时天气修正'} · 因子池{totals && ctx.factor_whitelisted === false ? '未启用' : '已启用'}
                    {ctx.cached ? ' · 缓存结果' : ''}
                  </small>
                </div>
              </div>
              {ctx.source?.message && <div className="wx-source-line">{ctx.source.message}</div>}

              {(ctx.category_impacts || []).length > 0 && (
                <div className="wx-subblock">
                  <div className="wx-subtitle">按品类修正</div>
                  <div className="wx-cat-row">
                    {(ctx.category_impacts || []).map((c) => (
                      <div key={c.category} className="wx-cat-chip">
                        <span>{c.category}</span>
                        <b className={c.delta_qty >= 0 ? 'is-up' : 'is-down'}>
                          {c.delta_qty >= 0 ? '+' : ''}{fmtNum(c.delta_qty, 0)} 箱
                        </b>
                        <small>周均 {c.avg_uplift_pct >= 0 ? '+' : ''}{fmtNum(c.avg_uplift_pct, 1)}%</small>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {(ctx.factories || []).length > 0 && (
                <div className="wx-subblock">
                  <div className="wx-subtitle">关联工厂周度天气</div>
                  {(ctx.factories || []).map((f) => (
                    <div key={f.factory_code} className="wx-factory-block">
                      <div className="wx-factory-head">
                        <strong>{f.factory_name || f.factory_code}</strong>
                        <span>{f.location}</span>
                        <span className={`pill ${f.source_status === 'live' ? 'pill-ok' : f.source_status === 'cached' ? 'pill-info' : 'pill-warn'}`}>
                          {STATUS_LABEL[f.source_status] || f.source_status}
                        </span>
                      </div>
                      <div className="wx-week-strip">
                        {(f.weekly || []).slice(0, 8).map((w) => (
                          <div key={w.week_start} className="wx-week-cell" title={`${w.week_start} ~ ${w.week_end} · ${w.data_kind || ''}`}>
                            <span>{w.week_start?.slice(5)}</span>
                            <b>{fmtNum(w.avg_temp, 1)}℃</b>
                            <small>{fmtNum(w.min_temp, 0)}~{fmtNum(w.max_temp, 0)}℃</small>
                            {w.delta_qty !== 0 && (
                              <em className={w.delta_qty >= 0 ? 'is-up' : 'is-down'}>
                                {w.delta_qty >= 0 ? '+' : ''}{fmtNum(w.delta_qty, 0)}
                              </em>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {(ctx.top_sku_impacts || []).length > 0 && (
                <div className="wx-subblock">
                  <div className="wx-subtitle">受影响较大的 SKU（Top 5）</div>
                  <table className="wx-days-table">
                    <thead>
                      <tr>
                        <th>SKU</th>
                        <th>品类</th>
                        <th>周起始</th>
                        <th>修正幅度</th>
                        <th>数量影响</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ctx.top_sku_impacts || []).slice(0, 5).map((r, idx) => (
                        <tr key={`${r.sku_id}-${r.week_start || idx}`}>
                          <td>{r.sku_name}</td>
                          <td>{r.category}</td>
                          <td className="tnum">{r.week_start || '—'}</td>
                          <td className="tnum">{r.uplift_pct >= 0 ? '+' : ''}{fmtNum(r.uplift_pct, 1)}%</td>
                          <td className={`tnum ${r.delta_qty >= 0 ? 'is-up' : 'is-down'}`}>
                            {r.delta_qty >= 0 ? '+' : ''}{fmtNum(r.delta_qty, 0)} 箱
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {apsNotes.length > 0 && (
                <div className="wx-subblock">
                  <div className="wx-subtitle">排产分析中的天气提示</div>
                  <ul className="wx-notes">
                    {apsNotes.map((n, idx) => (
                      <li key={idx}>{n}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
      <PlanBranchDiffModal
        open={Boolean(weatherBranch)}
        branch={weatherBranch}
        onClose={() => setWeatherBranch(null)}
        onBranchChange={(next) => setWeatherBranch(next)}
        onMerged={() => {
          void Promise.all([
            loadCurrent(locationInput || factoryCity, true),
            loadContext(true),
            runQuery(queryLocation || locationInput || factoryCity, startDate, endDate, true),
          ]);
        }}
      />
    </SlideDrawer>
  );
}