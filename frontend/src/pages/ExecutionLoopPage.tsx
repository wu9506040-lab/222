import { useCallback, useEffect, useState } from 'react';
import { apiGet, isAbortError } from '../api/client';
import { useAppContext } from '../store/AppContext';
import { PageStateBanner } from '../components/common/PageStateBanner';
import { OrdersProcurementTab } from '../components/execution/OrdersProcurementTab';
import { ShopfloorWarehouseTab } from '../components/execution/ShopfloorWarehouseTab';
import { InventorySingleBookTab } from '../components/execution/InventorySingleBookTab';
import type { ExecutionLoopOverview, InventoryBookResponse } from '../components/execution/executionTypes';

type ExecTab = 'orders' | 'shopfloor' | 'book';

export default function ExecutionLoopPage() {
  const { factory, pushToast, refreshTick } = useAppContext();
  const [tab, setTab] = useState<ExecTab>('orders');
  const [data, setData] = useState<ExecutionLoopOverview | null>(null);
  const [book, setBook] = useState<InventoryBookResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError('');
    try {
      const [ov, bk] = await Promise.all([
        apiGet<ExecutionLoopOverview>('/execution/loop/overview', { factory }, { signal }),
        apiGet<InventoryBookResponse>('/execution/inventory-book', { limit: 25 }, { signal }),
      ]);
      if (signal?.aborted) return;
      setData(ov);
      setBook(bk);
    } catch (e) {
      if (!signal?.aborted && !isAbortError(e)) setError(e instanceof Error ? e.message : '加载失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [factory]);

  useEffect(() => {
    const ac = new AbortController();
    void loadAll(ac.signal);
    return () => ac.abort();
  }, [loadAll, refreshTick]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-execution-loop-page="1">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 17 }}>执行闭环工作台（订单 → 采购 → 报工 → 入库 → 发货 → 一本账）</h2>
          <div className="muted" style={{ fontSize: 12 }}>真实新建业务单据端到端贯通 · 0 发货绝不用工单数冒充准时交付率</div>
        </div>
        <div className="seg-group">
          <button type="button" className={`seg-btn ${tab === 'orders' ? 'active' : ''}`} data-exec-tab="orders" onClick={() => setTab('orders')}>订单 / 申报 / 采购</button>
          <button type="button" className={`seg-btn ${tab === 'shopfloor' ? 'active' : ''}`} data-exec-tab="shopfloor" onClick={() => setTab('shopfloor')}>报工 / 入库 / 发货 / 死信</button>
          <button type="button" className={`seg-btn ${tab === 'book' ? 'active' : ''}`} data-exec-tab="book" onClick={() => setTab('book')}>库存一本账对账</button>
        </div>
      </div>

      {error && <PageStateBanner error={error} onRetry={() => { void loadAll(); }} />}
      {!data && loading && <PageStateBanner loading loadingText="正在加载执行闭环数据…" />}

      {data && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 }}>
            <div className="card" style={{ padding: '10px 12px' }}><div className="muted" style={{ fontSize: 11.5 }}>真实发货 OTD</div><strong className="tnum" style={{ fontSize: 18 }}>{data.kpis.real_shipment_otd_pct == null ? '暂无发货' : `${data.kpis.real_shipment_otd_pct}%`}</strong></div>
            <div className="card" style={{ padding: '10px 12px' }}><div className="muted" style={{ fontSize: 11.5 }}>待发销售订单行</div><strong className="tnum" style={{ fontSize: 18 }}>{data.kpis.open_so_count}</strong></div>
            <div className="card" style={{ padding: '10px 12px' }}><div className="muted" style={{ fontSize: 11.5 }}>未收齐采购 PO</div><strong className="tnum" style={{ fontSize: 18 }}>{data.kpis.open_po_count}</strong></div>
            <div className="card" style={{ padding: '10px 12px' }}><div className="muted" style={{ fontSize: 11.5 }}>在制/待完工单</div><strong className="tnum" style={{ fontSize: 18 }}>{data.kpis.active_wo_count}</strong></div>
            <div className="card" style={{ padding: '10px 12px' }}><div className="muted" style={{ fontSize: 11.5 }}>Outbox 死信</div><strong className="tnum" style={{ fontSize: 18, color: data.kpis.dead_outbox_count > 0 ? '#dc2626' : '#15803d' }}>{data.kpis.dead_outbox_count}</strong></div>
          </div>

          {tab === 'orders' && <OrdersProcurementTab data={data} onReload={() => { void loadAll(); }} pushToast={pushToast} />}
          {tab === 'shopfloor' && <ShopfloorWarehouseTab data={data} onReload={() => { void loadAll(); }} pushToast={pushToast} />}
          {tab === 'book' && <InventorySingleBookTab book={book} onReload={() => { void loadAll(); }} pushToast={pushToast} />}
        </>
      )}
    </div>
  );
}
