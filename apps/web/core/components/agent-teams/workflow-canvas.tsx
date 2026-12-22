// Workflow canvas editor (docs/workflow-graph-editor-plan.md §4-§5), extracted from
// the admin page so it stays route-agnostic: the upcoming execution-visualization
// view (P3) reuses the same canvas in read-only form. Nodes/edges are edited on
// XYFlow and handed back via onSave as ONE graph document (whole-document
// replace, never partial patches). Validation mirrors the backend: node name +
// per-type required fields, no dangling edges, no cycles. position is view-only.
//
// Node types (§5): agent (autonomous LLM work), tool (deterministic MCP call,
// connection-resolved credentials), human_confirm (pauses the run for a person).

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "@plane/i18n";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  addEdge,
  useEdges,
  useEdgesState,
  useNodes,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
// 样式副作用导入（xyflow 画布基础样式）——lint 放行先例：CSS 副作用导入无需赋值。
// oxlint-disable-next-line import/no-unassigned-import
import "@xyflow/react/dist/style.css";
import type { WorkflowGraph, WorkflowGraphNode } from "@/services/agent-teams/workflow.service";
import type { DispatchPreviewResult } from "@/services/agent-teams/orchestration.service";

import { FormSelect } from "./form-select";
import { MemberMultiSelect } from "./member-multi-select";
import { AgentAssignmentFields } from "./agent-assignment-fields";
import { DispatchConfig, type DispatchValue } from "./dispatch-config";
import { branchCards, canCreateChildItem, parallelStepIds } from "./workflow-parallel";
import { dispatchForSave, findMissingFallbackPerson } from "./workflow-dispatch";
import { Button } from "@makeplane/propel/components/button";
import { Checkbox, CustomMenu, Input, TextArea } from "@/core/ui-compat";
// 控件统一（规范定案）：主表单文本框迁 propel Input（2xl=输入件 40px 档 +
// text-body-sm 覆盖回 13px），与 FormSelect/平台标准件同源；行内标签编辑器暂留 ui-compat（2026-12-06）
import { Input as PropelInput, InputGroup } from "@makeplane/propel/components/input";
import { MousePointerClick, Plus } from "lucide-react";
// 面板三层文字层级（2026-12-22 设计优化）：
// - 分区标题：13px 半粗主色，最强视觉权重
// - 字段 Label：12px 中等字重次要色，中等权重
// - 字段描述：11px 常规字重第三级色，最弱权重
const SECTION_TITLE_CLASS = "text-13 font-semibold text-primary";
const FIELD_LABEL_CLASS = "block text-12 font-medium text-secondary";
const FIELD_HINT_CLASS = "block text-11 font-normal leading-relaxed text-tertiary";

/** 节点的三个状态字段：进入 / 等待人工 / 失败。 */
const STATUS_FIELDS = [
  ["issueStateId", "agent_teams_canvas_enter_state"],
  ["waitingIssueStateId", "agent_teams_canvas_waiting_state"],
  ["failureIssueStateId", "agent_teams_canvas_failure_state"],
] as const;
/** 状态下拉框里「新建状态」这一项的值；不会与任何真实状态 ID 相同。 */
const NEW_STATE = "__new_state__";
type StatusField = (typeof STATUS_FIELDS)[number][0];

export const NODE_TYPES = ["agent", "tool", "human_confirm"] as const;
export type GraphNodeType = (typeof NODE_TYPES)[number];

// Options are label-first (industry pattern): the user writes display text and at
// most toggles "terminates the flow" — the semantic value is derived (label by
// default), never hand-edited. terminate maps to the reject path on resume.
type NodeOption = { label: string; value?: string; terminate?: boolean };

type NodeData = {
  name: string;
  prompt?: string;
  expertId?: string; // 整改一: bound employee — the node executes as that expert
  tool_name?: string;
  connection?: string;
  params?: string; // edited as JSON text, serialized on save
  message?: string;
  approverUserIds?: string[]; // human_confirm: any one candidate may answer
  freeText?: boolean; // human_confirm: free-text answer instead of approve/reject
  options?: NodeOption[]; // human_confirm: design-time choices (approve/reject default)
  [key: string]: unknown;
};
export type FlowNode = Node<NodeData, GraphNodeType>;

const NODE_WIDTH = 220;
const NODE_NEW_OFFSET = 180;

const NODE_TYPE_LABEL_KEYS: Record<string, string> = {
  agent: "agent_teams_node_type_agent",
  tool: "agent_teams_node_type_tool",
  human_confirm: "agent_teams_node_type_human_confirm",
};

const nodeTypeLabel = (t: ReturnType<typeof useTranslation>["t"], type: string) =>
  t(NODE_TYPE_LABEL_KEYS[type] ?? "agent_teams_node_type_unknown");

function nodeSummary(data: NodeData, boundMemberLabel: string): string {
  if (data.expertId) return data.prompt || boundMemberLabel;
  if (data.tool_name) return data.tool_name;
  if (data.message) return data.message;
  return data.prompt || "";
}

function normalizeOptions(raw: unknown): NodeOption[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((o): o is Record<string, unknown> => typeof o === "object" && o !== null)
    .map((o) => ({
      label: String(o.label ?? o.value ?? ""),
      value: String(o.value ?? o.label ?? ""),
      terminate: o.value === "reject" || o.terminate === true || o.terminal === true,
    }))
    .filter((o) => o.label);
}

// Editing view of the options list: empty rows kept (a just-added option has an
// empty label — normalizing them away made the add button look dead).
function editableOptions(raw: unknown): NodeOption[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((o): o is Record<string, unknown> => typeof o === "object" && o !== null)
    .map((o) => ({
      label: String(o.label ?? ""),
      value: o.value ? String(o.value) : undefined,
      terminate: o.value === "reject" || o.terminate === true || o.terminal === true,
    }));
}

// Live branch summary derived from the CURRENT canvas edges (not the saved
// payload) — the card shows branches the moment they are drawn (n8n/Dify
// pattern), empty labels fall back to localized branch placeholders.
function ConditionBranchLine({ nodeId }: { nodeId: string }) {
  const { t } = useTranslation();
  // Live edges/nodes via XYFlow hooks — branches appear as they are drawn,
  // before any save; empty labels show generated branch names.
  const edges = useEdges();
  const nodes = useNodes() as FlowNode[];
  const summary = branchSummary(nodeId, edges, nodes, t("agent_teams_canvas_branch_placeholder"));
  return (
    <p className="text-amber-600 mt-1 truncate text-11 leading-relaxed">
      {summary || t("agent_teams_canvas_pull_branch_hint")}
    </p>
  );
}

function branchSummary(nodeId: string, edges: Edge[], nodes: FlowNode[], placeholder: string): string {
  const out = edges.filter((e) => e.source === nodeId);
  if (out.length === 0) return "";
  return out
    .map((e, i) => {
      const label = ((e as Edge & { label?: string }).label || "").trim();
      const target = nodes.find((n) => n.id === e.target);
      return `${label || placeholder.replace("{index}", String(i + 1))}→${target?.data.name || "?"}`;
    })
    .join("  ");
}

