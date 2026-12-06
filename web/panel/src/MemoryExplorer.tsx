import { t } from './i18n';
import { locale } from './preferences';
import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  ActivationNode,
  Bridge,
  MemoryActivation,
  MemoryGraph,
  OpenDetail,
  PanelBridge,
} from './types';
import { deletedMemoryIds, MemorySourcePreview } from './MemorySourcePreview';
import { MemoryStructuredInspector, MemoryStructuredList } from './MemoryStructured';
import { withoutDeletedMemory, type StructuredSelection } from './memory-structured';
import { ActivationCanvas, type ActivationCanvasHandle } from './memory-activation/ActivationCanvas';
import { MemoryGraphCanvas, type MemoryGraphCanvasHandle } from './memory-activation/MemoryGraphCanvas';
import { isRescuedSupportNode, nodeStageSummary, parseActivationPayload } from './memory-activation/model';
import { buildActivationStages } from './memory-activation/timeline';

const nodeStyles: Record<string, { dotClass: string; label: string }> = {
  EVENT: { dotClass: 'is-event', get label() { return t('事件'); } },
  EPISODE: { dotClass: 'is-episode', get label() { return t('片段'); } },
  NARRATIVE: { dotClass: 'is-narrative', get label() { return t('叙事'); } },
  ENTITY: { dotClass: 'is-entity', get label() { return t('实体'); } },
  SESSION: { dotClass: 'is-session', get label() { return t('会话'); } },
};
const relations: Record<string, { label: string }> = {
  TEMPORAL: { get label() { return t('时间'); } },
  SEMANTIC: { get label() { return t('语义'); } },
  CAUSAL: { get label() { return t('因果'); } },
  ENTITY: { get label() { return t('实体'); } },
};
const subtypes: Record<string, string> = {
  get RELATED_TO() { return t('相关'); },
  get LEADS_TO() { return t('导致'); },
  get PRECEDES() { return t('先于'); },
  get SUCCEEDS() { return t('后于'); },
  get TEMPORALLY_CLOSE() { return t('时间接近'); },
};
const clean = (value: string) => value.replace(/\s+/g, ' ').trim();

export function mergeGraph(base: MemoryGraph, patch: MemoryGraph): MemoryGraph {
  const nodes = new Map(base.nodes.map((node) => [node.id, node])),
    edges = new Map(base.edges.map((edge) => [edge.id, edge]));
  patch.nodes.forEach((node) => nodes.set(node.id, node));
  patch.edges.forEach((edge) => edges.set(edge.id, edge));
  return {
    ...base,
    nodes: [...nodes.values()], edges: [...edges.values()],
    profile: patch.profile ?? base.profile,
    claims: patch.claims ?? base.claims,
    cards: patch.cards ?? base.cards,
  };
}

type ExplorerBridge = Bridge & { onEvent?: PanelBridge['onEvent'] };

