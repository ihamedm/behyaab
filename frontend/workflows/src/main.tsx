import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChangeset,
  type Node,
  type NodeChangeset,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import "./editor.css";

type Lang = "fa" | "en";

type WorkflowNode = {
  id: string;
  type: string;
  label?: string;
  config: Record<string, unknown>;
  timeout_ms?: number;
  on_error?: string;
};

type WorkflowEdge = {
  id: string;
  source: string;
  source_port?: string;
  target: string;
  target_port?: string;
};

type WorkflowDefinition = {
  schema_version?: string;
  id?: string;
  workspace_id?: string;
  collection_id?: string;
  name: string;
  description: string;
  enabled: boolean;
  version?: number;
  entry?: string;
  limits?: Record<string, unknown>;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  ui?: {
    positions?: Record<string, { x: number; y: number }>;
    zoom?: number;
  };
  [key: string]: unknown;
};

type EditorData = {
  workflowId: string;
  definition: WorkflowDefinition;
  lang: Lang;
  canManage: boolean;
  hasDraft: boolean;
  endpoints: {
    validate: string;
    draft: string;
    publish: string;
    testRun: string;
  };
  versionsUrl: string;
  publishedVersion: number;
};

type Issue = { path: string; code: string; message: string };
type Status = { kind: "ok" | "error" | "info"; text: string } | null;
type TraceEntry = {
  node_id: string;
  type?: string;
  status: string;
  duration_ms?: number;
  error_code?: string | null;
  error_message?: string | null;
  output_bytes?: number;
  output_summary?: string | null;
};
type RunResult = {
  run_id?: string;
  workflow_version?: number;
  status: "ok" | "error";
  output: unknown;
  error?: { code?: string; message?: string; node_id?: string | null } | null;
  trace: TraceEntry[];
  elapsed_ms?: number;
};
type EditorNodeData = {
  node: WorkflowNode;
  lang: Lang;
  invalid: boolean;
  summary: string;
  runStatus?: string | null;
};
type FlowNode = Node<EditorNodeData, "workflow">;

const NODE_TYPE_ORDER = [
  "input",
  "rewrite",
  "search",
  "filter",
  "condition",
  "rerank",
  "generate",
  "http",
  "reply",
];

const NODE_LABELS: Record<Lang, Record<string, string>> = {
  fa: {
    input: "ورودی",
    rewrite: "بازنویسی پرس‌وجو",
    search: "جست‌وجو",
    filter: "فیلتر",
    condition: "شرط",
    rerank: "ریرَنک",
    generate: "تولید پاسخ",
    http: "درخواست HTTP",
    reply: "پاسخ نهایی",
  },
  en: {
    input: "Input",
    rewrite: "Rewrite query",
    search: "Search",
    filter: "Filter",
    condition: "Condition",
    rerank: "Rerank",
    generate: "Generate answer",
    http: "HTTP request",
    reply: "Final reply",
  },
};

const NODE_GLYPHS: Record<string, string> = {
  input: "⇥",
  rewrite: "⟳",
  search: "⌕",
  filter: "⏷",
  condition: "⑂",
  rerank: "↕",
  generate: "✦",
  http: "↗",
  reply: "▣",
};

const DEFAULT_CONFIG: Record<string, Record<string, unknown>> = {
  input: {},
  rewrite: { mode: "auto" },
  search: {
    mode: "hybrid",
    limit: 5,
    filters: {},
    rewrite: true,
    rerank: false,
  },
  filter: {
    conditions: [{ field: "external_id", op: "exists" }],
    match: "all",
    max_results: 10,
  },
  condition: {
    left: "{{ trigger.query }}",
    op: "not_empty",
  },
  rerank: { top_k: 5 },
  generate: { max_tokens: 320, temperature: 0, include_history: true },
  http: { method: "GET", url: "https://api.example.com", headers: {}, timeout_ms: 3000 },
  reply: { format: "auto" },
};