// Type-coded accent (n8n/Dify pattern): one quiet color dot per node class so
// a populated canvas reads by shape of color before any label. Canvas-local
// coding — agent ink, tool neutral, confirm amber (needs a human).
const TYPE_ACCENTS: Record<string, string> = {
  agent: "#6366f1",
  tool: "#64748b",
  human_confirm: "#f59e0b",
};

// Which child work item each step belongs to (状态专项设计 §8.2): computed once per graph
// change and read by every node card, so cards never each recompute it.
const EMPTY_CARDS: BranchCardView = { regions: new Set(), starts: new Set(), names: new Map() };
const BranchCardsContext = createContext<BranchCardView>(EMPTY_CARDS);
type BranchCardView = {
  regions: Set<string>;
  starts: Set<string>;
  /** Step → name of the child work item it belongs to. */
  names: Map<string, string>;
};

function setsWorkItemStatus(data: Record<string, unknown>): boolean {
  return ["issueStateId", "waitingIssueStateId", "failureIssueStateId"].some((field) =>
    String(data[field] ?? "").trim()
  );
}

export function GraphNodeCard({ data, selected, type, id }: NodeProps<FlowNode>) {
  const { t } = useTranslation();
  const edges = useEdges();
  const cards = useContext(BranchCardsContext);
  const routed = edges.some((e) => e.source === id && e.data?.dispatch);
  const outgoingCount = edges.filter((edge) => edge.source === id).length;
  const incomingCount = edges.filter((edge) => edge.target === id).length;
  const accent = TYPE_ACCENTS[type] ?? "#64748b";
  const label = nodeTypeLabel(t, type);
  return (
    <div
      className={`w-[220px] rounded-lg border bg-layer-1 px-3.5 py-3 transition-all duration-150 ${
        selected
          ? "border-accent-strong shadow-[0_8px_24px_rgba(20,26,36,0.16)]"
          : "border-subtle shadow-[0_1px_2px_rgba(20,26,36,0.04)] hover:border-strong hover:shadow-[0_4px_14px_rgba(20,26,36,0.09)]"
      }`}
    >
      <Handle
        type="target"
        position={Position.Top}
        className="!bg-strong !h-[9px] !w-[9px] !border-2 !border-white shadow-[0_0_0_1px_rgba(20,26,36,0.08)]"
      />
      {/* Icon anchor (n8n pattern): the type-colored square alone carries the
          node class — no text type label, it only competed with the title. */}
      <div className="flex items-center gap-2.5">
        <span
          className="grid h-[20px] w-[20px] shrink-0 place-items-center rounded-sm text-[10px] font-semibold text-white"
          style={{ backgroundColor: accent }}
          title={label}
          aria-hidden
        >
          {label.slice(0, 1) || "N"}
        </span>
        <p className="min-w-0 flex-1 truncate text-13 font-medium text-primary">{data.name || "—"}</p>
      </div>
      <p className="mt-1.5 line-clamp-2 text-12 leading-relaxed text-secondary">
        {nodeSummary(data, t("agent_teams_canvas_bound_member")) || "—"}
      </p>
      {!routed && outgoingCount > 1 ? (
        <p className="mt-1 text-11 text-secondary">{t("agent_teams_canvas_parallel_out", { count: outgoingCount })}</p>
      ) : null}
      {incomingCount > 1 ? <p className="mt-1 text-11 text-secondary">{t("agent_teams_canvas_join_in")}</p> : null}
      {cards.starts.has(id) ? (
        <p className="mt-1 text-11 text-accent-primary">{t("agent_teams_canvas_child_badge")}</p>
      ) : cards.names.has(id) ? (
        <p className="mt-1 truncate text-11 text-secondary">
          {t("agent_teams_canvas_child_belongs", { name: cards.names.get(id) })}
        </p>
      ) : cards.regions.has(id) && setsWorkItemStatus(data) ? (
        // Sets the work item status inside a parallel branch but belongs to no child work
        // item: publishing is refused until it does.
        <p className="mt-1 text-11 text-danger-primary">{t("agent_teams_canvas_child_missing")}</p>
      ) : null}
      {routed ? <ConditionBranchLine nodeId={id} /> : null}
      <Handle
        type="source"
        position={Position.Bottom}
        className="!bg-strong !h-[9px] !w-[9px] !border-2 !border-white shadow-[0_0_0_1px_rgba(20,26,36,0.08)]"
      />
    </div>
  );
}

const nodeTypes = {
  agent: GraphNodeCard,
  tool: GraphNodeCard,
  human_confirm: GraphNodeCard,
};

export function graphToFlow(graph: WorkflowGraph | null | undefined): {
  nodes: FlowNode[];
  edges: Edge[];
} {
  return {
    nodes: (graph?.nodes ?? []).map((n) => {
      if (!(NODE_TYPES as readonly string[]).includes(n.type)) {
        throw new Error(`Unsupported workflow node type: ${n.type}`);
      }
      return {
        id: n.id,
        type: n.type,
        position: n.position ?? { x: 0, y: 0 },
        data: {
          ...n.data,
          params: n.data.params ? JSON.stringify(n.data.params, null, 2) : "",
          options: normalizeOptions(n.data.options),
          approverUserIds: Array.isArray(n.data.approverUserIds)
            ? n.data.approverUserIds.map(String)
            : typeof n.data.approverUserId === "string" && n.data.approverUserId
              ? [n.data.approverUserId]
              : [],
        },
      };
    }),
    edges: (graph?.edges ?? []).map((e) => ({
      id: e.id ?? `${e.source}-${e.target}`,
      source: e.source,
      target: e.target,
      data: { description: e.description, dispatch: e.dispatch },
      // Branch label rides on the edge (n8n/Dify pattern).
      label: e.label || undefined,
      labelStyle: { fill: "#d97706", fontSize: 10, fontWeight: 600 },
      labelBgStyle: { fill: "#fffbeb", stroke: "#fde68a", strokeWidth: 1 },
      labelBgPadding: [5, 2],
      labelBgBorderRadius: 5,
      markerEnd: { type: MarkerType.Arrow, color: "#94a3b8", width: 14, height: 14 },
      style: { stroke: "#cbd5e1", strokeWidth: 1.5 },
    })),
  };
}