export function MemoryExplorer({
  initial,
  bridge,
  query,
  show,
}: {
  initial: MemoryGraph;
  bridge: ExplorerBridge;
  query: string;
  show: OpenDetail;
}) {
  locale();
  const [graph, setGraph] = useState(initial),
    [selected, setSelected] = useState<string | null>(null),
    [mode, setMode] = useState<'graph' | 'list' | 'activation' | 'structured'>('graph');
  const [structuredSelected, setStructuredSelected] = useState<StructuredSelection | null>(null);
  const [sourceJump, setSourceJump] = useState<string | null>(null);
  const [enabled, setEnabled] = useState(new Set<string>()),
    [types, setTypes] = useState(new Set<string>()),
    [scope, setScope] = useState<'all' | 'neighbors'>('all');
  const [layout, setLayout] = useState<'force' | 'structure'>('force'),
    [expanding, setExpanding] = useState(false),
    [error, setError] = useState(''),
    [autoOrbit, setAutoOrbit] = useState(true),
    [inspectorOpen, setInspectorOpen] = useState(true);
  const [edgeLabels, setEdgeLabels] = useState(true);

  const [activation, setActivation] = useState<MemoryActivation | null>(null);
  const [unreadActivation, setUnreadActivation] = useState(false);
  const [activationSelectedId, setActivationSelectedId] = useState<string | null>(null);
  const [activationFilter, setActivationFilter] = useState<'all' | 'context' | 'support' | 'seeds'>('all');
  const [playNonce, setPlayNonce] = useState(0);
  const [scrubElapsedMs, setScrubElapsedMs] = useState<number | null>(null);
  const [paused, setPaused] = useState(false);
  const [stageIndex, setStageIndex] = useState(0);
  const [playbackFinished, setPlaybackFinished] = useState(false);

  const graphCanvasRef = useRef<MemoryGraphCanvasHandle>(null),
    activationCanvasRef = useRef<ActivationCanvasHandle>(null),
    request = useRef(0),
    alive = useRef(true),
    modeRef = useRef(mode),
    lastActivationIdRef = useRef('');
  modeRef.current = mode;

  const node = graph.nodes.find((row) => row.id === selected);
  const neighbors = graph.edges.filter((edge) => edge.source === selected || edge.target === selected);
  const relationshipTypes = [...new Set(graph.edges.map((edge) => edge.type))].sort();
  const availableTypes = [...new Set(graph.nodes.map((row) => row.type))].sort();

  useEffect(() => {
    setGraph(initial);
    setSelected(null);
    setSourceJump(null);
    setEnabled(new Set(initial.edges.map((edge) => edge.type)));
    setTypes(new Set(initial.nodes.map((row) => row.type)));
    setExpanding(false);
    request.current++;
  }, [initial]);

  useEffect(() => {
    const applyActivation = (raw: unknown, { markUnread }: { markUnread: boolean }) => {
      const parsed = parseActivationPayload(raw);
      if (!parsed || parsed.activation_id === lastActivationIdRef.current) return;
      lastActivationIdRef.current = parsed.activation_id;
      setActivation(parsed);
      setActivationSelectedId(null);
      setScrubElapsedMs(null);
      setPaused(false);
      setStageIndex(0);
      setPlaybackFinished(false);
      setPlayNonce((n) => n + 1);
      if (markUnread && modeRef.current !== 'activation') setUnreadActivation(true);
    };

    const stopEvents = bridge.onEvent?.((event) => {
      if (event.type === 'memory.activation' && event.activation) {
        applyActivation(event.activation, { markUnread: true });
      }
    });

    void bridge
      .request<unknown>('memory_activation')
      .then((latest) => {
        if (alive.current && latest) applyActivation(latest, { markUnread: false });
      })
      .catch(() => {
        // Older or mock bridges may not expose memory_activation.
      });

    return () => {
      stopEvents?.();
    };
  }, [bridge]);

  const visible = useMemo(() => {
    const allowed =
      scope === 'neighbors' && selected
        ? new Set([selected, ...neighbors.flatMap((edge) => [edge.source, edge.target])])
        : null;
    const needle = query.trim().toLowerCase();
    const nodes = graph.nodes.filter(
      (row) => (mode === 'graph' && row.id === sourceJump) || (
        types.has(row.type) &&
        (!allowed || allowed.has(row.id)) &&
        (!needle || `${row.content} ${row.type} ${row.id}`.toLowerCase().includes(needle))),
    );
    const ids = new Set(nodes.map((row) => row.id));
    return {
      nodes,
      edges: graph.edges.filter((edge) => enabled.has(edge.type) && ids.has(edge.source) && ids.has(edge.target)),
    };
  }, [graph, enabled, types, query, scope, selected, mode, sourceJump]);

  useEffect(() => {
    if (mode === 'graph' && sourceJump && visible.nodes.some(({ id }) => id === sourceJump)) {
      graphCanvasRef.current?.focusNode(sourceJump);
    }
  }, [mode, sourceJump, visible.nodes]);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      request.current++;
    };
  }, []);

  const activationStages = useMemo(() => (activation ? buildActivationStages(activation) : []), [activation]);
  const activeStage = activationStages[Math.min(stageIndex, Math.max(0, activationStages.length - 1))];
  const activationNodeMap = useMemo(
    () => new Map<string, ActivationNode>((activation?.nodes || []).map((item) => [item.id, item])),
    [activation],
  );
  const selectedActivationNode = activationSelectedId ? activationNodeMap.get(activationSelectedId) ?? null : null;
  const filteredActivationNodes = useMemo(() => {
    if (!activation) return [];
    const needle = query.trim().toLowerCase();
    return activation.nodes
      .filter((item) => {
        if (activationFilter === 'context' && !item.in_context) return false;
        if (activationFilter === 'support' && !item.in_support) return false;
        if (activationFilter === 'seeds' && !item.is_seed) return false;
        if (!needle) return true;
        return `${item.content} ${item.dia_id || ''} ${item.speaker || ''} ${item.id}`.toLowerCase().includes(needle);
      })
      .sort((a, b) => {
        const aRescued = isRescuedSupportNode(a) ? 0 : 1;
        const bRescued = isRescuedSupportNode(b) ? 0 : 1;
        if (aRescued !== bRescued) return aRescued - bRescued;
        return (a.graph_rank ?? 9999) - (b.graph_rank ?? 9999);
      });
  }, [activation, activationFilter, query]);

  const relationLabelsMap = useMemo(() => {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(relations)) out[k] = v.label;
    for (const [k, v] of Object.entries(subtypes)) out[k] = v;
    return out;
  }, []);

  const typeLabelsMap = useMemo(() => {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(nodeStyles)) out[k] = v.label;
    return out;
  }, []);

  async function loadNeighbors(id: string, onLoaded?: () => void) {
    const mine = ++request.current;
    setExpanding(true);
    setError('');
    try {
      const patch = (await bridge.request('memory_snapshot', {
        selected_id: id,
        node_limit: 100,
        edge_limit: 500,
      })) as MemoryGraph;
      if (alive.current && mine === request.current) {
        if (onLoaded && !patch.nodes.some((row) => row.id === id)) {
          setError(t('该来源节点已无法载入。'));
          return;
        }
        setGraph((current) => mergeGraph(current, patch));
        setEnabled((current) => new Set([...current, ...patch.edges.map((edge) => edge.type)]));
        setTypes((current) => new Set([...current, ...patch.nodes.map((row) => row.type)]));
        onLoaded?.();
      }
    } catch (reason) {
      if (alive.current && mine === request.current) setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      if (alive.current && mine === request.current) setExpanding(false);
    }
  }

  function toggle(set: Set<string>, value: string, update: (value: Set<string>) => void) {
    const next = new Set(set);
    next.has(value) ? next.delete(value) : next.add(value);
    update(next);
  }

  function selectGraphNode(id: string | null) {
    setSourceJump(null);
    setSelected(id);
    setError('');
    if (id) setInspectorOpen(true);
  }

  function jumpToSource(id: string) {
    const focus = () => {
      selectGraphNode(id);
      setScope('all');
      setAutoOrbit(false);
      setSourceJump(id);
      setMode('graph');
    };
    if (graph.nodes.some((row) => row.id === id)) focus();
    else void loadNeighbors(id, focus);
  }

  async function deleteNode(id: string) {
    setExpanding(true);
    setError('');
    ++request.current;
    try {
      const result = await bridge.request('delete_memory_node', { memory_id: id });
      if (!alive.current) return;
      const ids = deletedMemoryIds(result, id);
      setGraph((current) => withoutDeletedMemory(current, ids));
      selectGraphNode(null);
      setScope('all');
      const mine = ++request.current;
      try {
        const snapshot = await bridge.request<MemoryGraph>('memory_snapshot', { node_limit: 100, edge_limit: 500 });
        if (alive.current && mine === request.current) {
          setGraph((current) => ({
            ...mergeGraph(current, snapshot),
            statistics: snapshot.statistics,
          }));
        }
      } finally {
        if (alive.current && mine === request.current) setExpanding(false);
      }
    } catch (reason) {
      if (alive.current) {
        setError(reason instanceof Error ? reason.message : String(reason));
        setExpanding(false);
      }
    }
  }

  function replayActivation() {
    if (!activation) return;
    setScrubElapsedMs(null);
    setPaused(false);
    setStageIndex(0);
    setPlaybackFinished(false);
    setPlayNonce((n) => n + 1);
  }

  function jumpToStage(idx: number) {
    const stage = activationStages[idx];
    if (!stage) return;
    setPaused(true);
    setStageIndex(idx);
    setScrubElapsedMs(stage.startMs + stage.durationMs * 0.94);
    setPlaybackFinished(idx === activationStages.length - 1);
  }

  function togglePauseActivation() {
    if (playbackFinished) {
      replayActivation();
      return;
    }
    setScrubElapsedMs(null);
    setPaused((p) => !p);
  }

  function selectActivationNode(id: string | null, focus = false) {
    setActivationSelectedId(id);
    if (id) setInspectorOpen(true);
    if (id && focus) activationCanvasRef.current?.focusNode(id);
  }

  const rescuedCount = activation ? activation.nodes.filter(isRescuedSupportNode).length : 0;
  const isSpatial = mode === 'graph' || mode === 'activation';
  const structuredCount = (graph.profile?.fields.length ?? 0) + (graph.claims?.length ?? 0) + (graph.cards?.length ?? 0);

  const modeSwitcher = (
    <div className="explorer-heading">
      <div>
        <strong>{graph.statistics?.node_count ?? graph.nodes.length}</strong>
        <span>{t('个节点')}</span>
        <strong>{graph.statistics?.edge_count ?? graph.edges.length}</strong>
        <span>{t('条关系')}</span>
        <small>{t('当前载入 {0} 个节点 / {1} 条关系', graph.nodes.length, graph.edges.length)}</small>
      </div>
      <div className="segmented">
        <button aria-pressed={mode === 'graph'} onClick={() => setMode('graph')}>
          {t('关系图')}
        </button>
        <button aria-pressed={mode === 'list'} onClick={() => setMode('list')}>
          {t('列表')}
        </button>
        <button
          aria-pressed={mode === 'activation'}
          onClick={() => {
            setMode('activation');
            setUnreadActivation(false);
          }}
        >
          {t('检索激活')}
          {unreadActivation && mode !== 'activation' && <i className="activation-unread-dot" aria-label={t('有新检索')} />}
        </button>
        <button aria-pressed={mode === 'structured'} onClick={() => setMode('structured')}>
          {t('画像与事实')}
          {structuredCount > 0 && <span className="memory-structured-count">{structuredCount}</span>}
        </button>
      </div>
    </div>
  );

  const inspectorToggleBtn = (
    <button
      className="button memory-inspector-toggle"
      aria-pressed={inspectorOpen}
      onClick={() => setInspectorOpen((open) => !open)}
    >
      {inspectorOpen ? t('收起侧栏') : t('展开侧栏')}
    </button>
  );

  const activationInspector = (
    <section className="graph-inspector is-cosmic-glass">
      <header>
        <h2>{selectedActivationNode ? t('节点原话与流转') : t('本轮激活节点')}</h2>
        {selectedActivationNode && (
          <button className="text-button" onClick={() => selectActivationNode(null)}>
            {t('返回列表')}
          </button>
        )}
      </header>

      {selectedActivationNode && activation ? (
        <>
          <div className="activation-badges">
            {nodeStageSummary(selectedActivationNode, activation).map((badge) => {
              const tone =
                badge.includes('补全') || badge.includes('support') || badge.includes('Rescued')
                  ? 'is-support'
                  : badge.includes('起点') || badge.includes('Seed')
                    ? 'is-seed'
                    : badge.includes('进入 Top') || badge.includes('in Top') || badge.includes('最终上下文') || badge.includes('final context')
                      ? 'is-topk'
                      : '';
              return (
                <span key={badge} className={`badge ${tone}`}>
                  {badge}
                </span>
              );
            })}
          </div>
          <p className="inspector-content">{selectedActivationNode.content || t('没有文本内容')}</p>
          <dl className="node-fields">
            {selectedActivationNode.dia_id && (
              <div>
                <dt>{t('来源编号')}</dt>
                <dd>{selectedActivationNode.dia_id}</dd>
              </div>
            )}
            {selectedActivationNode.speaker && (
              <div>
                <dt>{t('说话人')}</dt>
                <dd>{selectedActivationNode.speaker}</dd>
              </div>
            )}
            <div>
              <dt>{t('图排序与得分')}</dt>
              <dd>
                {selectedActivationNode.graph_rank !== null
                  ? `#${selectedActivationNode.graph_rank} / ${activation.visited_ids.length}`
                  : t('未参与图排序（同会话原话补全）')}
                {selectedActivationNode.score !== null ? ` · ${selectedActivationNode.score.toFixed(4)}` : ''}
              </dd>
            </div>
            <div>
              <dt>{t('节点 ID')}</dt>
              <dd>{selectedActivationNode.id}</dd>
            </div>
            <div>
              <dt>{t('来源')}</dt>
              <dd>{selectedActivationNode.source || t('未记录')}</dd>
            </div>
            <div>
              <dt>{t('记录时间')}</dt>
              <dd>
                {selectedActivationNode.timestamp
                  ? new Date(selectedActivationNode.timestamp).toLocaleString(locale())
                  : t('未记录')}
              </dd>
            </div>
          </dl>

          {selectedActivationNode.path.length > 1 && (
            <>
              <h3>
                {t('实际经过通路')}
                <span>{t('{0} 跳', selectedActivationNode.path.length - 1)}</span>
              </h3>
              <div className="neighbor-list">
                {selectedActivationNode.path.map((stepId, idx) => {
                  const stepNode = activationNodeMap.get(stepId);
                  const edge =
                    idx > 0
                      ? activation.edges.find(
                          (e) => e.source === selectedActivationNode.path[idx - 1] && e.target === stepId,
                        )
                      : null;
                  return (
                    <button key={`${stepId}-${idx}`} onClick={() => selectActivationNode(stepId, true)}>
                      <span className="neighbor-relation">
                        {idx === 0 ? t('起点') : `→ ${t('第 {0} 跳', idx)} (${edge?.relation || 'link'})`}
                      </span>
                      <span>
                        {stepNode?.dia_id ? `[${stepNode.dia_id}] ` : ''}
                        {stepNode?.content || stepId}
                      </span>
                    </button>
                  );
                })}
              </div>
            </>
          )}

          <button
            className="text-button"
            onClick={(event) => show(selectedActivationNode, t('激活节点详情'), selectedActivationNode.id, event.currentTarget)}
          >
            {t('查看完整字段 →')}
          </button>
        </>
      ) : (
        <>
          <div className="activation-legend">
            <span>
              <i className="is-seed" />
              {t('起点')}
            </span>
            <span>
              <i className="is-hop" />
              {t('多跳经过')}
            </span>
            <span>
              <i className="is-topk" />
              {t('图选 Top K')}
            </span>
            <span>
              <i className="is-support" />
              {t('原话补全 / 补回')}
            </span>
            <span>
              <i className="is-dim" />
              {t('仅经过未入选')}
            </span>
          </div>

          {activation && (
            <>
              <div className="activation-node-filters">
                {(
                  [
                    ['all', t('全部 ({0})', activation.nodes.length)],
                    ['context', t('上下文 ({0})', activation.context_ids.length)],
                    ['support', t('补全 ({0})', activation.support_ids.length)],
                    ['seeds', t('起点 ({0})', activation.seed_ids.length)],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    aria-pressed={activationFilter === key}
                    onClick={() => setActivationFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="activation-node-list">
                {filteredActivationNodes.map((item) => {
                  const rescued = isRescuedSupportNode(item);
                  return (
                    <button
                      key={item.id}
                      className={`activation-node-item ${rescued ? 'is-rescued' : ''}`}
                      data-activation-node={item.id}
                      data-dia-id={item.dia_id || ''}
                      onClick={() => selectActivationNode(item.id, true)}
                    >
                      <div className="activation-node-item-head">
                        <strong>{item.dia_id || item.id.slice(0, 8)}</strong>
                        {item.graph_rank !== null && <span>#{item.graph_rank}</span>}
                        {rescued && <em>{t('原话补回')}</em>}
                        {!rescued && item.in_support && <em>{t('补全')}</em>}
                      </div>
                      <span>{clean(item.content || item.id)}</span>
                    </button>
                  );
                })}
              </div>
            </>
          )}
        </>
      )}
    </section>
  );

  const graphInspector = (
    <section className="graph-inspector is-cosmic-glass">
      <header>
        <h2>{node ? t('节点与关系') : t('探索记忆结构')}</h2>
        {node && (
          <button
            className="text-button"
            onClick={() => {
              selectGraphNode(null);
              setScope('all');
            }}
          >
            {t('清除')}
          </button>
        )}
      </header>
      {node ? (
        <>
          <span className="badge">{nodeStyles[node.type]?.label || node.type}</span>
          <p className="inspector-content">{node.content || t('没有文本内容')}</p>
          <dl className="node-fields">
            <div>
              <dt>{t('节点 ID')}</dt>
              <dd>{node.id}</dd>
            </div>
            <div>
              <dt>{t('来源')}</dt>
              <dd>{node.source || t('未记录')}</dd>
            </div>
            <div>
              <dt>{t('记录时间')}</dt>
              <dd>{node.timestamp ? new Date(node.timestamp).toLocaleString(locale()) : t('未记录')}</dd>
            </div>
          </dl>
          {typeof node.metadata?.evidence_id === 'string' && (
            <MemorySourcePreview key={node.id} memoryId={node.id} bridge={bridge} />
          )}
          <div className="node-actions">
            <button className="button" onClick={() => void loadNeighbors(node.id)} disabled={expanding}>
              {expanding ? t('正在载入…') : t('展开邻居')}
            </button>
            <button
              className="button"
              aria-pressed={scope === 'neighbors'}
              onClick={() => setScope(scope === 'neighbors' ? 'all' : 'neighbors')}
            >
              {scope === 'neighbors' ? t('查看全部') : t('只看邻居')}
            </button>
          </div>
          {error && (
            <p role="alert" className="console-warning">
              {error}
            </p>
          )}
          <h3>
            {t('已载入关系')}
            <span>{neighbors.length}</span>
          </h3>
          {neighbors.length ? (
            <div className="neighbor-list">
              {neighbors.map((edge) => {
                const id = edge.source === node.id ? edge.target : edge.source,
                  other = graph.nodes.find((row) => row.id === id);
                return (
                  <button
                    key={edge.id}
                    onClick={() => {
                      selectGraphNode(id);
                      graphCanvasRef.current?.focusNode(id);
                    }}
                  >
                    <span className="neighbor-relation">
                      {edge.source === node.id ? '→' : '←'} {relations[edge.type]?.label || edge.type} /{' '}
                      {subtypes[edge.subtype || ''] || edge.subtype || edge.type}
                    </span>
                    <span>{other?.content || id}</span>
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="metadata">{t('当前载入范围没有关联。展开邻居可查询此节点的直接关系。')}</p>
          )}
          <button
            className="text-button"
            onClick={(event) => show(node, t('记忆原始记录'), node.id, event.currentTarget)}
          >
            {t('查看完整字段 →')}
          </button>
          <button
            className="text-button danger"
            disabled={expanding}
            onClick={() => {
              if (
                !confirm(
                  t(
                    node.metadata?.evidence_id
                      ? '删除此画面经历、相关事实及来源图片？此操作无法撤销。'
                      : '删除此记忆节点及其关系？此操作无法撤销。',
                  ),
                )
              )
                return;
              void deleteNode(node.id);
            }}
          >
            {t('删除此记忆')}
          </button>
        </>
      ) : (
        <>
          <div className="inspector-placeholder">✦</div>
          <p>{t('点击星图中的节点，查看原话、来源与光束连接。')}</p>
          <p className="metadata">{t('也可以切换列表，用键盘选中节点。关系方向和类型来自记忆库的实际记录。')}</p>
          <div className="structure-key">
            {Object.entries(nodeStyles).map(([type, style]) => (
              <span key={type}>
                <i className={`node-dot ${style.dotClass}`} />
                {style.label}
                <small>{type}</small>
              </span>
            ))}
          </div>
        </>
      )}
    </section>
  );

  return (
    <div className={`memory-explorer ${isSpatial ? 'is-immersive' : 'is-list-mode'} ${mode === 'structured' ? 'is-structured-mode' : ''}`}>
      <div className={`explorer-grid ${isSpatial ? 'is-immersive' : ''}`}>
        <section className={`graph-surface ${isSpatial ? 'is-cosmic-stage' : 'is-cosmic-list'} ${mode === 'activation' ? 'activation-surface' : ''}`}>
          <div className={`${isSpatial ? 'memory-hud-top' : 'memory-list-top'} ${isSpatial && inspectorOpen ? 'with-inspector' : ''}`}>
            {modeSwitcher}
            {mode === 'graph' && (
              <div className="graph-toolbar">
                <div className="segmented">
                  <button aria-pressed={layout === 'force'} onClick={() => setLayout('force')}>
                    {t('星云力导')}
                  </button>
                  <button aria-pressed={layout === 'structure'} onClick={() => setLayout('structure')}>
                    {t('类型星层')}
                  </button>
                </div>
                <button className="button" onClick={() => graphCanvasRef.current?.resetView()}>
                  {t('居中')}
                </button>
                <button className="button" onClick={() => setAutoOrbit((v) => !v)} aria-pressed={autoOrbit}>
                  {autoOrbit ? t('停止漫游') : t('漫游')}
                </button>
                {inspectorToggleBtn}
              </div>
            )}
            {mode === 'activation' && (
              <div className="graph-toolbar activation-toolbar">
                <div className="activation-stage-bar" role="tablist" aria-label={t('检索阶段')}>
                  {activationStages.map((stage, idx) => (
                    <button
                      key={stage.id}
                      className={`activation-stage-pill ${idx === stageIndex ? 'is-active' : idx < stageIndex ? 'is-passed' : ''}`}
                      aria-selected={idx === stageIndex}
                      onClick={() => jumpToStage(idx)}
                    >
                      <span>{idx + 1}.</span> {stage.label}
                    </button>
                  ))}
                </div>
                <div className="activation-actions">
                  <button className="button" disabled={!activation} onClick={replayActivation}>
                    {t('重播最近一轮')}
                  </button>
                  <button className="button" disabled={!activation} aria-pressed={paused} onClick={togglePauseActivation}>
                    {playbackFinished ? t('再播') : paused ? t('继续') : t('暂停')}
                  </button>
                  <button className="button" disabled={!activation} onClick={() => activationCanvasRef.current?.resetView()}>
                    {t('重置视角')}
                  </button>
                  {inspectorToggleBtn}
                </div>
              </div>
            )}
          </div>

          {mode === 'graph' && (
            <MemoryGraphCanvas
              ref={graphCanvasRef}
              nodes={visible.nodes}
              edges={visible.edges}
              selectedId={selected}
              layout={layout}
              autoOrbit={autoOrbit}
              edgeLabels={edgeLabels}
              relationNames={relationLabelsMap}
              typeNames={typeLabelsMap}
              onSelect={selectGraphNode}
              onUserInteract={() => setAutoOrbit(false)}
            />
          )}

          {mode === 'list' && (
            <>
              <div className="graph-filters is-list-filters">
                {availableTypes.map((type) => (
                  <button key={type} aria-pressed={types.has(type)} onClick={() => toggle(types, type, setTypes)}>
                    <i className={`node-dot ${nodeStyles[type]?.dotClass || 'is-fallback'}`} />
                    {nodeStyles[type]?.label || type}
                  </button>
                ))}
                <span className="filter-divider" />
                {relationshipTypes.map((type) => (
                  <button
                    key={type}
                    data-relation={type}
                    aria-pressed={enabled.has(type)}
                    onClick={() => toggle(enabled, type, setEnabled)}
                  >
                    {relations[type]?.label || type}
                  </button>
                ))}
              </div>
              <div key="list" className="memory-node-list">
                {visible.nodes.map((row) => (
                  <button
                    className={`memory-node-row ${selected === row.id ? 'active' : ''}`}
                    key={row.id}
                    onClick={() => selectGraphNode(row.id)}
                  >
                    <span className="badge">{nodeStyles[row.type]?.label || row.type}</span>
                    <span>{row.content || row.id}</span>
                  </button>
                ))}
              </div>
            </>
          )}

          {mode === 'structured' && (
            <MemoryStructuredList graph={graph} query={query} selected={structuredSelected}
              onSelect={(selection) => {
                setError('');
                setStructuredSelected(selection);
              }} />
          )}

          {mode === 'activation' && (
            activation ? (
              activation.nodes.length > 0 ? (
                <ActivationCanvas
                  ref={activationCanvasRef}
                  activation={activation}
                  backgroundNodes={graph.nodes}
                  stages={activationStages}
                  selectedId={activationSelectedId}
                  playNonce={playNonce}
                  scrubElapsedMs={scrubElapsedMs}
                  paused={paused}
                  onSelect={(id) => selectActivationNode(id, false)}
                  onStageChange={(idx, finished) => {
                    setStageIndex(idx);
                    setPlaybackFinished(finished);
                  }}
                />
              ) : (
                <div className="activation-empty">
                  <p>{t('最近一次检索没有命中任何记忆节点。')}</p>
                  <small>{activation.query}</small>
                </div>
              )
            ) : (
              <div className="activation-empty">
                <strong>{t('等待下一次真实检索')}</strong>
                <p>{t('对话或记忆工具触发真实召回后，这里会自动点亮激活通路。')}</p>
              </div>
            )
          )}

          {(mode === 'graph' || mode === 'list') && !visible.nodes.length && (
            <div className="graph-no-results">
              {graph.nodes.length ? t('没有匹配的节点，试试调整筛选。') : t('记忆库还没有节点。')}
            </div>
          )}

          <div className={`${isSpatial ? 'memory-hud-bottom' : ''} ${inspectorOpen ? 'with-inspector' : ''}`}>
            {mode === 'graph' && (
              <div className="graph-filters">
                {availableTypes.map((type) => (
                  <button key={type} aria-pressed={types.has(type)} onClick={() => toggle(types, type, setTypes)}>
                    <i className={`node-dot ${nodeStyles[type]?.dotClass || 'is-fallback'}`} />
                    {nodeStyles[type]?.label || type}
                  </button>
                ))}
                <span className="filter-divider" />
                {relationshipTypes.map((type) => (
                  <button
                    key={type}
                    data-relation={type}
                    aria-pressed={enabled.has(type)}
                    onClick={() => toggle(enabled, type, setEnabled)}
                  >
                    {relations[type]?.label || type}
                  </button>
                ))}
                <span className="filter-divider" />
                <button aria-pressed={edgeLabels} onClick={() => setEdgeLabels(!edgeLabels)}>
                  {t('关系标签')}
                </button>
              </div>
            )}

            {mode === 'activation' && activation && (
              <div className="activation-explain">
                <div>
                  <strong>{activeStage?.label || t('检索激活')}</strong>
                  <span>{activeStage?.description || ''}</span>
                </div>
                <div className="activation-meta">
                  <span>{activation.mode === 'direct' ? t('直接检索') : t('深度检索')}</span>
                  <span>{t('{0} ms', Math.round(activation.latency_ms))}</span>
                  <span title={activation.query}>{activation.query || t('未记录查询')}</span>
                  <code>{activation.activation_id.slice(0, 14)}</code>
                </div>
              </div>
            )}

            {mode !== 'structured' && <div className="graph-footer">
              {mode === 'activation' ? (
                <>
                  <span>
                    {activation
                      ? t(
                          '起点 {0} · 经过边 {1} · 图选 {2} · 原话补全 {3}{4} · 最终上下文 {5}',
                          activation.seed_ids.length,
                          activation.edges.length,
                          activation.graph_selected_ids.length,
                          activation.support_ids.length,
                          rescuedCount > 0 ? t('（含补回 {0}）', rescuedCount) : '',
                          activation.context_ids.length,
                        )
                      : t('尚无检索记录')}
                  </span>
                  <span>{t('拖动旋转 · 滚轮缩放 · 点击节点看原话')}</span>
                </>
              ) : (
                <>
                  <span>{t('{0} 个可见节点 · {1} 条可见关系', visible.nodes.length, visible.edges.length)}</span>
                  <span>{t('拖拽旋转 · 滚轮缩放 · 双击聚焦 · 点击节点查看原话')}</span>
                </>
              )}
            </div>}
          </div>
        </section>

        {mode === 'structured' ? (
          <MemoryStructuredInspector graph={graph} selected={structuredSelected} loading={expanding}
            error={error} onClear={() => setStructuredSelected(null)} onSource={jumpToSource} show={show} />
        ) : (inspectorOpen || !isSpatial) && (mode === 'activation' ? activationInspector : graphInspector)}
      </div>
    </div>
  );
}