const STRINGS = {
  fa: {
    back: "بازگشت به گردش‌کارها",
    title: "ویرایشگر گردش‌کار",
    version: "نسخه",
    draft: "پیش‌نویس",
    readOnly: "فقط خواندنی",
    saveDraft: "ذخیرهٔ پیش‌نویس",
    publish: "انتشار",
    palette: "جعبهٔ گره‌ها",
    paletteHint: "گره را بکشید و روی بوم رها کنید یا کلیک کنید.",
    settings: "تنظیمات گردش‌کار",
    name: "نام گردش‌کار",
    description: "توضیح",
    enabled: "فعال",
    nodeConfig: "پیکربندی گره",
    nodeId: "شناسه",
    label: "برچسب",
    onError: "رفتار در خطا",
    onErrorFail: "توقف (fail)",
    onErrorContinue: "ادامه (continue)",
    onErrorSkip: "رد شدن (skip)",
    timeout: "مهلت (میلی‌ثانیه)",
    configJson: "پیکربندی (JSON)",
    deleteNode: "حذف گره",
    noNodeSelected: "برای ویرایش، یک گره را روی بوم انتخاب کنید.",
    validation: "اعتبارسنجی",
    validating: "در حال بررسی…",
    valid: "گردش‌کار معتبر است.",
    issues: "ایرادها",
    noIssues: "ایرادی یافت نشد.",
    configJsonError: "JSON معتبر نیست.",
    configObjectError: "پیکربندی باید یک شیء JSON باشد.",
    draftSaved: "پیش‌نویس ذخیره شد.",
    draftSavedInvalid: "پیش‌نویس ذخیره شد؛ ایرادهای اعتبارسنجی هنوز باقی است.",
    published: "نسخه {version} منتشر شد.",
    publishInvalid: "انتشار ممکن نشد؛ ابتدا ایرادهای اعتبارسنجی را برطرف کنید.",
    networkError: "ارتباط با سرور برقرار نشد.",
    saving: "در حال ذخیره…",
    publishing: "در حال انتشار…",
    hint: "برای اتصال، از دستگیرهٔ خروجی گره به دستگیرهٔ ورودی گره بعدی بکشید.",
    issueCount: "{count} ایراد",
    booleanHint: "true / false",
    nodes: "گره‌ها",
    versions: "نسخه‌ها و اجراها",
    testRun: "اجرای آزمایشی",
    testQuery: "پرس‌وجوی آزمایشی",
    testQueryPlaceholder: "مثلاً رگولاتور پنج ولت",
    run: "اجرا",
    running: "در حال اجرا…",
    testHint: "گردش‌کار فعلی با همین پرس‌وجو اجرا می‌شود و نسخه یا پیش‌نویس تغییر نمی‌کند.",
    runInvalid: "اجرا ممکن نشد؛ ابتدا ایرادهای اعتبارسنجی را برطرف کنید.",
    runOk: "اجرا موفق بود ({ms} میلی‌ثانیه).",
    runFailed: "اجرا با خطا تمام شد ({ms} میلی‌ثانیه).",
    runEmptyQuery: "پرس‌وجوی آزمایشی را وارد کنید.",
    trace: "رد گام‌به‌گام",
    output: "خروجی",
    noTrace: "گامی ثبت نشده است.",
  },
  en: {
    back: "Back to workflows",
    title: "Workflow editor",
    version: "Version",
    draft: "Draft",
    readOnly: "Read-only",
    saveDraft: "Save draft",
    publish: "Publish",
    palette: "Node palette",
    paletteHint: "Drag a node onto the canvas or click it.",
    settings: "Workflow settings",
    name: "Workflow name",
    description: "Description",
    enabled: "Enabled",
    nodeConfig: "Node configuration",
    nodeId: "ID",
    label: "Label",
    onError: "On error",
    onErrorFail: "Fail",
    onErrorContinue: "Continue",
    onErrorSkip: "Skip",
    timeout: "Timeout (ms)",
    configJson: "Config (JSON)",
    deleteNode: "Delete node",
    noNodeSelected: "Select a node on the canvas to edit it.",
    validation: "Validation",
    validating: "Checking…",
    valid: "Workflow is valid.",
    issues: "Issues",
    noIssues: "No issues found.",
    configJsonError: "Invalid JSON.",
    configObjectError: "Config must be a JSON object.",
    draftSaved: "Draft saved.",
    draftSavedInvalid: "Draft saved; validation issues remain.",
    published: "Version {version} published.",
    publishInvalid: "Publish failed; fix the validation issues first.",
    networkError: "Could not reach the server.",
    saving: "Saving…",
    publishing: "Publishing…",
    hint: "Connect nodes by dragging from an output handle to the next node's input handle.",
    issueCount: "{count} issues",
    booleanHint: "true / false",
    nodes: "Nodes",
    versions: "Versions & runs",
    testRun: "Test run",
    testQuery: "Test query",
    testQueryPlaceholder: "e.g. 5V regulator",
    run: "Run",
    running: "Running…",
    testHint: "Runs the current workflow with this query without changing versions or the draft.",
    runInvalid: "Test run failed; fix the validation issues first.",
    runOk: "Run succeeded ({ms} ms).",
    runFailed: "Run finished with an error ({ms} ms).",
    runEmptyQuery: "Enter a test query.",
    trace: "Per-node trace",
    output: "Output",
    noTrace: "No trace steps recorded.",
  },
} as const;

function fallbackPosition(index: number): { x: number; y: number } {
  return { x: 60 + (index % 4) * 235, y: 80 + Math.floor(index / 4) * 150 };
}

function normalizeDefinition(
  raw: WorkflowDefinition | Record<string, unknown>,
  fallbackName = "",
): WorkflowDefinition {
  const def = (raw && typeof raw === "object" ? raw : {}) as Record<
    string,
    unknown
  >;
  const nodes = Array.isArray(def.nodes)
    ? (def.nodes.filter((item) => item && typeof item === "object") as WorkflowNode[])
    : [];
  const edges = Array.isArray(def.edges)
    ? (def.edges.filter((item) => item && typeof item === "object") as WorkflowEdge[])
    : [];
  const limits =
    def.limits && typeof def.limits === "object"
      ? (def.limits as Record<string, unknown>)
      : { timeout_ms: 15000, max_steps: 16, max_results: 20 };
  const ui =
    def.ui && typeof def.ui === "object"
      ? (def.ui as WorkflowDefinition["ui"])
      : {};
  return {
    schema_version:
      typeof def.schema_version === "string" ? def.schema_version : "1.0",
    ...def,
    name: typeof def.name === "string" ? def.name : fallbackName,
    description: typeof def.description === "string" ? def.description : "",
    enabled: def.enabled !== false,
    limits,
    nodes,
    edges,
    ui,
  } as WorkflowDefinition;
}