function flowToGraphNodes(nodes: FlowNode[], edges: Edge[]): WorkflowGraphNode[] {
  // 子工作项只在并行分支上提供：步骤不再并行时，留在它上面的开关不保存。
  const { regions } = branchCards(nodes as unknown as Parameters<typeof branchCards>[0], edges as unknown as Edge[]);
  return nodes.map((n) => {
    const data: Record<string, unknown> = { name: (n.data.name || "").trim() };
    if (n.type === "agent") {
      data.prompt = (n.data.prompt || "").trim();
      if ((n.data.expertId || "").trim()) data.expertId = (n.data.expertId || "").trim();
    }
    if (n.type === "tool") {
      data.tool_name = (n.data.tool_name || "").trim();
      data.connection = (n.data.connection || "").trim() || undefined;
      const raw = (n.data.params || "").trim();
      if (raw) {
        try {
          data.params = JSON.parse(raw);
        } catch {
          data.params = raw; // backend/tool will surface the invalid JSON
        }
      }
    }
    if (n.type === "human_confirm") {
      data.message = (n.data.message || "").trim();
      data.approverUserIds = Array.from(new Set((n.data.approverUserIds ?? []).filter(Boolean)));
      if (n.data.freeText === true) data.freeText = true;
      const options = normalizeOptions(n.data.options);
      if (options.length > 0) {
        data.options = options
          .filter((o) => o.label.trim())
          .map((o) => ({
            label: o.label.trim(),
            value: o.terminate ? "reject" : (o.value || o.label).trim(),
            // 序列化键与审批消费端契约对齐（terminal）——历史写 terminate
            // 曾使所有选项终止性丢失（2026-11-05）
            terminal: o.terminate === true,
          }));
      }
    }
    for (const field of ["issueStateId", "waitingIssueStateId", "failureIssueStateId"] as const) {
      const value = String(n.data[field] ?? "").trim();
      if (value) data[field] = value;
    }
    // 由用户显式开启；工具节点的开关不展示，也不会带上。
    if (n.type !== "tool" && n.data.childIssue === true && regions.has(n.id)) data.childIssue = true;
    const actionName = String(n.data.actionName || "").trim();
    if (actionName) data.actionName = actionName;
    if (Array.isArray(n.data.actionRoles) && n.data.actionRoles.includes("admin")) data.actionRoles = ["admin"];
    return {
      id: n.id,
      type: n.type,
      position: n.position,
      data: data as WorkflowGraphNode["data"],
    };
  });
}

function nodeFieldMissing(node: FlowNode): boolean {
  if (!node.data.name.trim()) return true;
  // 成员收敛 §3.1（通用 Agent 取缔）：负责员工必选，工作要求为附加说明——
  // 现状员工留空执行必炸（worker no agent reference），收紧即修复。
  if (node.type === "agent") return !(node.data.expertId || "").trim();
  if (node.type === "tool") return !(node.data.tool_name || "").trim();
  if (node.type === "human_confirm") return !(node.data.message || "").trim();
  return false;
}

export function hasGraphCycle(nodes: WorkflowGraphNode[], edges: { source: string; target: string }[]): boolean {
  // DFS with coloring; edges referencing missing nodes are ignored (dropped on save).
  const ids = new Set(nodes.map((n) => n.id));
  const successors = new Map<string, string[]>();
  for (const n of nodes) successors.set(n.id, []);
  for (const e of edges) {
    if (ids.has(e.source) && ids.has(e.target)) successors.get(e.source)?.push(e.target);
  }
  const state = new Map<string, 1 | 2>(); // 1 = in stack, 2 = done
  const visit = (id: string): boolean => {
    const s = state.get(id);
    if (s === 1) return true;
    if (s === 2) return false;
    state.set(id, 1);
    for (const next of successors.get(id) ?? []) if (visit(next)) return true;
    state.set(id, 2);
    return false;
  };
  for (const n of nodes) if (visit(n.id)) return true;
  return false;
}

// Tool catalog entries for the tool-node dropdown (fetched by the page).
export type ToolCatalogEntry = {
  tool_name: string;
  description: string;
  connection_type?: string;
};

// Available connections (name + type) for the tool-node credential dropdown —
// filtered by the selected tool's declared connection_type when known.
export type ConnectionEntry = { name: string; type: string; status?: string };

// Published employees for the agent-node binding dropdown (整改一).
export type EmployeeEntry = { id: string; name: string; categoryName?: string };

// Tenant users offered as human_confirm approvers.
export type UserEntry = { id: string; name: string };
export type WorkflowStateEntry = { id: string; name: string };

