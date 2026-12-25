import { useCallback, useEffect, useState } from 'react';
import { api, useCurrentUser } from '@aegisops/webui-contract-sdk';

interface SummaryCounts {
  total: number;
  l1_filtered: number;
  pending: number;
  confirmed_tp: number;
  marked_fp: number;
  ignored: number;
  feishu_notified: number;
  grounding_ok: number;
  llm_total: number;
  feedback_total: number;
}

interface SourceWeight {
  source: string;
  category: string;
  tp_count: number;
  fp_count: number;
  prior_precision: number;
}

interface FeishuSummary {
  enabled: boolean;
  receive_id: string;
  receive_id_type: string;
  configured: boolean;
}

interface SummaryResponse {
  counts: SummaryCounts;
  source_weights: SourceWeight[];
  feishu: FeishuSummary;
}

interface EventItem {
  event_id: string;
  alarm_id: number | null;
  source: string;
  ioc_value: string;
  category: string;
  severity: string;
  verdict: string;
  confidence: number;
  l1_decision: string;
  notified: boolean;
  description: string;
  summary: string;
  grounding_passed: boolean | null;
  rag_hit_count: number;
  human_disposition: {
    disposition?: string;
    operator_id?: string;
    reason?: string;
    handled_at?: string;
  } | null;
  created_at: string;
}

interface EventDetailResponse {
  alarm_id: number;
  event_id: string;
  facts: Array<{ ref: string; field: string; value: string }>;
  alert_title: string;
  source: string;
  category: string;
  ip: string;
  log_time: string;
  triage_record: {
    event_id: string;
    l1_decision: string;
    l1_score: number | null;
    verdict: string;
    confidence: number;
    severity: string;
    notified: boolean;
    verdict_json: {
      rag_hits?: Array<{
        ref: string;
        kb: string;
        title: string;
        similarity: number;
        paragraph_id?: string;
      }>;
      verified?: {
        verdict?: string;
        confidence?: number;
        severity?: string;
        summary?: string;
        evidence?: Array<{ claim: string; ref: string }>;
        uncertainties?: string[];
        recommended_actions?: string[];
        grounding_passed?: boolean;
        grounding_violations?: string[];
      };
      human_disposition?: {
        disposition?: string;
        operator_id?: string;
        reason?: string;
        handled_at?: string;
      };
    };
    created_at: string;
  } | null;
  feedback_history: Array<{
    feedback_id: number;
    operator_id: string;
    label: string;
    reason: string;
    add_whitelist: boolean;
    created_at: string;
  }>;
}

interface FeishuChat {
  chat_id: string;
  name: string;
  description?: string;
  chat_mode?: string;
}

interface FeishuStatusResponse {
  enabled: boolean;
  receive_id: string;
  receive_id_type: string;
  configured: boolean;
  chats: FeishuChat[];
  chats_error?: string;
}

const PAGE_CSS = `
.ti-wb {
  --wb-bg: #f6f8fb;
  --wb-card: #ffffff;
  --wb-subtle: #f1f5f9;
  --wb-border: #e2e8f0;
  --wb-text: #0f172a;
  --wb-muted: #64748b;
  --wb-accent: #2563eb;
  --wb-danger: #dc2626;
  --wb-success: #16a34a;
  --wb-warn: #d97706;
  background: var(--wb-bg);
  color: var(--wb-text);
  height: 100%;
  position: relative;
  display: flex;
  flex-direction: column;
  font-size: 13px;
}
.dark .ti-wb {
  --wb-bg: rgb(var(--ui-canvas));
  --wb-card: rgb(var(--ui-surface));
  --wb-subtle: rgb(var(--ui-subtle));
  --wb-border: rgb(var(--ui-border));
  --wb-text: rgb(var(--ui-text));
  --wb-muted: rgb(var(--ui-muted));
}
.ti-wb * { box-sizing: border-box; }
.ti-wb-btn {
  padding: 6px 12px;
  border-radius: 6px;
  border: 1px solid var(--wb-border);
  background: var(--wb-card);
  color: var(--wb-text);
  cursor: pointer;
  font-size: 12px;
  font-weight: 500;
  transition: opacity 0.15s;
}
.ti-wb-btn:hover:not(:disabled) { opacity: 0.85; }
.ti-wb-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.ti-wb-btn-primary { background: var(--wb-accent); color: #fff; border-color: var(--wb-accent); }
.ti-wb-btn-danger { background: var(--wb-danger); color: #fff; border-color: var(--wb-danger); }
.ti-wb-btn-success { background: var(--wb-success); color: #fff; border-color: var(--wb-success); }
.ti-wb-btn-feishu { background: #3370ff; color: #fff; border-color: #3370ff; }
.ti-wb-input, .ti-wb-select, .ti-wb-textarea {
  background: var(--wb-card);
  color: var(--wb-text);
  border: 1px solid var(--wb-border);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 12px;
}
.ti-wb-pill {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.4;
}
.ti-wb-card-item {
  padding: 10px 12px;
  border-bottom: 1px solid var(--wb-border);
  cursor: pointer;
  background: var(--wb-card);
}
.ti-wb-card-item:hover { background: var(--wb-subtle); }
.ti-wb-card-item.active {
  background: rgba(37, 99, 235, 0.10);
  border-left: 3px solid var(--wb-accent);
}
.ti-wb-section {
  background: var(--wb-card);
  border: 1px solid var(--wb-border);
  border-radius: 8px;
  padding: 14px;
  margin-bottom: 12px;
}
`;

