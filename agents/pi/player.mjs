// One noninteractive Pi SDK session owns this entire game. The host supplies
// loopback URLs and keeps both real credentials outside the container.
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { request } from "node:http";
import { json } from "node:stream/consumers";
import { decodeThinkingSignature } from "@earendil-works/pi-ai/api/openai-completions-reasoning";
import {
  createAgentSession,
  DefaultResourceLoader,
  getAgentDir,
  ModelRuntime,
  SessionManager,
  SettingsManager,
} from "@earendil-works/pi-coding-agent";

const {
  MAGEBENCH_SEAT_ENDPOINT,
  MAGEBENCH_INFERENCE_BASE_URL,
  MAGEBENCH_MODEL,
  MAGEBENCH_GAME_OBJECTIVE,
  MAGEBENCH_GAME_TOOLS,
  MAGEBENCH_TRACE_FD,
} = process.env;
const gameTools = JSON.parse(MAGEBENCH_GAME_TOOLS);
const traceFd = Number(MAGEBENCH_TRACE_FD);
const effort = process.env.MAGEBENCH_REASONING_EFFORT;
const maxTokens = Number(process.argv[2]);
assert(Number.isSafeInteger(maxTokens) && maxTokens > 0, "Missing output token limit");
assert(effort && MAGEBENCH_GAME_OBJECTIVE && MAGEBENCH_INFERENCE_BASE_URL, "Missing Pi assignment");
delete process.env.MAGEBENCH_TRACE_FD;

let requestId = 0;
let finished = false;
let protocolError;
async function rpc(method, params) {
  const id = method === "notifications/initialized" ? undefined : ++requestId;
  const data = JSON.stringify({ jsonrpc: "2.0", id, method, params });
  // A priority call may wait for an opponent longer than fetch's headers timeout.
  const reply = await new Promise((resolve, reject) => {
    const req = request(
      MAGEBENCH_SEAT_ENDPOINT,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(data) },
      },
      resolve,
    );
    req.on("error", reject);
    req.end(data);
  });
  if (reply.statusCode === 410) {
    finished = true;
    reply.resume();
    return;
  }
  if (id === undefined) {
    assert.equal(reply.statusCode, 202, "MCP notification rejected");
    reply.resume();
    return;
  }
  assert.equal(reply.statusCode, 200, "MCP HTTP failure");
  const response = await json(reply);
  assert(
    response.jsonrpc === "2.0" && response.id === id && !response.error && response.result,
    "Invalid MCP response to " + method,
  );
  return response.result;
}

function metrics(usage) {
  return {
    cost_usd: usage.cost.total,
    usage: {
      prompt_tokens: usage.input + usage.cacheRead + usage.cacheWrite,
      cached_tokens: usage.cacheRead,
      completion_tokens: usage.output,
      reasoning_tokens: usage.reasoning,
    },
  };
}

function publicText(content) {
  const assistant = [];
  const reasoning = [];
  const summaries = [];
  for (const block of content) {
    if (block.type === "text") assistant.push(block.text);
    if (block.type !== "thinking" || block.redacted) continue;
    // OpenRouter may flatten summary and text into the same thinking block.
    // Use Pi's typed details when present. Never publish the signature itself.
    const signature = decodeThinkingSignature(block.thinkingSignature);
    if (signature?.kind === "details") {
      for (const part of signature.details) {
        if (part.type === "reasoning.text") reasoning.push(part.text);
        if (part.type === "reasoning.summary") summaries.push(part.summary);
      }
    } else {
      reasoning.push(block.thinking);
    }
  }
  const fields = {};
  if (assistant.join("").trim()) fields.assistant_text = assistant.join("\n");
  if (reasoning.join("").trim()) fields.reasoning_text = reasoning.join("\n");
  if (summaries.join("").trim()) fields.reasoning_summary = summaries.join("\n");
  return fields;
}