export function WorkflowCanvasEditor({
  initialGraph,
  onSave,
  toolCatalog = [],
  connections = [],
  employees = [],
  users = [],
  states = [],
  onPreviewDispatch,
  onCreateState,
  headerLeft,
  headerRight,
}: {
  initialGraph: WorkflowGraph | null | undefined;
  onSave: (graph: WorkflowGraph) => Promise<void>;
  toolCatalog?: ToolCatalogEntry[];
  connections?: ConnectionEntry[];
  employees?: EmployeeEntry[];
  users?: UserEntry[];
  states?: WorkflowStateEntry[];
  /** 状态下拉框里的「新建状态」：建好返回新状态，取消返回 null。 */
  onCreateState?: (name: string) => Promise<{ id: string; name: string } | null>;
  /** 单行头部左区（返回/标题等）；缺省渲染添加节点菜单。 */
  onPreviewDispatch?: (nodeId: string, sample: string) => Promise<DispatchPreviewResult>;
  headerLeft?: React.ReactNode;
  /** 单行头部右区（发布/设置等），渲染在保存按钮左侧。 */
  headerRight?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(graphToFlow(initialGraph).nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(graphToFlow(initialGraph).edges);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const ADD_LABELS: Record<string, string> = {
    agent: t("agent_teams_canvas_add_agent"),
    tool: t("agent_teams_canvas_add_tool"),
    human_confirm: t("agent_teams_canvas_add_confirm"),
  };
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [routingSamples, setRoutingSamples] = useState<Record<string, string>>({});
  const [dispatchPreviews, setDispatchPreviews] = useState<Record<string, DispatchPreviewResult>>({});
  // 「新建状态」：正在为哪个状态字段建新状态，以及输入中的名称。
  const [newStateFor, setNewStateFor] = useState<StatusField | null>(null);
  const [newStateName, setNewStateName] = useState("");
  const [newStateBusy, setNewStateBusy] = useState(false);
  // The "new status" box takes focus when it opens, the way a dialog would (without autoFocus).
  const newStateBoxRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (newStateFor) newStateBoxRef.current?.querySelector("input")?.focus();
  }, [newStateFor]);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  useEffect(() => setDispatchPreviews({}), [nodes, edges]);

  // 子工作项只在并行分支上提供（状态专项设计 §8.2）：一个步骤刚成为并行分支的起点时，
  // 开关自动打开；用户手动改过就以用户为准。步骤不再并行时，开关跟着关掉——串行步骤没有子工作项。
  // 打开已有流程时不触发——只有这次编辑里新成为分支起点的步骤才套用默认值。
  const parallelIds = useMemo(
    () => parallelStepIds(edges as unknown as Parameters<typeof parallelStepIds>[0]),
    [edges]
  );
  const knownParallelRef = useRef<Set<string> | null>(null);
  if (knownParallelRef.current === null) knownParallelRef.current = parallelIds;
  useEffect(() => {
    const known = knownParallelRef.current ?? parallelIds;
    const entered = [...parallelIds].filter((id) => !known.has(id));
    const left = [...known].filter((id) => !parallelIds.has(id));
    knownParallelRef.current = parallelIds;
    if (entered.length === 0 && left.length === 0) return;
    setNodes((current) =>
      current.map((node) => {
        if (entered.includes(node.id) && canCreateChildItem(node.type) && node.data.childIssue === undefined) {
          const { childIssueAuto, ...data } = node.data;
          return { ...node, data: { ...data, childIssue: true, childIssueAuto: true } };
        }
        if (left.includes(node.id) && node.data.childIssue !== undefined) {
          const { childIssueAuto, childIssue, ...data } = node.data;
          return { ...node, data };
        }
        return node;
      })
    );
    // Runs on edge changes only: the default is a reaction to the flow's shape.
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- setNodes is stable
  }, [parallelIds]);

  const selectedNode = useMemo(() => nodes.find((n) => n.id === selectedId) ?? null, [nodes, selectedId]);
  // 哪些步骤属于哪张子工作项（§8.2）：节点卡片和右侧设置面板共用。
  const cardView = useMemo(() => {
    const cards = branchCards(
      nodes as unknown as Parameters<typeof branchCards>[0],
      edges as unknown as Parameters<typeof branchCards>[1]
    );
    const names = new Map<string, string>();
    for (const node of nodes) {
      const start = cards.owner.get(node.id);
      if (start && start !== node.id) names.set(node.id, nodes.find((item) => item.id === start)?.data.name || start);
    }
    return { regions: cards.regions, starts: cards.starts, names };
  }, [nodes, edges]);
  const selectedEdges = useMemo(() => edges.filter((e) => e.source === selectedId), [edges, selectedId]);
  const selectedDispatch = selectedEdges[0]?.data?.dispatch as DispatchValue | undefined;
  const updateSelectedDispatch = (dispatch?: DispatchValue) => {
    if (!selectedId) return;
    setEdges((current) =>
      current.map((edge) =>
        edge.source === selectedId
          ? {
              ...edge,
              label: dispatch ? edge.label : undefined,
              data: { ...edge.data, dispatch, description: dispatch ? edge.data?.description : undefined },
            }
          : edge
      )
    );
  };
  const [branchTargetToAdd, setBranchTargetToAdd] = useState("");
  const addSelectedBranch = () => {
    if (!selectedId || !branchTargetToAdd || !selectedDispatch) return;
    const edge: Edge = {
      id: `${selectedId}-${branchTargetToAdd}-${Date.now().toString(36)}`,
      source: selectedId,
      target: branchTargetToAdd,
      data: { dispatch: selectedDispatch },
      labelStyle: { fill: "#d97706", fontSize: 10, fontWeight: 600 },
      labelBgStyle: { fill: "#fffbeb", stroke: "#fde68a", strokeWidth: 1 },
      labelBgPadding: [5, 2],
      labelBgBorderRadius: 5,
      markerEnd: { type: MarkerType.Arrow, color: "#94a3b8", width: 14, height: 14 },
      style: { stroke: "#cbd5e1", strokeWidth: 1.5 },
    };
    setEdges((current) => [...current, edge]);
    setBranchTargetToAdd("");
  };
  const removeSelectedBranch = (edgeId: string) => setEdges((current) => current.filter((edge) => edge.id !== edgeId));
  const moveSelectedBranch = (edgeId: string, direction: -1 | 1) => {
    if (!selectedId) return;
    setEdges((current) => {
      const indices = current
        .map((edge, index) => (edge.source === selectedId ? index : -1))
        .filter((index) => index >= 0);
      const position = indices.findIndex((index) => current[index].id === edgeId);
      const swapPosition = position + direction;
      if (position < 0 || swapPosition < 0 || swapPosition >= indices.length) return current;
      const next = [...current];
      [next[indices[position]], next[indices[swapPosition]]] = [next[indices[swapPosition]], next[indices[position]]];
      return next;
    });
  };

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges((eds) =>
        addEdge(
          {
            ...connection,
            labelStyle: { fill: "#d97706", fontSize: 10, fontWeight: 600 },
            labelBgStyle: { fill: "#fffbeb", stroke: "#fde68a", strokeWidth: 1 },
            labelBgPadding: [5, 2],
            labelBgBorderRadius: 5,
            markerEnd: { type: MarkerType.Arrow, color: "#94a3b8", width: 14, height: 14 },
            style: { stroke: "#cbd5e1", strokeWidth: 1.5 },
          },
          eds
        )
      );
    },
    [setEdges]
  );

  const addNode = useCallback(
    (type: GraphNodeType) => {
      const id = `n_${Date.now().toString(36)}_${Math.floor(Math.random() * 1e4).toString(36)}`;
      const maxY = nodes.reduce((acc, n) => Math.max(acc, n.position.y), 0);
      setNodes((current) => [
        ...current,
        {
          id,
          type,
          position: {
            x: 120 + ((current.length % 3) - 1) * (NODE_WIDTH + 60),
            y: maxY + NODE_NEW_OFFSET,
          },
          data:
            type === "tool"
              ? { name: "", tool_name: toolCatalog[0]?.tool_name ?? "", connection: "", params: "" }
              : type === "human_confirm"
                ? { name: "", message: "", options: [] }
                : { name: "", prompt: "" },
        },
      ]);
      setSelectedId(id);
    },
    [nodes, setNodes, toolCatalog]
  );

  // 流程的第一步（没有任何连线指向它）才能由人从卡片上启动。
  const isEntry = selectedNode ? !edges.some((edge) => edge.target === selectedNode.id) : false;
  const createNewState = async () => {
    const field = newStateFor;
    const name = newStateName.trim();
    if (!field || !name || !onCreateState) return;
    setNewStateBusy(true);
    try {
      const created = await onCreateState(name);
      if (created) patchSelected({ [field]: created.id });
      setNewStateFor(null);
    } finally {
      setNewStateBusy(false);
    }
  };

  const patchSelected = (patch: Partial<NodeData>) => {
    if (!selectedId) return;
    setNodes((current) => current.map((n) => (n.id === selectedId ? { ...n, data: { ...n.data, ...patch } } : n)));
  };

  const deleteSelected = () => {
    if (!selectedId) return;
    setNodes((current) => current.filter((n) => n.id !== selectedId));
    setEdges((current) => current.filter((e) => e.source !== selectedId && e.target !== selectedId));
    setSelectedId(null);
  };

  const save = async () => {
    setError("");
    setMessage("");
    const missing = nodes.filter(nodeFieldMissing);
    if (missing.length > 0) {
      setSelectedId(missing[0].id);
      setError(t("agent_teams_canvas_empty_field_error"));
      return;
    }
    const routedSources = new Set(edges.filter((e) => e.data?.dispatch).map((e) => e.source));
    const invalidBranch = Array.from(routedSources).some((source) => {
      const names = edges.filter((e) => e.source === source).map((e) => String(e.label ?? "").trim());
      return names.length < 2 || names.some((name) => !name) || new Set(names).size !== names.length;
    });
    if (invalidBranch) {
      setError(t("agent_teams_canvas_branch_validation"));
      return;
    }
    // 系统判断必须有人兜底：数字员工、工具节点没有审批人可以沿用。
    // 人工确认节点不选即同审批人（未指定审批人时由团队真人成员处理）。
    const stepWithoutFallbackPerson = findMissingFallbackPerson(nodes, edges);
    if (stepWithoutFallbackPerson) {
      setSelectedId(stepWithoutFallbackPerson.id);
      setError(
        t("agent_teams_canvas_dispatch_fallback_person_required", {
          node: String(stepWithoutFallbackPerson.data.name ?? "").trim() || stepWithoutFallbackPerson.id,
        })
      );
      return;
    }
    const graphNodes = flowToGraphNodes(nodes, edges);
    const nodeIds = new Set(graphNodes.map((n) => n.id));
    const nodeTypeById = new Map(nodes.map((node) => [node.id, node.type]));
    const graph: WorkflowGraph = {
      version: 1,
      nodes: graphNodes,
      edges: edges
        .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target) && e.source !== e.target)
        .map((e) => ({
          id: e.id,
          source: e.source,
          target: e.target,
          description: typeof e.data?.description === "string" ? e.data.description.trim() || undefined : undefined,
          dispatch: dispatchForSave(e.data?.dispatch as DispatchValue | undefined, nodeTypeById.get(e.source)),
          label: String(e.label ?? "").trim() || undefined,
        })),
    };
    if (hasGraphCycle(graph.nodes, graph.edges)) {
      setError(t("agent_teams_canvas_cycle_error"));
      return;
    }
    setSaving(true);
    try {
      await onSave(graph);
      setMessage(t("agent_teams_canvas_saved_message"));
    } catch {
      setError(t("agent_teams_canvas_save_failed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      {/* Toolbar — ONE row, grouped (n8n pattern): add-node dropdown left,
          feedback + save right. The four per-type buttons crammed beside save
          read as noise; one quiet menu carries the catalog. */}
      <header className="flex items-center gap-2.5 border-b border-subtle px-4 py-2">
        {headerLeft}
        <CustomMenu
          customButton={
            <Button
              stretch="auto"
              variant="secondary"
              size="lg"
              icon={<Plus className="size-3.5" aria-hidden />}
              label={t("agent_teams_canvas_add_node")}
            />
          }
          placement="bottom-start"
          closeOnSelect
        >
          {/* 独立工具节点与节点连接配置暂不开放：工具统一在 Agent 定义中配置。
              后端 definition/运行时契约保留，画布不再形成第二套工具配置源。 */}
          {(["agent", "human_confirm"] as const).map((type) => (
            <CustomMenu.MenuItem key={type} onClick={() => addNode(type)} className="flex items-center gap-2.5">
              <span
                className="size-[7px] shrink-0 rounded-full"
                style={{ backgroundColor: TYPE_ACCENTS[type] }}
                aria-hidden
              />
              {ADD_LABELS[type]}
            </CustomMenu.MenuItem>
          ))}
        </CustomMenu>
        <span className="flex-1" />
        {error ? <span className="text-12 text-danger-primary">{error}</span> : null}
        {message ? <span className="text-emerald-600 text-12">{message}</span> : null}
        {headerRight}
        <Button
          stretch="auto"
          variant="primary"
          size="lg"
          onClick={() => void save()}
          loading={saving}
          label={saving ? t("agent_teams_canvas_saving") : t("agent_teams_canvas_save")}
        />
      </header>

      <div className="flex min-h-0 flex-1">
        {/* Canvas */}
        <div className="min-w-0 flex-1 bg-canvas">
          <BranchCardsContext.Provider value={cardView}>
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={(_, node) => setSelectedId(node.id)}
              onPaneClick={() => setSelectedId(null)}
              nodeTypes={nodeTypes}
              deleteKeyCode={["Backspace", "Delete"]}
              fitView
              fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
              minZoom={0.2}
              maxZoom={1.75}
              panOnScroll
              zoomOnScroll={false}
              selectionOnDrag
              panOnDrag={[1, 2]}
              snapToGrid
              snapGrid={[20, 20]}
              connectionRadius={32}
              defaultEdgeOptions={{ type: "smoothstep" }}
              proOptions={{ hideAttribution: true }}
            >
              <Background variant={BackgroundVariant.Dots} gap={20} color="#cbd5e1" />
              <Controls position="bottom-left" showInteractive={false} showFitView />
              <MiniMap
                position="bottom-right"
                pannable
                zoomable
                nodeColor="#cbd5e1"
                maskColor="rgba(250,250,251,0.75)"
              />
            </ReactFlow>
          </BranchCardsContext.Provider>
        </div>

        {/* Property panel */}
        <aside className="w-[340px] shrink-0 overflow-y-auto border-l border-subtle bg-surface-1">
          {selectedNode ? (
            <div className="flex min-h-full flex-col gap-5 p-4">
              <div className="flex items-center gap-2 border-b border-subtle pb-3">
                <span
                  className="grid size-5 shrink-0 place-items-center rounded-md text-[10px] font-semibold text-white"
                  style={{ backgroundColor: TYPE_ACCENTS[selectedNode.type] ?? "#64748b" }}
                  aria-hidden
                >
                  {nodeTypeLabel(t, selectedNode.type).slice(0, 1) || "N"}
                </span>
                <span className="text-13 font-medium text-primary">{nodeTypeLabel(t, selectedNode.type)}</span>
                <span className="text-12 text-tertiary">{t("agent_teams_canvas_node_panel_title")}</span>
              </div>
              <div className="grid gap-1.5">
                <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_name")}</span>
                <div className="[&_input]:text-body-sm-regular">
                  <InputGroup size="2xl">
                    <PropelInput
                      size="2xl"
                      value={selectedNode.data.name}
                      onChange={(e) => patchSelected({ name: e.target.value })}
                    />
                  </InputGroup>
                </div>
              </div>
              {selectedNode.type === "agent" ? (
                <AgentAssignmentFields data={selectedNode.data} employees={employees} onChange={patchSelected} />
              ) : null}
              {selectedNode.type === "tool" ? (
                <>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_tool_name")}</span>
                    {toolCatalog.length > 0 ? (
                      <span className="block">
                        <FormSelect
                          value={selectedNode.data.tool_name ?? ""}
                          placeholder={t("agent_teams_canvas_field_tool_name")}
                          options={toolCatalog.map((tool) => ({ id: tool.tool_name, name: tool.tool_name }))}
                          onChange={(v) => patchSelected({ tool_name: v })}
                        />
                      </span>
                    ) : (
                      <div className="[&_input]:text-body-sm-regular">
                        <InputGroup size="2xl">
                          <PropelInput
                            size="2xl"
                            value={selectedNode.data.tool_name ?? ""}
                            onChange={(e) => patchSelected({ tool_name: e.target.value })}
                            placeholder="demo_pm.login"
                          />
                        </InputGroup>
                      </div>
                    )}
                  </div>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_connection")}</span>
                    {(() => {
                      const toolType = toolCatalog.find(
                        (tool) => tool.tool_name === selectedNode.data.tool_name
                      )?.connection_type;
                      const options = toolType ? connections.filter((c) => c.type === toolType) : connections;
                      return options.length > 0 ? (
                        <span className="block">
                          <FormSelect
                            value={selectedNode.data.connection ?? ""}
                            placeholder={t("agent_teams_canvas_no_connection")}
                            options={options.map((c) => ({ id: c.name, name: `${c.name} (${c.type})` }))}
                            onChange={(v) => patchSelected({ connection: v })}
                          />
                        </span>
                      ) : (
                        <div className="[&_input]:text-body-sm-regular">
                          <InputGroup size="2xl">
                            <PropelInput
                              size="2xl"
                              value={selectedNode.data.connection ?? ""}
                              onChange={(e) => patchSelected({ connection: e.target.value })}
                              placeholder={t("agent_teams_canvas_connection_placeholder")}
                            />
                          </InputGroup>
                        </div>
                      );
                    })()}
                  </div>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_params")}</span>
                    <TextArea
                      mode="primary"
                      textAreaSize="sm"
                      className="font-mono font-normal w-full resize-y text-12"
                      rows={6}
                      value={selectedNode.data.params ?? ""}
                      onChange={(e) => patchSelected({ params: e.target.value })}
                      placeholder='{"severity": "P1"}'
                    />
                  </div>
                </>
              ) : null}
              {selectedNode.type === "human_confirm" ? (
                <>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_message")}</span>
                    <TextArea
                      mode="primary"
                      textAreaSize="sm"
                      className="font-normal w-full resize-y text-13"
                      rows={4}
                      value={selectedNode.data.message ?? ""}
                      onChange={(e) => patchSelected({ message: e.target.value })}
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_field_approver")}</span>
                    <MemberMultiSelect
                      users={users.map((u) => ({ id: u.id, name: u.name }))}
                      value={selectedNode.data.approverUserIds ?? []}
                      onChange={(ids) => patchSelected({ approverUserIds: ids })}
                      searchPlaceholder={t("agent_teams_canvas_approver_search")}
                      emptyLabel={t("agent_teams_canvas_approver_no_match")}
                    />
                    <span className={FIELD_HINT_CLASS}>· {t("agent_teams_canvas_approver_multiple_hint")}</span>
                    {users.length === 0 && t("agent_teams_canvas_field_approver_empty_hint") ? (
                      <span className={FIELD_HINT_CLASS}>· {t("agent_teams_canvas_field_approver_empty_hint")}</span>
                    ) : null}
                    {(() => {
                      const picked = selectedNode.data.approverUserIds ?? [];
                      const invalid = picked.filter((id) => users.length > 0 && !users.some((u) => u.id === id));
                      if (invalid.length > 0 && t("agent_teams_canvas_approver_out_of_roster"))
                        return (
                          <span className="text-11 text-danger-primary">
                            · {t("agent_teams_canvas_approver_out_of_roster")}
                          </span>
                        );
                      if (picked.length === 0 && t("agent_teams_canvas_approver_team_hint"))
                        return <span className={FIELD_HINT_CLASS}>· {t("agent_teams_canvas_approver_team_hint")}</span>;
                      return null;
                    })()}
                  </div>
                  <div className="flex items-center gap-2 text-12 text-secondary">
                    <Checkbox
                      checked={selectedNode.data.freeText === true}
                      onChange={(e) => patchSelected({ freeText: e.target.checked })}
                    />
                    {t("agent_teams_canvas_field_free_text")}
                  </div>
                  <div className="grid gap-2.5 rounded-md border-[0.5px] border-subtle-1 bg-layer-1 p-3.5">
                    <div className="grid gap-0.5">
                      <p className={SECTION_TITLE_CLASS}>{t("agent_teams_canvas_field_options")}</p>
                      <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_field_options_hint")}</p>
                    </div>
                    <div className="space-y-2">
                      {editableOptions(selectedNode.data.options).map((option, index, all) => (
                        // 选项为草稿行集合（可空 label、无稳定 id），key 用行号占位是
                        // 刻意选择：重排不发生（仅追加/删除尾行）。
                        // oxlint-disable-next-line react/no-array-index-key
                        <div key={index} className="flex items-center gap-2">
                          <Input
                            mode="primary"
                            value={option.label}
                            placeholder={t("agent_teams_canvas_option_label")}
                            onChange={(e) => {
                              const next = [...all];
                              next[index] = { ...option, label: e.target.value };
                              patchSelected({ options: next });
                            }}
                            className="w-full"
                            inputSize="sm"
                          />
                          <div
                            className="flex shrink-0 cursor-pointer items-center gap-1.5 text-12 text-secondary"
                            title={t("agent_teams_canvas_terminate_hint")}
                          >
                            <Checkbox
                              checked={option.terminate === true}
                              onChange={(e) => {
                                const next = [...all];
                                next[index] = { ...option, terminate: e.target.checked };
                                patchSelected({ options: next });
                              }}
                            />
                            {t("agent_teams_canvas_terminate")}
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              patchSelected({
                                options: all.filter((_, i) => i !== index),
                              })
                            }
                            className="shrink-0 rounded-sm border border-danger-strong px-2 py-1 text-12 text-danger-primary hover:bg-danger-subtle"
                          >
                            ×
                          </button>
                        </div>
                      ))}
                      <button
                        type="button"
                        onClick={() =>
                          patchSelected({
                            options: [...editableOptions(selectedNode.data.options), { label: "", value: "" }],
                          })
                        }
                        className="text-custom-primary-100 w-full rounded-md border border-dashed border-strong px-3 py-1.5 text-12 hover:border-accent-strong hover:bg-layer-2-hover"
                      >
                        + {t("agent_teams_canvas_add_option")}
                      </button>
                    </div>
                  </div>
                </>
              ) : null}
              <section
                className="grid gap-3 border-t border-subtle pt-3"
                aria-label={t("agent_teams_canvas_issue_status")}
              >
                <div className="grid gap-0.5">
                  <p className={SECTION_TITLE_CLASS}>{t("agent_teams_canvas_issue_status")}</p>
                  <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_issue_status_hint")}</p>
                </div>
                {/* 子工作项只在并行分支上提供（状态专项设计 §8.2）。 */}
                {selectedNode.type !== "tool" && cardView.regions.has(selectedNode.id) ? (
                  cardView.names.has(selectedNode.id) ? (
                    <div className="grid gap-1">
                      <p className={FIELD_HINT_CLASS}>
                        {t("agent_teams_canvas_child_belongs", { name: cardView.names.get(selectedNode.id) })}
                      </p>
                      <button
                        type="button"
                        onClick={() => patchSelected({ childIssue: true, childIssueAuto: false } as Partial<NodeData>)}
                        className="text-custom-primary-100 text-left text-12 underline-offset-2 hover:underline"
                      >
                        {t("agent_teams_canvas_child_start_here")}
                      </button>
                    </div>
                  ) : (
                    <div className="grid gap-1">
                      <div className="flex items-center gap-2 text-12 text-secondary">
                        <Checkbox
                          checked={selectedNode.data.childIssue === true}
                          onChange={(e) =>
                            patchSelected({ childIssue: e.target.checked, childIssueAuto: false } as Partial<NodeData>)
                          }
                        />
                        {t("agent_teams_canvas_create_child")}
                      </div>
                      {selectedNode.data.childIssue === true ? (
                        <p className={FIELD_HINT_CLASS}>
                          {selectedNode.data.childIssueAuto === true
                            ? `${t("agent_teams_canvas_child_auto_hint")} `
                            : ""}
                          {parallelIds.has(selectedNode.id)
                            ? t("agent_teams_canvas_child_branch_hint")
                            : t("agent_teams_canvas_child_hint")}
                        </p>
                      ) : setsWorkItemStatus(selectedNode.data) ? (
                        <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_child_missing")}</p>
                      ) : null}
                    </div>
                  )
                ) : null}
                {STATUS_FIELDS.map(([field, labelKey]) => (
                  <div className="grid gap-1.5" key={field}>
                    <span className={FIELD_LABEL_CLASS}>{t(labelKey)}</span>
                    <FormSelect
                      value={String(selectedNode.data[field] ?? "")}
                      placeholder={t(labelKey)}
                      options={[
                        { id: "", name: t("agent_teams_canvas_issue_status_inherit") },
                        // 放在状态列表前面：下拉是虚拟滚动的，放在末尾时条目多就根本不渲染出来。
                        ...(onCreateState ? [{ id: NEW_STATE, name: t("agent_teams_canvas_state_create") }] : []),
                        ...states.map((state) => ({ id: state.id, name: state.name })),
                      ]}
                      onChange={(value) => {
                        if (value === NEW_STATE) {
                          setNewStateName("");
                          setNewStateFor(field);
                          return;
                        }
                        setNewStateFor(null);
                        patchSelected({ [field]: value || undefined });
                      }}
                    />
                    {newStateFor === field && onCreateState ? (
                      <div className="grid gap-1.5" ref={newStateBoxRef}>
                        <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_state_create_hint")}</p>
                        <div className="flex items-center gap-2">
                          <div className="min-w-0 flex-1 [&_input]:text-body-sm-regular">
                            <InputGroup size="2xl">
                              <PropelInput
                                size="2xl"
                                value={newStateName}
                                placeholder={t("agent_teams_canvas_state_create")}
                                onChange={(e) => setNewStateName(e.target.value)}
                                onKeyDown={async (e) => {
                                  if (e.key === "Enter") await createNewState();
                                  if (e.key === "Escape") setNewStateFor(null);
                                }}
                              />
                            </InputGroup>
                          </div>
                          <Button
                            size="lg"
                            stretch="auto"
                            variant="primary"
                            label={t("add")}
                            onClick={() => void createNewState()}
                            disabled={newStateBusy}
                          />
                          <Button
                            size="lg"
                            stretch="auto"
                            variant="secondary"
                            label={t("cancel")}
                            onClick={() => setNewStateFor(null)}
                            disabled={newStateBusy}
                          />
                        </div>
                      </div>
                    ) : null}
                  </div>
                ))}
              </section>
              {/* 手动启动（状态专项设计 §10）：流程的第一步可以由人从卡片上启动，
                  这里给这个动作起名、限定谁可以启动。 */}
              {selectedNode.type !== "tool" ? (
                <section
                  className="grid gap-3 border-t border-subtle pt-3"
                  aria-label={t("agent_teams_canvas_action_section")}
                >
                  <p className={SECTION_TITLE_CLASS}>{t("agent_teams_canvas_action_section")}</p>
                  {!isEntry ? <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_action_skip_hint")}</p> : null}
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_action_name")}</span>
                    <div className="[&_input]:text-body-sm-regular">
                      <InputGroup size="2xl">
                        <PropelInput
                          size="2xl"
                          value={String(selectedNode.data.actionName ?? "")}
                          placeholder={t("agent_teams_canvas_action_name_hint")}
                          onChange={(e) => patchSelected({ actionName: e.target.value } as Partial<NodeData>)}
                        />
                      </InputGroup>
                    </div>
                  </div>
                  <div className="grid gap-1.5">
                    <span className={FIELD_LABEL_CLASS}>{t("agent_teams_canvas_action_roles")}</span>
                    <FormSelect
                      value={
                        (selectedNode.data.actionRoles as string[] | undefined)?.includes("admin") ? "admin" : "member"
                      }
                      placeholder={t("agent_teams_canvas_action_roles")}
                      options={[
                        { id: "member", name: t("agent_teams_canvas_action_roles_member") },
                        { id: "admin", name: t("agent_teams_canvas_action_roles_admin") },
                      ]}
                      onChange={(value) => patchSelected({ actionRoles: value === "admin" ? ["admin"] : undefined })}
                    />
                  </div>
                </section>
              ) : null}
              <section className="grid gap-3 border-t border-subtle pt-3" aria-labelledby="branch-settings-title">
                <div className="grid gap-0.5">
                  <p id="branch-settings-title" className={SECTION_TITLE_CLASS}>
                    {t("agent_teams_canvas_branch_settings")}
                  </p>
                  <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_branch_settings_hint")}</p>
                </div>
                <DispatchConfig
                  value={selectedDispatch}
                  employees={employees}
                  users={users}
                  humanStep={selectedNode.type === "human_confirm"}
                  hasApprovers={(selectedNode.data.approverUserIds ?? []).length > 0}
                  disabled={selectedEdges.length === 0}
                  onChange={updateSelectedDispatch}
                />
                {selectedDispatch ? (
                  <div className="mt-4 grid gap-4">
                    <div>
                      <p className={SECTION_TITLE_CLASS}>{t("agent_teams_canvas_field_branches")}</p>
                      <p className={FIELD_HINT_CLASS}>
                        {t(
                          selectedDispatch.byHuman
                            ? "agent_teams_canvas_dispatch_by_human_branches_hint"
                            : selectedDispatch
                              ? "agent_teams_canvas_dispatch_branches_hint"
                              : "agent_teams_canvas_field_branches_hint"
                        )}
                      </p>
                      <div className="mt-2 space-y-2">
                        {edges
                          .filter((e) => e.source === selectedNode.id)
                          .map((edge, branchIndex) => {
                            const target = nodes.find((n) => n.id === edge.target);
                            return (
                              <div key={edge.id} className="grid gap-2 rounded-md border border-subtle p-2.5">
                                <div className="grid gap-1.5">
                                  <Input
                                    mode="primary"
                                    aria-label={t("agent_teams_canvas_branch_name_required")}
                                    placeholder={
                                      selectedDispatch
                                        ? t("agent_teams_canvas_branch_name_placeholder")
                                        : t("agent_teams_canvas_branch_label_auto", {
                                            index: edges.filter((x) => x.source === selectedNode.id).indexOf(edge) + 1,
                                          })
                                    }
                                    value={String(edge.label ?? "")}
                                    onChange={(e) =>
                                      setEdges((current) =>
                                        current.map((x) =>
                                          x.id === edge.id ? ({ ...x, label: e.target.value } as Edge) : x
                                        )
                                      )
                                    }
                                    className="w-full"
                                    inputSize="sm"
                                  />
                                  <div className="flex items-center justify-between">
                                    <span className="text-12 text-tertiary">
                                      → {target?.data.name || target?.id.slice(0, 8) || "?"}
                                    </span>
                                    <div className="flex items-center gap-1">
                                      <button
                                        type="button"
                                        className="px-1 text-12"
                                        disabled={branchIndex === 0}
                                        aria-label={t("agent_teams_canvas_branch_move_up")}
                                        onClick={() => moveSelectedBranch(edge.id, -1)}
                                      >
                                        ↑
                                      </button>
                                      <button
                                        type="button"
                                        className="px-1 text-12"
                                        disabled={branchIndex === selectedEdges.length - 1}
                                        aria-label={t("agent_teams_canvas_branch_move_down")}
                                        onClick={() => moveSelectedBranch(edge.id, 1)}
                                      >
                                        ↓
                                      </button>
                                      <button
                                        type="button"
                                        className="px-1 text-12 text-danger-primary"
                                        aria-label={t("agent_teams_canvas_branch_delete")}
                                        onClick={() => removeSelectedBranch(edge.id)}
                                      >
                                        ×
                                      </button>
                                    </div>
                                  </div>
                                </div>
                                {selectedDispatch ? (
                                  <TextArea
                                    mode="primary"
                                    textAreaSize="sm"
                                    aria-label={t("agent_teams_canvas_branch_description")}
                                    placeholder={t("agent_teams_canvas_branch_description")}
                                    className="font-normal min-h-16 w-full resize-y text-12"
                                    value={String(edge.data?.description ?? "")}
                                    onChange={(e) =>
                                      setEdges((current) =>
                                        current.map((x) =>
                                          x.id === edge.id
                                            ? {
                                                ...x,
                                                data: { ...x.data, description: e.target.value },
                                              }
                                            : x
                                        )
                                      )
                                    }
                                  />
                                ) : null}
                              </div>
                            );
                          })}
                        {edges.filter((e) => e.source === selectedNode.id).length === 0 ? (
                          <p className="text-12 text-tertiary">{t("agent_teams_canvas_no_branches")}</p>
                        ) : null}
                      </div>
                      <div className="mt-2 flex items-center gap-2">
                        <FormSelect
                          value={branchTargetToAdd}
                          placeholder={t("agent_teams_canvas_branch_add_target")}
                          options={nodes
                            .filter(
                              (node) =>
                                node.id !== selectedNode.id && !selectedEdges.some((edge) => edge.target === node.id)
                            )
                            .map((node) => ({ id: node.id, name: node.data.name || node.id }))}
                          onChange={setBranchTargetToAdd}
                        />
                        <Button
                          stretch="auto"
                          variant="secondary"
                          size="sm"
                          disabled={!branchTargetToAdd}
                          label={t("agent_teams_canvas_branch_add")}
                          onClick={addSelectedBranch}
                        />
                      </div>
                      <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_branch_order_hint")}</p>
                      {/* 由审批人选下一步：没有系统判断，也就没有判断规则和预览。 */}
                      {selectedDispatch && !selectedDispatch.byHuman ? (
                        <section
                          className="mt-3 grid gap-2 rounded-md bg-layer-1 p-3"
                          aria-label={t("agent_teams_canvas_dispatch_preview")}
                        >
                          <p className={SECTION_TITLE_CLASS}>{t("agent_teams_canvas_dispatch_preview")}</p>
                          <p className="text-12 text-primary">
                            {t(
                              selectedDispatch.mode === "multiple"
                                ? "agent_teams_canvas_selection_multiple"
                                : "agent_teams_canvas_selection_single"
                            )}
                          </p>
                          {selectedDispatch.prompt?.trim() ? (
                            <p className="text-12 text-secondary">{selectedDispatch.prompt.trim()}</p>
                          ) : null}
                          <p className="text-12 text-secondary">{t("agent_teams_canvas_dispatch_inputs")}</p>
                          <TextArea
                            mode="primary"
                            textAreaSize="sm"
                            className="font-normal min-h-16 w-full resize-y text-12"
                            value={routingSamples[selectedNode.id] ?? ""}
                            onChange={(event) =>
                              setRoutingSamples((current) => ({
                                ...current,
                                [selectedNode.id]: event.target.value,
                              }))
                            }
                            placeholder={t("agent_teams_canvas_dispatch_sample")}
                            aria-label={t("agent_teams_canvas_dispatch_sample")}
                          />
                          {(routingSamples[selectedNode.id] ?? "").trim() ? (
                            <p className="rounded bg-layer-2 p-2 text-12 whitespace-pre-wrap text-secondary">
                              {(routingSamples[selectedNode.id] ?? "").trim()}
                            </p>
                          ) : null}
                          {onPreviewDispatch ? (
                            <div className="grid gap-2">
                              <Button
                                stretch="auto"
                                variant="secondary"
                                size="sm"
                                loading={previewLoading}
                                label={t("agent_teams_canvas_dispatch_check")}
                                onClick={() => {
                                  setPreviewError("");
                                  setPreviewLoading(true);
                                  void onPreviewDispatch(selectedNode.id, routingSamples[selectedNode.id] ?? "")
                                    .then((result) =>
                                      setDispatchPreviews((current) => ({ ...current, [selectedNode.id]: result }))
                                    )
                                    .catch(() => setPreviewError(t("agent_teams_canvas_dispatch_check_failed")))
                                    .finally(() => setPreviewLoading(false));
                                }}
                              />
                              {previewError ? <p className="text-12 text-danger-primary">{previewError}</p> : null}
                            </div>
                          ) : null}
                          {dispatchPreviews[selectedNode.id] ? (
                            <div className="grid gap-1 rounded border border-subtle p-2 text-12">
                              <p>
                                {t("agent_teams_canvas_dispatch_legal_output", {
                                  labels: dispatchPreviews[selectedNode.id].legalOutput.allowedLabels.join("、"),
                                })}
                              </p>
                              <p>
                                {t("agent_teams_canvas_dispatch_missing", {
                                  values: dispatchPreviews[selectedNode.id].missing.length
                                    ? dispatchPreviews[selectedNode.id].missing
                                        .map((value) => t(`agent_teams_canvas_dispatch_missing_${value}`))
                                        .join("、")
                                    : t("agent_teams_canvas_dispatch_missing_none"),
                                })}
                              </p>
                              {dispatchPreviews[selectedNode.id].files.map((file) => (
                                <p key={file.file_id ?? `${file.name}-${file.size}`}>
                                  {file.name} · {file.size ?? 0} B
                                </p>
                              ))}
                              <details>
                                <summary className="cursor-pointer">
                                  {t("agent_teams_canvas_dispatch_assembled")}
                                </summary>
                                <pre className="mt-2 max-h-60 overflow-auto text-11 whitespace-pre-wrap">
                                  {dispatchPreviews[selectedNode.id].prompt}
                                </pre>
                              </details>
                            </div>
                          ) : null}
                          <ul className="grid gap-1 text-12 text-secondary">
                            {selectedEdges.map((edge) => (
                              <li key={edge.id}>
                                <span className="font-medium text-primary">{String(edge.label ?? "") || "—"}</span>
                                {edge.data?.description ? <span> · {String(edge.data.description)}</span> : null}
                                <span> → {nodes.find((n) => n.id === edge.target)?.data.name || "—"}</span>
                              </li>
                            ))}
                          </ul>
                          <p className={FIELD_HINT_CLASS}>{t("agent_teams_canvas_dispatch_preview_hint")}</p>
                        </section>
                      ) : null}
                    </div>
                  </div>
                ) : null}
              </section>
              <span className="flex-1" />
              <div className="flex justify-end border-t border-subtle pt-3">
                <Button
                  stretch="auto"
                  variant="danger-outline"
                  size="lg"
                  onClick={deleteSelected}
                  label={t("agent_teams_canvas_delete_node")}
                />
              </div>
            </div>
          ) : (
            <div className="grid place-items-center p-4 pt-10">
              <MousePointerClick className="size-5 text-tertiary" aria-hidden />
              <p className="mt-3 max-w-[240px] text-center text-12 leading-relaxed text-tertiary">
                {t("agent_teams_canvas_select_node_hint")}
              </p>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