function verdictStyle(verdict: string): { bg: string; color: string; label: string } {
  const v = (verdict || '').toUpperCase();
  if (v === 'TP') return { bg: 'rgba(220,38,38,0.14)', color: '#dc2626', label: 'TP · 真实威胁' };
  if (v === 'FP') return { bg: 'rgba(22,163,74,0.14)', color: '#16a34a', label: 'FP · 误报' };
  return { bg: 'rgba(217,119,6,0.16)', color: '#d97706', label: 'UNCERTAIN · 待核实' };
}

function sevStyle(sev: string): { bg: string; color: string } {
  const s = (sev || '').toLowerCase();
  if (s === 'critical') return { bg: '#dc2626', color: '#fff' };
  if (s === 'high') return { bg: 'rgba(234,88,12,0.18)', color: '#ea580c' };
  if (s === 'low') return { bg: 'rgba(37,99,235,0.14)', color: '#2563eb' };
  return { bg: 'rgba(202,138,4,0.16)', color: '#b45309' };
}

function dispLabel(d?: string): string {
  if (d === 'confirmed_tp') return '已确认威胁';
  if (d === 'marked_fp') return '已标误报';
  if (d === 'ignored') return '已忽略';
  return d || '已处置';
}

export default function Page() {
  const currentUser = useCurrentUser() as { username?: string; name?: string } | null;

  const [summary, setSummary] = useState<SummaryResponse | null>(null);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [totalEvents, setTotalEvents] = useState(0);
  const [loadingList, setLoadingList] = useState(false);

  const [statusFilter, setStatusFilter] = useState<'pending' | 'handled' | 'all' | 'l1'>('pending');
  const [verdictFilter, setVerdictFilter] = useState('');
  const [keyword, setKeyword] = useState('');

  const [selectedAlarmId, setSelectedAlarmId] = useState<number | null>(null);
  const [detail, setDetail] = useState<EventDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [fbReason, setFbReason] = useState('');
  const [addWhitelist, setAddWhitelist] = useState(false);
  const [ttlDays, setTtlDays] = useState(7);
  const [submittingFb, setSubmittingFb] = useState(false);
  const [actionBanner, setActionBanner] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const [recheckHints, setRecheckHints] = useState('');
  const [rechecking, setRechecking] = useState(false);
  const [recheckDiff, setRecheckDiff] = useState<any>(null);

  const [triagingNext, setTriagingNext] = useState(false);
  const [pushAfterTriage, setPushAfterTriage] = useState(true);

  const [showFeishuDrawer, setShowFeishuDrawer] = useState(false);
  const [feishuStatus, setFeishuStatus] = useState<FeishuStatusResponse | null>(null);
  const [feishuEnabledDraft, setFeishuEnabledDraft] = useState(true);
  const [feishuReceiveIdDraft, setFeishuReceiveIdDraft] = useState('');
  const [feishuReceiveTypeDraft, setFeishuReceiveTypeDraft] = useState('chat_id');
  const [savingFeishu, setSavingFeishu] = useState(false);
  const [pushingFeishu, setPushingFeishu] = useState(false);

  const loadSummary = useCallback(async () => {
    try {
      const res = await api.page.get<SummaryResponse>('/summary');
      if (res.data && (res.data as any).counts) {
        setSummary(res.data);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `加载统计失败: ${e?.message || e}` });
    }
  }, []);

  const loadEvents = useCallback(async () => {
    setLoadingList(true);
    try {
      const params = new URLSearchParams({
        status: statusFilter,
        verdict: verdictFilter,
        keyword,
        limit: '50',
        offset: '0',
      });
      const res = await api.page.get<{ total: number; items: EventItem[] }>(`/events?${params.toString()}`);
      const list = res.data?.items || [];
      setEvents(list);
      setTotalEvents(res.data?.total || 0);
      if (list.length > 0 && selectedAlarmId === null && list[0].alarm_id) {
        setSelectedAlarmId(list[0].alarm_id);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `加载告警列表失败: ${e?.message || e}` });
    } finally {
      setLoadingList(false);
    }
  }, [statusFilter, verdictFilter, keyword, selectedAlarmId]);

  const loadDetail = useCallback(async (alarmId: number) => {
    setLoadingDetail(true);
    setRecheckDiff(null);
    try {
      const res = await api.page.get<EventDetailResponse>(`/events/detail?alarm_id=${alarmId}`);
      setDetail(res.data);
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `加载详情失败: ${e?.message || e}` });
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  const loadFeishuStatus = useCallback(async () => {
    try {
      const res = await api.page.get<FeishuStatusResponse>('/feishu/status');
      if (res.data) {
        setFeishuStatus(res.data);
        setFeishuEnabledDraft(Boolean(res.data.enabled));
        setFeishuReceiveIdDraft(res.data.receive_id || '');
        setFeishuReceiveTypeDraft(res.data.receive_id_type || 'chat_id');
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `获取飞书状态失败: ${e?.message || e}` });
    }
  }, []);

  useEffect(() => {
    loadSummary();
  }, [loadSummary]);

  useEffect(() => {
    loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    if (selectedAlarmId !== null) {
      loadDetail(selectedAlarmId);
    }
  }, [selectedAlarmId, loadDetail]);

  const handleFeedback = async (label: 'TP' | 'FP') => {
    if (!selectedAlarmId) return;
    setSubmittingFb(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/feedback', {
        alarm_id: selectedAlarmId,
        label,
        reason: fbReason.trim() || `值班人在平台界面标记为 ${label}`,
        add_whitelist: label === 'FP' ? addWhitelist : false,
        ttl_days: ttlDays,
      });
      const d = res.data;
      if (d?.ok === false) {
        setActionBanner({ type: 'err', text: `提交失败: ${d.error}` });
      } else {
        const mkb = d?.maxkb_sync || {};
        const mkbMsg =
          mkb.action === 'error'
            ? `⚠️ MaxKB 同步失败 (${mkb.error})，PG 已保存`
            : `MaxKB: ${mkb.action || 'ok'}`;
        const prec = d?.source_weight?.prior_precision;
        setActionBanner({
          type: mkb.action === 'error' ? 'err' : 'ok',
          text: `已保存反馈 #${d.feedback_id}（${label}）· 来源先验更新为 ${prec ?? '-'} · ${mkbMsg}`,
        });
        setFbReason('');
        setAddWhitelist(false);
        await Promise.all([loadSummary(), loadEvents(), loadDetail(selectedAlarmId)]);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `反馈提交异常: ${e?.message || e}` });
    } finally {
      setSubmittingFb(false);
    }
  };

  const handleIgnore = async () => {
    if (!selectedAlarmId) return;
    setSubmittingFb(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/ignore', {
        alarm_id: selectedAlarmId,
        reason: fbReason.trim() || '值班人在平台界面忽略该告警',
      });
      const d = res.data;
      if (d?.ok === false) {
        setActionBanner({ type: 'err', text: `忽略失败: ${d.error}` });
      } else {
        setActionBanner({
          type: 'ok',
          text: `已忽略告警 ${d.event_id}（仅记录 PG 并更新权重，不写入 MaxKB）`,
        });
        setFbReason('');
        await Promise.all([loadSummary(), loadEvents(), loadDetail(selectedAlarmId)]);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `忽略异常: ${e?.message || e}` });
    } finally {
      setSubmittingFb(false);
    }
  };

  const handleRecheck = async () => {
    if (!selectedAlarmId || !recheckHints.trim()) return;
    setRechecking(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/recheck', {
        alarm_id: selectedAlarmId,
        hints: recheckHints.trim(),
      });
      const d = res.data;
      if (d?.ok === false) {
        setActionBanner({ type: 'err', text: `重判失败: ${d.error}` });
      } else {
        setRecheckDiff(d);
        setActionBanner({
          type: 'ok',
          text: `已完成带线索重判：${d?.before?.verdict || '-'} → ${d?.after?.verdict || '-'}（置信度 ${d?.after?.confidence ?? '-'}%）`,
        });
        await Promise.all([loadSummary(), loadEvents(), loadDetail(selectedAlarmId)]);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `重判异常: ${e?.message || e}` });
    } finally {
      setRechecking(false);
    }
  };

  const handleTriageNext = async () => {
    setTriagingNext(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/triage-next', {
        push_feishu: pushAfterTriage,
      });
      const d = res.data;
      if (!d?.ok) {
        setActionBanner({ type: 'err', text: d?.error || d?.message || '未找到待研判告警' });
      } else {
        const fsInfo = d?.feishu_notify?.sent
          ? `· 已推送飞书 (${d.feishu_notify.message_id || 'ok'})`
          : pushAfterTriage
            ? `· 飞书未推送 (${d?.feishu_notify?.reason || 'skipped'})`
            : '';
        setActionBanner({
          type: 'ok',
          text: `已研判新告警 ${d.event_id}（${d?.verified?.verdict || 'L1'}，命中 MaxKB ${d.rag_hit_count || 0} 条）${fsInfo}`,
        });
        if (d.alarm_id) setSelectedAlarmId(d.alarm_id);
        await Promise.all([loadSummary(), loadEvents()]);
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `拉取研判异常: ${e?.message || e}` });
    } finally {
      setTriagingNext(false);
    }
  };

  const handlePushFeishu = async () => {
    if (!selectedAlarmId) return;
    setPushingFeishu(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/feishu/push', {
        alarm_id: selectedAlarmId,
      });
      const d = res.data;
      if (d?.sent) {
        setActionBanner({
          type: 'ok',
          text: `已推送飞书交互卡片至 ${d.receive_id}（message_id: ${d.message_id}）`,
        });
        await Promise.all([loadSummary(), loadEvents(), loadDetail(selectedAlarmId)]);
      } else {
        setActionBanner({
          type: 'err',
          text: `飞书推送未发出: ${d?.error || d?.reason || JSON.stringify(d)}`,
        });
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `飞书推送失败: ${e?.message || e}` });
    } finally {
      setPushingFeishu(false);
    }
  };

  const handleSaveFeishuConfig = async () => {
    setSavingFeishu(true);
    setActionBanner(null);
    try {
      const res = await api.page.post<any>('/feishu/config', {
        enabled: feishuEnabledDraft,
        receive_id: feishuReceiveIdDraft,
        receive_id_type: feishuReceiveTypeDraft,
      });
      const d = res.data;
      if (d?.ok) {
        setActionBanner({
          type: 'ok',
          text: `飞书推送通道已更新：自动推送=${d.enabled ? '开启' : '关闭'}，目标=${d.receive_id || '未配置'}`,
        });
        await Promise.all([loadSummary(), loadFeishuStatus()]);
      } else {
        setActionBanner({ type: 'err', text: `保存失败: ${d?.error || 'unknown'}` });
      }
    } catch (e: any) {
      setActionBanner({ type: 'err', text: `保存飞书配置异常: ${e?.message || e}` });
    } finally {
      setSavingFeishu(false);
    }
  };

  const counts = summary?.counts;
  const groundingRate =
    counts && counts.llm_total > 0 ? Math.round((counts.grounding_ok / counts.llm_total) * 100) : 100;
  const verified = detail?.triage_record?.verdict_json?.verified;
  const ragHits = detail?.triage_record?.verdict_json?.rag_hits || [];
  const humanDisp = detail?.triage_record?.verdict_json?.human_disposition;

  return (
    <div className="ti-wb">
      <style>{PAGE_CSS}</style>

      {/* Top Header & KPI Bar */}
      <div
        style={{
          padding: '12px 16px',
          borderBottom: '1px solid var(--wb-border)',
          background: 'var(--wb-card)',
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
          <div>
            <div style={{ fontSize: 16, fontWeight: 700 }}>🛡️ 值班研判台</div>
            <div style={{ fontSize: 11, color: 'var(--wb-muted)' }}>
              AegisOps 平台研判 + MaxKB RAG 学习 + 飞书推送联动 · 当前值班：{currentUser?.username || currentUser?.name || '管理员'}
            </div>
          </div>

          {counts && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <span className="ti-wb-pill" style={{ background: 'rgba(217,119,6,0.14)', color: '#d97706' }}>
                待处置 {counts.pending}
              </span>
              <span className="ti-wb-pill" style={{ background: 'rgba(220,38,38,0.14)', color: '#dc2626' }}>
                确认威胁 {counts.confirmed_tp}
              </span>
              <span className="ti-wb-pill" style={{ background: 'rgba(22,163,74,0.14)', color: '#16a34a' }}>
                标记误报 {counts.marked_fp}
              </span>
              <span className="ti-wb-pill" style={{ background: 'rgba(51,112,255,0.14)', color: '#3370ff' }}>
                已推飞书 {counts.feishu_notified}
              </span>
              <span className="ti-wb-pill" style={{ background: 'var(--wb-subtle)', color: 'var(--wb-text)' }}>
                防幻觉通过 {groundingRate}%
              </span>
              <span className="ti-wb-pill" style={{ background: 'var(--wb-subtle)', color: 'var(--wb-muted)' }}>
                L1降噪 {counts.l1_filtered}
              </span>
            </div>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--wb-muted)' }}>
            <input
              type="checkbox"
              checked={pushAfterTriage}
              onChange={(e) => setPushAfterTriage(e.target.checked)}
            />
            研判后推飞书
          </label>
          <button
            className="ti-wb-btn ti-wb-btn-primary"
            disabled={triagingNext}
            onClick={handleTriageNext}
          >
            {triagingNext ? '研判中...' : '拉取研判下一条'}
          </button>
          <button
            className="ti-wb-btn ti-wb-btn-feishu"
            onClick={() => {
              setShowFeishuDrawer(true);
              loadFeishuStatus();
            }}
          >
            飞书通道：{summary?.feishu?.enabled ? '自动开启' : '手动推送'}
          </button>
          <button
            className="ti-wb-btn"
            onClick={() => {
              loadSummary();
              loadEvents();
              if (selectedAlarmId) loadDetail(selectedAlarmId);
            }}
          >
            刷新
          </button>
        </div>
      </div>

      {/* Action Status Banner */}
      {actionBanner && (
        <div
          style={{
            padding: '8px 16px',
            fontSize: 12,
            background: actionBanner.type === 'ok' ? 'rgba(22,163,74,0.12)' : 'rgba(220,38,38,0.12)',
            color: actionBanner.type === 'ok' ? '#15803d' : '#dc2626',
            borderBottom: '1px solid var(--wb-border)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <span>{actionBanner.text}</span>
          <button
            style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700 }}
            onClick={() => setActionBanner(null)}
          >
            ✕
          </button>
        </div>
      )}

      {/* Main Split Workspace */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>
        {/* Left: Alarm Queue */}
        <div
          style={{
            width: 360,
            borderRight: '1px solid var(--wb-border)',
            display: 'flex',
            flexDirection: 'column',
            background: 'var(--wb-card)',
          }}
        >
          <div style={{ padding: 10, borderBottom: '1px solid var(--wb-border)', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', gap: 4 }}>
              {(
                [
                  ['pending', '待处置'],
                  ['handled', '已处置'],
                  ['all', '全部'],
                  ['l1', 'L1噪声'],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  className={`ti-wb-btn ${statusFilter === key ? 'ti-wb-btn-primary' : ''}`}
                  style={{ flex: 1, padding: '4px 6px' }}
                  onClick={() => setStatusFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <select
                className="ti-wb-select"
                value={verdictFilter}
                onChange={(e) => setVerdictFilter(e.target.value)}
                style={{ width: 110 }}
              >
                <option value="">全部裁决</option>
                <option value="UNCERTAIN">UNCERTAIN</option>
                <option value="TP">TP</option>
                <option value="FP">FP</option>
              </select>
              <input
                className="ti-wb-input"
                style={{ flex: 1 }}
                placeholder="搜索 event_id / IP / 关键词..."
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
            </div>
            <div style={{ fontSize: 11, color: 'var(--wb-muted)' }}>
              {loadingList ? '加载中...' : `共 ${totalEvents} 条记录（显示最新 ${events.length} 条）`}
            </div>
          </div>

          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto' }}>
            {events.map((ev) => {
              const vs = verdictStyle(ev.verdict);
              const ss = sevStyle(ev.severity);
              const active = ev.alarm_id !== null && ev.alarm_id === selectedAlarmId;
              return (
                <div
                  key={ev.event_id}
                  className={`ti-wb-card-item ${active ? 'active' : ''}`}
                  onClick={() => ev.alarm_id && setSelectedAlarmId(ev.alarm_id)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: 12 }}>{ev.event_id}</span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <span className="ti-wb-pill" style={{ background: ss.bg, color: ss.color }}>
                        {ev.severity}
                      </span>
                      <span className="ti-wb-pill" style={{ background: vs.bg, color: vs.color }}>
                        {ev.verdict} {ev.confidence}%
                      </span>
                    </div>
                  </div>
                  <div
                    style={{
                      marginTop: 4,
                      fontSize: 12,
                      color: 'var(--wb-text)',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {ev.summary || ev.description}
                  </div>
                  <div
                    style={{
                      marginTop: 5,
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      fontSize: 11,
                      color: 'var(--wb-muted)',
                    }}
                  >
                    <span>
                      {ev.source} · {ev.ioc_value || ev.category}
                    </span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      {ev.notified && (
                        <span className="ti-wb-pill" style={{ background: 'rgba(51,112,255,0.12)', color: '#3370ff' }}>
                          飞书已推
                        </span>
                      )}
                      {ev.human_disposition && (
                        <span className="ti-wb-pill" style={{ background: 'rgba(22,163,74,0.14)', color: '#16a34a' }}>
                          {dispLabel(ev.human_disposition.disposition)}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
            {!loadingList && events.length === 0 && (
              <div style={{ padding: 24, textAlign: 'center', color: 'var(--wb-muted)' }}>暂无符合条件的告警</div>
            )}
          </div>
        </div>

        {/* Right: Detail & Operations */}
        <div style={{ flex: 1, minWidth: 0, overflowY: 'auto', padding: 16 }}>
          {!selectedAlarmId ? (
            <div style={{ padding: 40, textAlign: 'center', color: 'var(--wb-muted)' }}>
              请在左侧选择一条告警进行研判查看与处置
            </div>
          ) : loadingDetail || !detail ? (
            <div style={{ padding: 40, textAlign: 'center', color: 'var(--wb-muted)' }}>正在加载告警详情...</div>
          ) : (
            <>
              <div className="ti-wb-section">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap' }}>
                  <div>
                    <div style={{ fontSize: 16, fontWeight: 700 }}>{detail.alert_title || detail.event_id}</div>
                    <div style={{ marginTop: 4, fontSize: 12, color: 'var(--wb-muted)' }}>
                      事件 ID：<code>{detail.event_id}</code> · 来源：<code>{detail.source}</code> · 分类：{detail.category} · 主机/IP：<code>{detail.ip || '-'}</code> · 时间：{detail.log_time || '-'}
                    </div>
                    <div style={{ marginTop: 8, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {verified && (
                        <span
                          className="ti-wb-pill"
                          style={{
                            background: verdictStyle(detail.triage_record?.verdict || verified.verdict || '').bg,
                            color: verdictStyle(detail.triage_record?.verdict || verified.verdict || '').color,
                          }}
                        >
                          {verdictStyle(detail.triage_record?.verdict || verified.verdict || '').label}（置信度 {detail.triage_record?.confidence ?? verified.confidence}%）
                        </span>
                      )}
                      {verified && (
                        <span
                          className="ti-wb-pill"
                          style={{
                            background: verified.grounding_passed ? 'rgba(22,163,74,0.14)' : 'rgba(220,38,38,0.14)',
                            color: verified.grounding_passed ? '#16a34a' : '#dc2626',
                          }}
                        >
                          {verified.grounding_passed ? '✅ 防幻觉校验通过' : '⚠️ 防幻觉拦截升级'}
                        </span>
                      )}
                      {detail.triage_record?.notified && (
                        <span className="ti-wb-pill" style={{ background: 'rgba(51,112,255,0.14)', color: '#3370ff' }}>
                          📨 已推送飞书卡片
                        </span>
                      )}
                      {humanDisp && (
                        <span className="ti-wb-pill" style={{ background: 'rgba(22,163,74,0.16)', color: '#15803d' }}>
                          人工处置：{dispLabel(humanDisp.disposition)}（{humanDisp.operator_id}）
                        </span>
                      )}
                    </div>
                  </div>

                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      className="ti-wb-btn ti-wb-btn-feishu"
                      disabled={pushingFeishu}
                      onClick={handlePushFeishu}
                    >
                      {pushingFeishu ? '推送中...' : detail.triage_record?.notified ? '重新推送到飞书' : '推送到飞书'}
                    </button>
                  </div>
                </div>

                {verified?.summary && (
                  <div
                    style={{
                      marginTop: 12,
                      padding: 10,
                      borderRadius: 6,
                      background: 'var(--wb-subtle)',
                      lineHeight: 1.6,
                    }}
                  >
                    <strong>AI 研判摘要：</strong>
                    {verified.summary}
                  </div>
                )}
              </div>

              <div className="ti-wb-section">
                <div style={{ fontWeight: 700, marginBottom: 8 }}>⚖️ 值班裁决与增强学习反馈（同步写入 PG 与 MaxKB）</div>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                  {[
                    '经核实该主机属于安全团队恶意样本测试沙箱，查杀失败为预期演练行为',
                    '经核查确认属于生产业务主机真实失陷，需立即隔离处置',
                    '经核查属于内网合规安全扫描/运维脚本触发的误报',
                  ].map((preset) => (
                    <button
                      key={preset}
                      className="ti-wb-btn"
                      style={{ fontSize: 11, padding: '3px 8px' }}
                      onClick={() => setFbReason(preset)}
                    >
                      + {preset.slice(0, 18)}...
                    </button>
                  ))}
                </div>
                <textarea
                  className="ti-wb-textarea"
                  rows={2}
                  style={{ width: '100%', resize: 'vertical' }}
                  placeholder="填写具体判定理由（例如：主机归属、核查结论），将写入 MaxKB TI-Feedback-Cases 供后续同类告警 RAG 检索..."
                  value={fbReason}
                  onChange={(e) => setFbReason(e.target.value)}
                />
                <div style={{ marginTop: 10, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                      <input
                        type="checkbox"
                        checked={addWhitelist}
                        onChange={(e) => setAddWhitelist(e.target.checked)}
                      />
                      标记误报时加入 L1 白名单
                    </label>
                    {addWhitelist && (
                      <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                        TTL(天)：
                        <input
                          type="number"
                          min={1}
                          max={90}
                          className="ti-wb-input"
                          style={{ width: 64 }}
                          value={ttlDays}
                          onChange={(e) => setTtlDays(Number(e.target.value) || 7)}
                        />
                      </label>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      className="ti-wb-btn ti-wb-btn-danger"
                      disabled={submittingFb}
                      onClick={() => handleFeedback('TP')}
                    >
                      确认威胁 (TP)
                    </button>
                    <button
                      className="ti-wb-btn ti-wb-btn-success"
                      disabled={submittingFb}
                      onClick={() => handleFeedback('FP')}
                    >
                      标记误报 (FP)
                    </button>
                    <button
                      className="ti-wb-btn"
                      disabled={submittingFb}
                      onClick={handleIgnore}
                    >
                      忽略 (仅PG)
                    </button>
                  </div>
                </div>
              </div>

              <div className="ti-wb-section">
                <div style={{ fontWeight: 700, marginBottom: 8 }}>🔄 补充线索重判（带新上下文重新调用 RAG + LLM）</div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    className="ti-wb-input"
                    style={{ flex: 1 }}
                    placeholder="例如：已核实主机 192.168.181.19 属于生产核心数据库网段，非测试沙箱"
                    value={recheckHints}
                    onChange={(e) => setRecheckHints(e.target.value)}
                  />
                  <button
                    className="ti-wb-btn ti-wb-btn-primary"
                    disabled={rechecking || !recheckHints.trim()}
                    onClick={handleRecheck}
                  >
                    {rechecking ? '重判中...' : '带线索重判'}
                  </button>
                </div>
                {recheckDiff && (
                  <div
                    style={{
                      marginTop: 10,
                      padding: 10,
                      borderRadius: 6,
                      background: 'var(--wb-subtle)',
                      display: 'grid',
                      gridTemplateColumns: '1fr 1fr',
                      gap: 12,
                    }}
                  >
                    <div>
                      <div style={{ fontWeight: 600, marginBottom: 4 }}>重判前 (Before)</div>
                      <div>裁决：{recheckDiff.before?.verdict || '-'}（{recheckDiff.before?.confidence ?? '-'}%）</div>
                      <div style={{ color: 'var(--wb-muted)', marginTop: 4 }}>{recheckDiff.before?.summary || '-'}</div>
                    </div>
                    <div>
                      <div style={{ fontWeight: 600, marginBottom: 4 }}>重判后 (After)</div>
                      <div>裁决：{recheckDiff.after?.verdict || '-'}（{recheckDiff.after?.confidence ?? '-'}%）</div>
                      <div style={{ color: 'var(--wb-muted)', marginTop: 4 }}>{recheckDiff.after?.summary || '-'}</div>
                    </div>
                  </div>
                )}
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                <div className="ti-wb-section">
                  <div style={{ fontWeight: 700, marginBottom: 8 }}>📌 研判证据与缺口（闭世界引用）</div>
                  {(verified?.evidence || []).length > 0 ? (
                    <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>
                      {(verified?.evidence || []).map((ev, idx) => (
                        <li key={idx}>
                          <code>[{ev.ref}]</code> {ev.claim}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <div style={{ color: 'var(--wb-muted)' }}>暂无结构化证据条目</div>
                  )}
                  {(verified?.uncertainties || []).length > 0 && (
                    <div style={{ marginTop: 10 }}>
                      <div style={{ fontWeight: 600, color: '#d97706' }}>待核实证据缺口：</div>
                      <ul style={{ margin: '4px 0 0', paddingLeft: 18, lineHeight: 1.6 }}>
                        {(verified?.uncertainties || []).map((u, i) => (
                          <li key={i}>{u}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(verified?.recommended_actions || []).length > 0 && (
                    <div style={{ marginTop: 10 }}>
                      <div style={{ fontWeight: 600 }}>建议处置：</div>
                      <ul style={{ margin: '4px 0 0', paddingLeft: 18, lineHeight: 1.6 }}>
                        {(verified?.recommended_actions || []).map((a, i) => (
                          <li key={i}>{a}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>

                <div className="ti-wb-section">
                  <div style={{ fontWeight: 700, marginBottom: 8 }}>📚 MaxKB RAG 命中参考（[K*]）</div>
                  {ragHits.length > 0 ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      {ragHits.map((h) => (
                        <div key={h.ref} style={{ padding: 8, borderRadius: 6, background: 'var(--wb-subtle)' }}>
                          <div style={{ fontWeight: 600 }}>
                            <code>[{h.ref}]</code> {h.title}
                          </div>
                          <div style={{ fontSize: 11, color: 'var(--wb-muted)', marginTop: 2 }}>
                            知识库：{h.kb} · 相似度：{h.similarity}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div style={{ color: 'var(--wb-muted)' }}>本次未命中高于阈值的 MaxKB 知识库分段</div>
                  )}

                  <div style={{ fontWeight: 700, marginTop: 14, marginBottom: 6 }}>🧾 原始告警事实（[E*]）</div>
                  <div style={{ maxHeight: 180, overflowY: 'auto', fontSize: 12 }}>
                    {detail.facts.map((f) => (
                      <div key={f.ref} style={{ padding: '2px 0', borderBottom: '1px dashed var(--wb-border)' }}>
                        <code>[{f.ref}]</code> <strong>{f.field}</strong>: {f.value}
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className="ti-wb-section">
                <div style={{ fontWeight: 700, marginBottom: 8 }}>
                  🕒 人工反馈历史（共 {detail.feedback_history.length} 条）
                </div>
                {detail.feedback_history.length === 0 ? (
                  <div style={{ color: 'var(--wb-muted)' }}>该告警暂无人工反馈记录</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {detail.feedback_history.map((fb) => (
                      <div
                        key={fb.feedback_id}
                        style={{
                          padding: 8,
                          borderRadius: 6,
                          background: 'var(--wb-subtle)',
                          display: 'flex',
                          justifyContent: 'space-between',
                          gap: 10,
                        }}
                      >
                        <div>
                          <span className="ti-wb-pill" style={{ background: verdictStyle(fb.label).bg, color: verdictStyle(fb.label).color, marginRight: 8 }}>
                            {fb.label}
                          </span>
                          <span>{fb.reason}</span>
                          {fb.add_whitelist && <span style={{ marginLeft: 6, color: '#2563eb' }}>[已加白]</span>}
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--wb-muted)', whiteSpace: 'nowrap' }}>
                          {fb.operator_id} · {fb.created_at.slice(0, 19)}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>

      {/* Feishu Channel Configuration Drawer */}
      {showFeishuDrawer && (
        <div
          style={{
            position: 'absolute',
            top: 0,
            right: 0,
            bottom: 0,
            width: 420,
            background: 'var(--wb-card)',
            borderLeft: '1px solid var(--wb-border)',
            boxShadow: '-6px 0 24px rgba(0,0,0,0.12)',
            display: 'flex',
            flexDirection: 'column',
            zIndex: 20,
          }}
        >
          <div
            style={{
              padding: '14px 16px',
              borderBottom: '1px solid var(--wb-border)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 15 }}>📨 飞书推送通道设置</div>
            <button className="ti-wb-btn" onClick={() => setShowFeishuDrawer(false)}>
              关闭
            </button>
          </div>

          <div style={{ flex: 1, overflowY: 'auto', padding: 16, display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ padding: 10, borderRadius: 6, background: 'var(--wb-subtle)', fontSize: 12, lineHeight: 1.6 }}>
              飞书推送通道已保留并与平台界面联动：支持开启定时演练自动推卡，也可在右侧告警详情随时点击「推送到飞书」手动下发交互卡片。
            </div>

            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
              <input
                type="checkbox"
                checked={feishuEnabledDraft}
                onChange={(e) => setFeishuEnabledDraft(e.target.checked)}
              />
              开启定时任务自动推送飞书卡片（FEISHU_NOTIFY_ENABLED）
            </label>

            <div>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>接收目标类型</div>
              <select
                className="ti-wb-select"
                style={{ width: '100%' }}
                value={feishuReceiveTypeDraft}
                onChange={(e) => setFeishuReceiveTypeDraft(e.target.value)}
              >
                <option value="chat_id">飞书群聊 (chat_id)</option>
                <option value="open_id">值班人私聊 (open_id)</option>
              </select>
            </div>

            <div>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>接收目标 ID（FEISHU_RECEIVE_ID）</div>
              <input
                className="ti-wb-input"
                style={{ width: '100%' }}
                value={feishuReceiveIdDraft}
                onChange={(e) => setFeishuReceiveIdDraft(e.target.value)}
                placeholder="oc_xxx 或 ou_xxx"
              />
            </div>

            {feishuStatus?.chats && feishuStatus.chats.length > 0 && (
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>机器人所在飞书群（点击快捷填入）</div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {feishuStatus.chats.map((c) => (
                    <div
                      key={c.chat_id}
                      style={{
                        padding: 8,
                        borderRadius: 6,
                        border: '1px solid var(--wb-border)',
                        cursor: 'pointer',
                        background: feishuReceiveIdDraft === c.chat_id ? 'rgba(51,112,255,0.10)' : 'var(--wb-card)',
                      }}
                      onClick={() => {
                        setFeishuReceiveTypeDraft('chat_id');
                        setFeishuReceiveIdDraft(c.chat_id);
                      }}
                    >
                      <div style={{ fontWeight: 600 }}>{c.name || '(未命名群)'}</div>
                      <div style={{ fontSize: 11, color: 'var(--wb-muted)' }}>{c.chat_id}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {feishuStatus?.chats_error && (
              <div style={{ color: '#dc2626', fontSize: 12 }}>获取群列表提示：{feishuStatus.chats_error}</div>
            )}

            {summary?.source_weights && summary.source_weights.length > 0 && (
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>当前来源先验权重（L1）</div>
                {summary.source_weights.map((w, idx) => (
                  <div key={idx} style={{ fontSize: 12, padding: '4px 0', borderBottom: '1px dashed var(--wb-border)' }}>
                    {w.source} / {w.category}：TP={w.tp_count} · FP={w.fp_count} · 先验={w.prior_precision}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{ padding: 14, borderTop: '1px solid var(--wb-border)', display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button className="ti-wb-btn" onClick={() => setShowFeishuDrawer(false)}>
              取消
            </button>
            <button
              className="ti-wb-btn ti-wb-btn-feishu"
              disabled={savingFeishu}
              onClick={handleSaveFeishuConfig}
            >
              {savingFeishu ? '保存中...' : '保存飞书配置'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