function withDerivedPositions(def: WorkflowDefinition): WorkflowDefinition {
  const positions = { ...(def.ui?.positions ?? {}) };
  def.nodes.forEach((node, index) => {
    if (!positions[node.id]) positions[node.id] = fallbackPosition(index);
  });
  return { ...def, ui: { ...(def.ui ?? {}), positions } };
}

function summarize(type: string, config: Record<string, unknown>): string {
  switch (type) {
    case "rewrite":
      return `mode: ${String(config.mode ?? "auto")}`;
    case "search":
      return `mode: ${String(config.mode ?? "hybrid")} · limit: ${String(
        config.limit ?? 5,
      )}`;
    case "filter": {
      const conditions = Array.isArray(config.conditions)
        ? config.conditions.length
        : 0;
      return `${conditions} condition(s)`;
    }
    case "condition":
      return `${String(config.left ?? "")} ${String(config.op ?? "")}${
        config.right !== undefined ? ` ${String(config.right)}` : ""
      }`.slice(0, 38);
    case "rerank":
      return `top_k: ${String(config.top_k ?? 5)}`;
    case "generate":
      return `max_tokens: ${String(config.max_tokens ?? 320)}`;
    case "http":
      return `${String(config.method ?? "GET")} ${String(config.url ?? "")}`.slice(
        0,
        38,
      );
    case "reply":
      return `format: ${String(config.format ?? "auto")}`;
    default:
      return "";
  }
}

function WorkflowNodeView({ data, selected }: NodeProps<FlowNode>) {
  const { node, lang, invalid, summary, runStatus } = data;
  const labels = NODE_LABELS[lang];
  const isCondition = node.type === "condition";
  const showTarget = node.type !== "input";
  const showOut = node.type !== "reply";
  return (
    <div
      className={`wf-node${selected ? " wf-node-selected" : ""}${
        invalid ? " wf-node-invalid" : ""
      }${runStatus ? ` wf-node-run-${runStatus}` : ""}`}
      dir={lang === "fa" ? "rtl" : "ltr"}
    >
      {showTarget && (
        <Handle
          type="target"
          position={Position.Left}
          id="in"
          className="wf-handle"
        />
      )}
      <div className="wf-node-head">
        <span className="wf-node-glyph" aria-hidden="true">
          {NODE_GLYPHS[node.type] ?? "•"}
        </span>
        <span className="wf-node-type">{labels[node.type] ?? node.type}</span>
        {runStatus && (
          <span className={`wf-node-run-badge ltr wf-run-${runStatus}`}>
            {runStatus}
          </span>
        )}
        {invalid && (
          <span className="wf-node-error" title="validation">
            !
          </span>
        )}
      </div>
      <div className="wf-node-label">{node.label || node.id}</div>
      <div className="wf-node-id ltr">{node.id}</div>
      {summary && <div className="wf-node-summary ltr">{summary}</div>}
      {showOut && !isCondition && (
        <Handle
          type="source"
          position={Position.Right}
          id="out"
          className="wf-handle"
        />
      )}
      {isCondition && (
        <>
          <Handle
            type="source"
            position={Position.Right}
            id="true"
            className="wf-handle wf-handle-true"
            style={{ top: "38%" }}
          />
          <Handle
            type="source"
            position={Position.Right}
            id="false"
            className="wf-handle wf-handle-false"
            style={{ top: "72%" }}
          />
          <span className="wf-port-label wf-port-true ltr">true</span>
          <span className="wf-port-label wf-port-false ltr">false</span>
        </>
      )}
    </div>
  );
}

const nodeTypes = { workflow: WorkflowNodeView } as unknown as NodeTypes;

function nextNodeId(type: string, nodes: WorkflowNode[]): string {
  const base = `n_${type}`;
  const existing = new Set(nodes.map((node) => node.id));
  if (!existing.has(base)) return base;
  let index = 2;
  while (existing.has(`${base}_${index}`)) index += 1;
  return `${base}_${index}`;
}

function nextEdgeId(edge: Pick<WorkflowEdge, "source" | "source_port" | "target">, edges: WorkflowEdge[]): string {
  const base = `e_${edge.source}_${edge.source_port ?? "out"}_${edge.target}`;
  const existing = new Set(edges.map((item) => item.id));
  if (!existing.has(base)) return base;
  let index = 2;
  while (existing.has(`${base}_${index}`)) index += 1;
  return `${base}_${index}`;
}

function readEditorData(): EditorData {
  const element = document.getElementById("workflow-editor-data");
  if (!element?.textContent) throw new Error("workflow editor data missing");
  return JSON.parse(element.textContent) as EditorData;
}