let responseSeq;
let resetReferences = false;
function subscribe(session) {
  let seq = 0;
  let turn = 0;
  function record(type, native, fields, ids) {
    const entry = {
      ts: new Date().toISOString(),
      type,
      native,
      public: fields,
      model_call_ids: ids,
      session_id: session.sessionId,
      turn_id: String(turn),
    };
    writeFileSync(traceFd, JSON.stringify(entry) + "\n");
    return ++seq;
  }

  let started;
  session.subscribe((event) => {
    if (event.type === "turn_start") {
      turn++;
      started = performance.now();
    } else if (event.type === "message_end" && event.message.role === "assistant") {
      const { content, usage } = event.message;
      const fields = {
        ...metrics(usage),
        ...publicText(content),
        latency_ms: Math.round(performance.now() - started),
      };
      const ids = content.filter((p) => p.type === "toolCall").map((p) => p.id);
      responseSeq = record("llm_response", event, fields, ids);
    } else if (event.type === "tool_execution_end" && !gameTools.includes(event.toolName)) {
      record(event.toolName === "bash" ? "shell" : "tool", event, {});
    } else if (event.type === "compaction_end" && event.result) {
      record("compaction", event, metrics(event.result.usage));
      resetReferences = true;
    }
  });
}

function gameTool({ name, description, inputSchema }) {
  return {
    name,
    label: name,
    description,
    parameters: inputSchema,
    executionMode: "sequential",
    async execute(toolCallId, args) {
      if (finished || protocolError) return { content: [], details: {} };
      try {
        assert(responseSeq, "MCP call without a Pi response");
        const _meta = { response_seq: responseSeq, model_call_id: toolCallId };
        if (resetReferences) _meta.reset_card_references = true;
        const result = await rpc("tools/call", { name, arguments: args, _meta });
        if (finished) return { content: [], details: {} };
        const { content, structuredContent: state } = result;
        assert(
          !result.isError &&
            state &&
            typeof state === "object" &&
            !Array.isArray(state) &&
            Array.isArray(content) &&
            content.length === 1 &&
            content[0].type === "text" &&
            typeof content[0].text === "string",
          "Invalid MCP tool result for " + name,
        );
        // Only a rendered decision consumes the bridge's card-reference reset.
        if (state.action_pending === true) resetReferences = false;
        finished = state.game_over === true || state.player_dead === true;
        return { content, details: {} };
      } catch (error) {
        // Pi catches tool exceptions. A broken protocol must also fail the seat.
        protocolError = error;
        throw error;
      }
    },
  };
}

async function play() {
  const protocolVersion = "2024-11-05";
  const initialized = await rpc("initialize", {
    protocolVersion,
    capabilities: {},
    clientInfo: { name: "magebench-pi", version: "1" },
  });
  if (finished) return;
  assert.equal(initialized.protocolVersion, protocolVersion);
  await rpc("notifications/initialized", {});
  if (finished) return;
  const listing = await rpc("tools/list", {});
  if (finished) return;
  assert.deepEqual(listing.tools.map((t) => t.name).sort(), gameTools.toSorted());

  const modelRuntime = await ModelRuntime.create();
  const registered = modelRuntime.getModel("openrouter", MAGEBENCH_MODEL);
  assert(registered, "Model missing from Pi's OpenRouter catalog");
  await modelRuntime.setRuntimeApiKey("openrouter", "local-relay");
  const settingsManager = SettingsManager.inMemory({ retry: { enabled: false } });
  const resourceLoader = new DefaultResourceLoader({
    cwd: process.cwd(),
    agentDir: getAgentDir(),
    settingsManager,
    systemPromptOverride: () => MAGEBENCH_GAME_OBJECTIVE,
  });
  await resourceLoader.reload();
  const { session } = await createAgentSession({
    modelRuntime,
    settingsManager,
    resourceLoader,
    sessionManager: SessionManager.inMemory(),
    model: {
      ...registered,
      baseUrl: MAGEBENCH_INFERENCE_BASE_URL,
      maxTokens,
      compat: { ...registered.compat, supportsStore: false, maxTokensField: "max_tokens" },
    },
    thinkingLevel: effort,
    customTools: listing.tools.map(gameTool),
  });
  try {
    assert.equal(session.thinkingLevel, effort);
    // Pi's per-tool termination flag only stops batches where every tool sets it.
    // Stop the whole turn even if e.g. a file read preceded the winning move.
    const finishTurn = session.agent.finishTurn;
    session.agent.finishTurn = async (turn, signal) => {
      const decision = await finishTurn(turn, signal);
      if (finished || protocolError) {
        session.setAutoCompactionEnabled(false);
        return { action: "end" };
      }
      return decision;
    };
    subscribe(session);
    await session.prompt("The game is starting. Call pass_priority to get your first decision.");
    if (protocolError) throw protocolError;
    if (session.state.error) throw new Error(session.state.error);
    assert(finished, "Pi stopped before the game ended");
  } finally {
    session.dispose();
    await modelRuntime.dispose();
  }
}

await play();
