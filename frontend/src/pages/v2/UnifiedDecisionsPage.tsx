import { V2ExceptionCenter } from '../../components/v2/V2ExceptionCenter';

/** 异常决策中心：仅保留已验证的 v2 异常重排主区，彻底移除旧 v1 工具栏与空列表。 */
export default function UnifiedDecisionsPage() {
  return (
    <div className="v2p-page" data-page-id="decisions" data-testid="v2p-decisions">
      <V2ExceptionCenter />
    </div>
  );
}