function Editor({ initial }: { initial: EditorData }) {
  const lang = initial.lang;
  const S = STRINGS[lang];
  const canManage = initial.canManage;
  const { screenToFlowPosition } = useReactFlow();
  const [definition, setDefinition] = useState<WorkflowDefinition>(() =>
    withDerivedPositions(normalizeDefinition(initial.definition)),
  );
  const initialZoom = useMemo(() => {
    const value = Number(initial.definition.ui?.zoom);
    if (!Number.isFinite(value) || value <= 0) return undefined;
    return Math.min(1.8, Math.max(0.3, value));
  }, [initial.definition]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedEdgeIds, setSelectedEdgeIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [issues, setIssues] = useState<Issue[]>([]);
  const [validating, setValidating] = useState(true);
  const [validated, setValidated] = useState(false);
  const [status, setStatus] = useState<Status>(null);
  const [busy, setBusy] = useState<"draft" | "publish" | "run" | null>(null);
  const [hasDraft, setHasDraft] = useState(initial.hasDraft);
  const [publishedVersion, setPublishedVersion] = useState(
    initial.publishedVersion,
  );
  const [configText, setConfigText] = useState("{}");
  const [configError, setConfigError] = useState<string | null>(null);
  const [dragType, setDragType] = useState<string | null>(null);
  const [runQuery, setRunQuery] = useState("");
  const [runResult, setRunResult] = useState<RunResult | null>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  const zoomRef = useRef(initialZoom ?? 1);
  const validationSeq = useRef(0);

  const selectedNode =
    definition.nodes.find((node) => node.id === selectedId) ?? null;

  useEffect(() => {
    if (selectedNode) {
      setConfigText(JSON.stringify(selectedNode.config ?? {}, null, 2));
      setConfigError(null);
    }
  }, [selectedId]);

  useEffect(() => {
    setRunResult(null);
  }, [definition]);

  const thisStrings = S;
  useEffect(() => {
    const seq = (validationSeq.current += 1);
    setValidating(true);
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetch(initial.endpoints.validate, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ definition }),
        });
        const payload = await response.json().catch(() => ({}));
        if (seq !== validationSeq.current) return;
        if (response.ok && Array.isArray(payload.issues)) {
          setIssues(payload.issues as Issue[]);
          setValidated(true);
        } else {
          setStatus({
            kind: "error",
            text:
              typeof payload.detail === "string"
                ? payload.detail
                : S.networkError,
          });
        }
      } catch {
        if (seq === validationSeq.current) {
          setStatus({ kind: "error", text: S.networkError });
        }
      } finally {
        if (seq === validationSeq.current) setValidating(false);
      }
    }, 350);
    return () => window.clearTimeout(timer);
  }, [definition, initial.endpoints.validate, S]);

  const invalidNodeIds = useMemo(() => {
    const ids = new Set<string>();
    for (const issue of issues) {
      const indexed = /^nodes\[(\d+)\]/.exec(issue.path);
      if (indexed) {
        const node = definition.nodes[Number(indexed[1])];
        if (node) ids.add(node.id);
        continue;
      }
      const byId = /^nodes\.([A-Za-z][A-Za-z0-9_-]*)/.exec(issue.path);
      if (byId) ids.add(byId[1]);
    }
    return ids;
  }, [issues, definition.nodes]);

  const updatePositions = useCallback(
    (id: string, position: { x: number; y: number }) => {
      setDefinition((current) => ({
        ...current,
        ui: {
          ...(current.ui ?? {}),
          positions: {
            ...(current.ui?.positions ?? {}),
            [id]: { x: Math.round(position.x), y: Math.round(position.y) },
          },
        },
      }));
    },
    [],
  );

  const moveNode = useCallback(
    (id: string, position: { x: number; y: number }) => {
      updatePositions(id, position);
    },
    [updatePositions],
  );

  const updateNode = useCallback(
    (id: string, patch: Partial<WorkflowNode>) => {
      setDefinition((current) => ({
        ...current,
        nodes: current.nodes.map((node) =>
          node.id === id ? { ...node, ...patch } : node,
        ),
      }));
    },
    [],
  );

  const removeNode = useCallback((id: string) => {
    setDefinition((current) => ({
      ...current,
      nodes: current.nodes.filter((node) => node.id !== id),
      edges: current.edges.filter(
        (edge) => edge.source !== id && edge.target !== id,
      ),
    }));
    setSelectedId((current) => (current === id ? null : current));
  }, []);

  const addNode = useCallback(
    (type: string, position: { x: number; y: number }) => {
      if (!canManage || !NODE_TYPE_ORDER.includes(type)) return;
      setDefinition((current) => {
        const id = nextNodeId(type, current.nodes);
        const node: WorkflowNode = {
          id,
          type,
          label: NODE_LABELS[lang][type] ?? type,
          config: JSON.parse(
            JSON.stringify(DEFAULT_CONFIG[type] ?? {}),
          ) as Record<string, unknown>,
          on_error: "fail",
        };
        return {
          ...current,
          nodes: [...current.nodes, node],
          ui: {
            ...(current.ui ?? {}),
            positions: {
              ...(current.ui?.positions ?? {}),
              [id]: {
                x: Math.round(position.x),
                y: Math.round(position.y),
              },
            },
          },
        };
      });
    },
    [canManage, lang],
  );

  const onNodesChange = useCallback(
    (changes: NodeChangeset<FlowNode>) => {
      if (!canManage) return;
      for (const change of changes) {
        if (change.type === "position" && change.position) {
          moveNode(change.id, change.position);
        } else if (change.type === "remove") {
          removeNode(change.id);
        }
      }
    },
    [canManage, moveNode, removeNode],
  );

  const onEdgesChange = useCallback(
    (changes: EdgeChangeset<Edge>) => {
      if (!canManage) return;
      for (const change of changes) {
        if (change.type === "remove") {
          setDefinition((current) => ({
            ...current,
            edges: current.edges.filter((edge) => edge.id !== change.id),
          }));
          setSelectedEdgeIds((current) => {
            if (!current.has(change.id)) return current;
            const next = new Set(current);
            next.delete(change.id);
            return next;
          });
        } else if (change.type === "select") {
          setSelectedEdgeIds((current) => {
            const has = current.has(change.id);
            if (change.selected === has) return current;
            const next = new Set(current);
            if (change.selected) next.add(change.id);
            else next.delete(change.id);
            return next;
          });
        }
      }
    },
    [canManage],
  );

  const onConnect = useCallback(
    (connection: Connection) => {
      if (!canManage || !connection.source || !connection.target) return;
      setDefinition((current) => {
        const edge: WorkflowEdge = {
          id: "",
          source: connection.source!,
          source_port: connection.sourceHandle ?? "out",
          target: connection.target!,
          target_port: "in",
        };
        const duplicate = current.edges.some(
          (item) =>
            item.source === edge.source &&
            (item.source_port ?? "out") === edge.source_port &&
            item.target === edge.target,
        );
        if (duplicate) return current;
        edge.id = nextEdgeId(edge, current.edges);
        return { ...current, edges: [...current.edges, edge] };
      });
    },
    [canManage],
  );

  const runStatusByNode = useMemo(() => {
    const map = new Map<string, string>();
    for (const entry of runResult?.trace ?? []) {
      map.set(entry.node_id, entry.status);
    }
    return map;
  }, [runResult]);

  const flowNodes: FlowNode[] = useMemo(
    () =>
      definition.nodes.map((node, index) => {
        const position =
          definition.ui?.positions?.[node.id] ?? fallbackPosition(index);
        return {
          id: node.id,
          type: "workflow",
          position,
          selected: node.id === selectedId,
          data: {
            node,
            lang,
            invalid: invalidNodeIds.has(node.id),
            summary: summarize(node.type, node.config ?? {}),
            runStatus: runStatusByNode.get(node.id) ?? null,
          },
        };
      }),
    [
      definition.nodes,
      definition.ui?.positions,
      invalidNodeIds,
      lang,
      runStatusByNode,
      selectedId,
    ],
  );

  const nodeIdSet = useMemo(
    () => new Set(definition.nodes.map((node) => node.id)),
    [definition.nodes],
  );

  const flowEdges: Edge[] = useMemo(
    () =>
      definition.edges
        .filter(
          (edge) => nodeIdSet.has(edge.source) && nodeIdSet.has(edge.target),
        )
        .map((edge) => ({
          id: edge.id,
          source: edge.source,
          target: edge.target,
          sourceHandle: edge.source_port ?? "out",
          targetHandle: edge.target_port ?? "in",
          selected: selectedEdgeIds.has(edge.id),
          markerEnd: { type: MarkerType.ArrowClosed },
        })),
    [definition.edges, nodeIdSet, selectedEdgeIds],
  );

  const onDrop = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      if (!canManage) return;
      const type =
        event.dataTransfer.getData("application/x-behyaab-node") || dragType;
      setDragType(null);
      if (!type) return;
      const position = screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      addNode(type, { x: position.x - 100, y: position.y - 40 });
    },
    [addNode, canManage, dragType, screenToFlowPosition],
  );

  const addAtCenter = useCallback(
    (type: string) => {
      if (!canManage) return;
      const rect = canvasRef.current?.getBoundingClientRect();
      if (rect) {
        const position = screenToFlowPosition({
          x: rect.left + rect.width / 2,
          y: rect.top + rect.height / 2,
        });
        addNode(type, {
          x: position.x - 100 + definition.nodes.length * 14,
          y: position.y - 40 + definition.nodes.length * 10,
        });
      } else {
        addNode(type, fallbackPosition(definition.nodes.length));
      }
    },
    [addNode, canManage, definition.nodes.length, screenToFlowPosition],
  );

  const send = useCallback(
    async (action: "draft" | "publish") => {
      if (!canManage || busy || configError) return;
      setBusy(action);
      setStatus({
        kind: "info",
        text: action === "draft" ? thisStrings.saving : thisStrings.publishing,
      });
      const def = withDerivedPositions(definition);
      def.ui = { ...(def.ui ?? {}), zoom: zoomRef.current };
      try {
        const response = await fetch(initial.endpoints[action], {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ definition: def }),
        });
        const payload = await response.json().catch(() => ({}));
        if (Array.isArray(payload.issues)) {
          setIssues(payload.issues as Issue[]);
          setValidated(true);
        }
        if (!response.ok) {
          setStatus({
            kind: "error",
            text:
              Array.isArray(payload.issues) && payload.issues.length
                ? thisStrings.publishInvalid
                : typeof payload.detail === "string"
                  ? payload.detail
                  : thisStrings.networkError,
          });
        } else if (action === "draft") {
          setValidated(true);
          setHasDraft(true);
          setStatus({
            kind: "ok",
            text: payload.valid
              ? thisStrings.draftSaved
              : thisStrings.draftSavedInvalid,
          });
        } else {
          const published = payload.definition
            ? normalizeDefinition(payload.definition)
            : null;
          if (published) {
            const savedZoom = Number(published.ui?.zoom);
            if (Number.isFinite(savedZoom) && savedZoom > 0) {
              zoomRef.current = savedZoom;
            }
            setDefinition(withDerivedPositions(published));
          }
          setValidated(true);
          setPublishedVersion(Number(payload.version ?? publishedVersion + 1));
          setHasDraft(false);
          setStatus({
            kind: "ok",
            text: thisStrings.published.replace(
              "{version}",
              String(payload.version ?? publishedVersion + 1),
            ),
          });
        }
      } catch {
        setStatus({ kind: "error", text: thisStrings.networkError });
      } finally {
        setBusy(null);
      }
    },
    [
      busy,
      canManage,
      configError,
      definition,
      initial.endpoints,
      publishedVersion,
      thisStrings,
    ],
  );

  const runTest = useCallback(async () => {
    if (!canManage || busy || configError) return;
    const query = runQuery.trim();
    if (!query) {
      setStatus({ kind: "error", text: thisStrings.runEmptyQuery });
      return;
    }
    setBusy("run");
    setStatus({ kind: "info", text: thisStrings.running });
    const def = withDerivedPositions(definition);
    def.ui = { ...(def.ui ?? {}), zoom: zoomRef.current };
    try {
      const response = await fetch(initial.endpoints.testRun, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ definition: def, trigger: { query } }),
      });
      const payload = await response.json().catch(() => ({}));
      if (Array.isArray(payload.issues)) {
        setIssues(payload.issues as Issue[]);
        setValidated(true);
      }
      if (!response.ok) {
        setStatus({
          kind: "error",
          text:
            Array.isArray(payload.issues) && payload.issues.length
              ? thisStrings.runInvalid
              : typeof payload.detail === "string"
                ? payload.detail
                : thisStrings.networkError,
        });
        setRunResult(null);
        return;
      }
      const result = payload as RunResult;
      setRunResult(result);
      const ms = Math.round(Number(result.elapsed_ms ?? 0));
      setStatus({
        kind: result.status === "ok" ? "ok" : "error",
        text: (result.status === "ok"
          ? thisStrings.runOk
          : thisStrings.runFailed
        ).replace("{ms}", String(ms)),
      });
    } catch {
      setStatus({ kind: "error", text: thisStrings.networkError });
    } finally {
      setBusy(null);
    }
  }, [
    busy,
    canManage,
    configError,
    definition,
    initial.endpoints.testRun,
    runQuery,
    thisStrings,
  ]);

  const selectFromIssue = useCallback(
    (issue: Issue) => {
      const indexed = /^nodes\[(\d+)\]/.exec(issue.path);
      if (indexed) {
        const node = definition.nodes[Number(indexed[1])];
        if (node) setSelectedId(node.id);
        return;
      }
      const byId = /^nodes\.([A-Za-z][A-Za-z0-9_-]*)/.exec(issue.path);
      if (byId && definition.nodes.some((node) => node.id === byId[1])) {
        setSelectedId(byId[1]);
      }
    },
    [definition.nodes],
  );

  const onConfigChange = (value: string) => {
    setConfigText(value);
    try {
      const parsed = JSON.parse(value);
      if (
        !parsed ||
        typeof parsed !== "object" ||
        Array.isArray(parsed)
      ) {
        setConfigError(thisStrings.configObjectError);
        return;
      }
      setConfigError(null);
      if (selectedNode) updateNode(selectedNode.id, { config: parsed });
    } catch {
      setConfigError(thisStrings.configJsonError);
    }
  };

  const hasIssues = issues.length > 0;
  const controlsDisabled = !canManage || busy !== null;
  const saveDisabled = controlsDisabled || Boolean(configError);

  return (
    <div className="wf-root" dir={lang === "fa" ? "rtl" : "ltr"}>
      <div className="wf-toolbar">
        <a className="wf-back" href="/dashboard/workflows">
          ← {S.back}
        </a>
        <div className="wf-toolbar-title">
          <h1>{definition.name || S.title}</h1>
          <span className="badge badge-info num">
            {S.version} v{publishedVersion}
          </span>
          {hasDraft && <span className="badge badge-wait">{S.draft}</span>}
          {!canManage && (
            <span className="badge badge-blocked">{S.readOnly}</span>
          )}
        </div>
        <div className="wf-toolbar-actions">
          <a
            className="btn btn-secondary btn-sm wf-btn"
            href={initial.versionsUrl}
          >
            {S.versions}
          </a>
          {canManage && (
            <>
              <button
                type="button"
                className="btn btn-secondary btn-sm wf-btn"
                disabled={saveDisabled}
                onClick={() => void send("draft")}
              >
                {S.saveDraft}
              </button>
              <button
                type="button"
                className="btn btn-primary btn-sm wf-btn"
                disabled={saveDisabled}
                onClick={() => void send("publish")}
              >
                {S.publish}
              </button>
            </>
          )}
        </div>
      </div>
      {status && (
        <div
          className={
            status.kind === "ok"
              ? "success"
              : status.kind === "error"
                ? "error"
                : "wf-info"
          }
          role="status"
          aria-live="polite"
        >
          {status.text}
        </div>
      )}
      <div className="wf-shell">
        <aside className="card card-pad wf-palette" aria-label={S.palette}>
          <h2>{S.palette}</h2>
          <p className="small">{S.paletteHint}</p>
          <div className="wf-palette-list">
            {NODE_TYPE_ORDER.map((type) => (
              <div
                key={type}
                className={`wf-palette-item${canManage ? "" : " wf-disabled"}`}
                draggable={canManage}
                role="button"
                tabIndex={canManage ? 0 : -1}
                aria-disabled={!canManage}
                onDragStart={(event) => {
                  if (!canManage) return;
                  event.dataTransfer.setData(
                    "application/x-behyaab-node",
                    type,
                  );
                  event.dataTransfer.effectAllowed = "move";
                  setDragType(type);
                }}
                onDragEnd={() => setDragType(null)}
                onClick={() => addAtCenter(type)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    addAtCenter(type);
                  }
                }}
              >
                <span className="wf-palette-glyph" aria-hidden="true">
                  {NODE_GLYPHS[type]}
                </span>
                <span>{NODE_LABELS[lang][type]}</span>
                <span className="wf-palette-code ltr">{type}</span>
              </div>
            ))}
          </div>
        </aside>

        <section
          className="wf-canvas"
          ref={canvasRef}
          aria-label={S.title}
          dir="ltr"
          onDragOver={(event) => {
            event.preventDefault();
            event.dataTransfer.dropEffect = canManage ? "move" : "none";
          }}
          onDrop={onDrop}
        >
          <ReactFlow<FlowNode, Edge>
            nodes={flowNodes}
            edges={flowEdges}
            nodeTypes={nodeTypes}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodeClick={(_, node) => {
              setSelectedId(node.id);
              setSelectedEdgeIds(new Set());
            }}
            onEdgeClick={(_, edge) => {
              setSelectedId(null);
              setSelectedEdgeIds(new Set([edge.id]));
            }}
            onPaneClick={() => {
              setSelectedId(null);
              setSelectedEdgeIds(new Set());
            }}
            onMoveEnd={(_event, viewport) => {
              zoomRef.current = Math.round(viewport.zoom * 100) / 100;
            }}
            nodesDraggable={canManage}
            nodesConnectable={canManage}
            edgesReconnectable={canManage}
            elementsSelectable
            deleteKeyCode={canManage ? ["Backspace", "Delete"] : null}
            fitView={initialZoom === undefined}
            defaultViewport={
              initialZoom === undefined
                ? undefined
                : { x: 0, y: 0, zoom: initialZoom }
            }
            fitViewOptions={{ padding: 0.25 }}
            minZoom={0.3}
            maxZoom={1.8}
            defaultEdgeOptions={{
              markerEnd: { type: MarkerType.ArrowClosed },
            }}
          >
            <Background gap={24} size={1} />
            <Controls showInteractive={false} />
          </ReactFlow>
          <div className="wf-canvas-hint">{S.hint}</div>
        </section>

        <aside className="wf-side">
          {canManage && (
            <div className="card card-pad wf-test-run">
              <h2>{S.testRun}</h2>
              <p className="small">{S.testHint}</p>
              <div className="field">
                <label htmlFor="wf-test-query">{S.testQuery}</label>
                <input
                  id="wf-test-query"
                  value={runQuery}
                  maxLength={2000}
                  placeholder={S.testQueryPlaceholder}
                  disabled={busy !== null}
                  onChange={(event) => setRunQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      void runTest();
                    }
                  }}
                />
              </div>
              <button
                type="button"
                className="btn btn-primary btn-sm wf-btn"
                disabled={controlsDisabled || Boolean(configError) || !runQuery.trim()}
                onClick={() => void runTest()}
              >
                {busy === "run" ? S.running : S.run}
              </button>
              {runResult && (
                <div className="wf-run-result">
                  <div className="wf-run-summary">
                    <span
                      className={`badge ${
                        runResult.status === "ok" ? "badge-done" : "badge-blocked"
                      } ltr`}
                    >
                      {runResult.status}
                    </span>
                    <span className="small num">
                      {Math.round(Number(runResult.elapsed_ms ?? 0))} ms
                    </span>
                  </div>
                  {runResult.error && (
                    <div className="error">
                      {runResult.error.code}: {runResult.error.message}
                    </div>
                  )}
                  <h3>{S.trace}</h3>
                  {runResult.trace.length ? (
                    <ul className="wf-trace">
                      {runResult.trace.map((entry, index) => (
                        <li key={`${entry.node_id}-${index}`}>
                          <button
                            type="button"
                            className={`wf-trace-row wf-trace-${entry.status}`}
                            onClick={() => {
                              if (
                                definition.nodes.some(
                                  (node) => node.id === entry.node_id,
                                )
                              ) {
                                setSelectedId(entry.node_id);
                              }
                            }}
                          >
                            <code className="ltr">{entry.node_id}</code>
                            <span className="badge badge-info ltr">
                              {entry.status}
                            </span>
                            <small className="ltr">
                              {Math.round(Number(entry.duration_ms ?? 0))} ms
                            </small>
                            {entry.output_bytes !== undefined && (
                              <small className="ltr">{entry.output_bytes} B</small>
                            )}
                            {entry.error_code && (
                              <small className="ltr">{entry.error_code}</small>
                            )}
                            {entry.output_summary && (
                              <span className="wf-trace-summary ltr">
                                {entry.output_summary}
                              </span>
                            )}
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="small">{S.noTrace}</p>
                  )}
                  {runResult.output !== null && runResult.output !== undefined && (
                    <>
                      <h3>{S.output}</h3>
                      <pre className="wf-run-output ltr">
                        {typeof runResult.output === "string"
                          ? runResult.output
                          : JSON.stringify(runResult.output, null, 2)}
                      </pre>
                    </>
                  )}
                </div>
              )}
            </div>
          )}
          <div className="card card-pad wf-settings">
            <h2>{S.settings}</h2>
            <div className="field">
              <label htmlFor="wf-name">{S.name}</label>
              <input
                id="wf-name"
                value={definition.name}
                disabled={!canManage}
                maxLength={120}
                onChange={(event) =>
                  setDefinition((current) => ({
                    ...current,
                    name: event.target.value,
                  }))
                }
              />
            </div>
            <div className="field">
              <label htmlFor="wf-description">{S.description}</label>
              <textarea
                id="wf-description"
                rows={2}
                maxLength={1000}
                value={definition.description}
                disabled={!canManage}
                onChange={(event) =>
                  setDefinition((current) => ({
                    ...current,
                    description: event.target.value,
                  }))
                }
              />
            </div>
            <label className="check">
              <input
                type="checkbox"
                checked={definition.enabled}
                disabled={!canManage}
                onChange={(event) =>
                  setDefinition((current) => ({
                    ...current,
                    enabled: event.target.checked,
                  }))
                }
              />
              <span>{S.enabled}</span>
            </label>
          </div>

          <div className="card card-pad wf-node-panel">
            <h2>{S.nodeConfig}</h2>
            {selectedNode ? (
              <>
                <div className="wf-node-meta">
                  <span className="badge badge-info">
                    {NODE_LABELS[lang][selectedNode.type] ?? selectedNode.type}
                  </span>
                  <code className="ltr">{selectedNode.id}</code>
                </div>
                <div className="field">
                  <label htmlFor="wf-node-label">{S.label}</label>
                  <input
                    id="wf-node-label"
                    value={selectedNode.label ?? ""}
                    disabled={!canManage}
                    maxLength={120}
                    onChange={(event) =>
                      updateNode(selectedNode.id, {
                        label: event.target.value,
                      })
                    }
                  />
                </div>
                <div className="field">
                  <label htmlFor="wf-node-on-error">{S.onError}</label>
                  <select
                    id="wf-node-on-error"
                    value={selectedNode.on_error ?? "fail"}
                    disabled={!canManage}
                    onChange={(event) =>
                      updateNode(selectedNode.id, {
                        on_error: event.target.value,
                      })
                    }
                  >
                    <option value="fail">{S.onErrorFail}</option>
                    <option value="continue">{S.onErrorContinue}</option>
                    <option value="skip">{S.onErrorSkip}</option>
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="wf-node-timeout">{S.timeout}</label>
                  <input
                    id="wf-node-timeout"
                    type="number"
                    min={1}
                    max={60000}
                    dir="ltr"
                    value={selectedNode.timeout_ms ?? ""}
                    disabled={!canManage}
                    onChange={(event) =>
                      updateNode(selectedNode.id, {
                        timeout_ms: event.target.value
                          ? Number(event.target.value)
                          : undefined,
                      })
                    }
                  />
                </div>
                <div className="field">
                  <label htmlFor="wf-node-config">{S.configJson}</label>
                  <textarea
                    id="wf-node-config"
                    className="wf-config-json"
                    dir="ltr"
                    rows={8}
                    value={configText}
                    disabled={!canManage}
                    onChange={(event) => onConfigChange(event.target.value)}
                    aria-invalid={Boolean(configError)}
                  />
                  {configError && (
                    <span className="error-text" role="alert">
                      {configError}
                    </span>
                  )}
                </div>
                {canManage && (
                  <button
                    type="button"
                    className="btn btn-destructive btn-sm wf-btn"
                    onClick={() => removeNode(selectedNode.id)}
                  >
                    {S.deleteNode}
                  </button>
                )}
              </>
            ) : (
              <p className="small">{S.noNodeSelected}</p>
            )}
          </div>

          <div className="card card-pad wf-validation" aria-live="polite">
            <div className="wf-validation-head">
              <h2>{S.validation}</h2>
              <span
                className={`badge ${
                  validating
                    ? "badge-info"
                    : hasIssues
                      ? "badge-blocked"
                      : "badge-done"
                }`}
              >
                {!validated || validating
                  ? S.validating
                  : hasIssues
                    ? S.issueCount.replace("{count}", String(issues.length))
                    : S.valid}
              </span>
            </div>
            {hasIssues ? (
              <ul className="wf-issues">
                {issues.map((issue, index) => (
                  <li key={`${issue.path}-${issue.code}-${index}`}>
                    <button
                      type="button"
                      className="wf-issue"
                      onClick={() => selectFromIssue(issue)}
                    >
                      <code className="ltr wf-issue-path">
                        {issue.path || "workflow"}
                      </code>
                      <span>{issue.message}</span>
                      <small className="ltr">{issue.code}</small>
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              validated && !validating && <p className="small">{S.noIssues}</p>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}

function App() {
  const initial = useMemo(readEditorData, []);
  return (
    <ReactFlowProvider>
      <Editor initial={initial} />
    </ReactFlowProvider>
  );
}

const rootElement = document.getElementById("workflow-editor-root");
if (rootElement) {
  createRoot(rootElement).render(<App />);
}
