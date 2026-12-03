// CUGA relay for DAM's Pi harness.
//
// DAM runs every chat, Slack and schedule turn on a built-in harness; this kit
// runs Pi. The extension registers CUGA as a model ("cuga/relay") and switches
// to it for each run, so Pi makes no model call of its own: the turn's text goes
// to cuga-dam-relay, which runs it on CUGA's ACP server, and CUGA's answer comes
// back as the assistant message. After the run, the session's own model is
// restored, so DAM's model picker keeps working and names the model CUGA uses.
// CUGA's approval requests become Pi confirm dialogs, which DAM shows as
// approvals (answer them with "allow once").
import { type ChildProcess, spawn } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai/compat";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const HOME = homedir();
const RELAY = process.env.CUGA_DAM_RELAY ?? join(HOME, ".local/share/cuga-dam/bin/cuga-dam-relay");
const LOG_DIR = process.env.CUGA_FOLDER ?? join(HOME, "work/.cuga");
const ZERO_COST = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 };
const ZERO_USAGE = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, cost: { ...ZERO_COST, total: 0 } };

type RelayEvent = { ev: string; turn?: string; [key: string]: unknown };
type TurnHandler = (event: RelayEvent) => void;

function log(line: string): void {
  try {
    mkdirSync(LOG_DIR, { recursive: true });
    appendFileSync(join(LOG_DIR, "relay.log"), `${new Date().toISOString()} ${line}\n`);
  } catch {
    // Logging must never fail a turn.
  }
}

function lastUser(messages: any[]): { text: string; timestamp: number } | undefined {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m?.role !== "user") continue;
    const text =
      typeof m.content === "string"
        ? m.content
        : (m.content ?? [])
            .filter((c: any) => c?.type === "text")
            .map((c: any) => c.text)
            .join("\n");
    return { text, timestamp: Number(m.timestamp) || 0 };
  }
  return undefined;
}

class RelayBridge {
  private child: ChildProcess | undefined;
  private buffer = "";
  private handlers = new Map<string, TurnHandler>();

  private start(): ChildProcess {
    if (this.child && this.child.exitCode === null && !this.child.killed) return this.child;
    if (!existsSync(RELAY)) throw new Error(`${RELAY} is missing; re-run the kit's scripts/install.sh`);
    const child = spawn(RELAY, ["serve"], { stdio: ["pipe", "pipe", "pipe"], env: process.env });
    this.buffer = "";
    child.stdout!.setEncoding("utf8");
    child.stdout!.on("data", (chunk: string) => this.read(chunk));
    child.stderr!.setEncoding("utf8");
    child.stderr!.on("data", (chunk: string) => log(`relay stderr: ${chunk.trimEnd()}`));
    child.on("exit", (code, signal) => {
      log(`relay exited (code ${code}, signal ${signal})`);
      for (const [turn, handler] of this.handlers) {
        handler({ ev: "error", turn, message: `cuga-relay: the relay stopped (code ${code})` });
      }
      this.handlers.clear();
      if (this.child === child) this.child = undefined;
    });
    this.child = child;
    return child;
  }

  private read(chunk: string): void {
    this.buffer += chunk;
    let newline = this.buffer.indexOf("\n");
    while (newline >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      newline = this.buffer.indexOf("\n");
      if (!line) continue;
      let event: RelayEvent;
      try {
        event = JSON.parse(line);
      } catch {
        log(`relay sent a non-JSON line: ${line.slice(0, 200)}`);
        continue;
      }
      if (event.turn) this.handlers.get(event.turn)?.(event);
    }
  }

  send(message: Record<string, unknown>): void {
    this.start().stdin!.write(`${JSON.stringify(message)}\n`);
  }

  on(turn: string, handler: TurnHandler): void {
    this.handlers.set(turn, handler);
  }

  off(turn: string): void {
    this.handlers.delete(turn);
  }

  close(): void {
    this.child?.stdin?.end();
    this.child = undefined;
  }
}

export default function (pi: ExtensionAPI) {
  const bridge = new RelayBridge();
  let current: any;
  let selected: any;

  pi.registerProvider("cuga", {
    name: "CUGA",
    baseUrl: "http://127.0.0.1/cuga-relay",
    apiKey: "cuga-relay",
    api: "cuga-relay",
    models: [
      {
        id: "relay",
        name: "CUGA",
        reasoning: false,
        input: ["text"],
        cost: ZERO_COST,
        contextWindow: 1_000_000,
        maxTokens: 64_000,
      },
    ],
    streamSimple: (model: any, context: any, options: any) => {
      const stream = createAssistantMessageEventStream();
      const out: any = {
        role: "assistant",
        content: [],
        api: model.api,
        provider: model.provider,
        model: model.id,
        usage: ZERO_USAGE,
        stopReason: "pending",
        timestamp: Date.now(),
      };
      const fail = (reason: "error" | "aborted", message: string) => {
        out.stopReason = reason;
        out.errorMessage = message;
        stream.push({ type: "error", reason, error: out });
        stream.end();
      };
      const user = lastUser(context.messages ?? []);
      const session = current?.sessionManager?.getSessionId?.() ?? "unknown";
      if (!user) {
        out.stopReason = "stop";
        stream.push({ type: "start", partial: out });
        stream.push({ type: "done", reason: "stop", message: out });
        stream.end();
        return stream;
      }
      const turn = `${session}:${user.timestamp}`;
      let text = "";
      let started = false;
      let finished = false;
      const signal: AbortSignal | undefined = options?.signal;
      const onAbort = () => bridge.send({ op: "cancel", turn });
      const finish = () => {
        finished = true;
        bridge.off(turn);
        signal?.removeEventListener("abort", onAbort);
      };
      const begin = () => {
        if (started) return;
        started = true;
        stream.push({ type: "start", partial: out });
        out.content.push({ type: "text", text: "" });
        stream.push({ type: "text_start", contentIndex: 0, partial: out });
      };
      bridge.on(turn, (event) => {
        if (finished) return;
        if (event.ev === "text" && typeof event.text === "string") {
          begin();
          text += event.text;
          out.content[0].text = text;
          stream.push({ type: "text_delta", contentIndex: 0, delta: event.text, partial: out });
        } else if (event.ev === "permission") {
          const title = String(event.title ?? "CUGA requests permission to continue.");
          const [summary, ...rest] = title.split("\n\nCode to execute:\n");
          const code = typeof event.code === "string" ? event.code : rest.join("\n");
          Promise.resolve(current?.ui?.confirm?.(summary, code ? `Code to execute:\n${code}` : summary, { signal }))
            .then((ok: unknown) => bridge.send({ op: "permission", turn, permission: event.permission, allow: ok === true }))
            .catch(() => bridge.send({ op: "permission", turn, permission: event.permission, allow: false }));
        } else if (event.ev === "done") {
          finish();
          if (event.stopReason === "cancelled") {
            fail("aborted", "cuga-relay: turn cancelled");
            return;
          }
          begin();
          stream.push({ type: "text_end", contentIndex: 0, content: text, partial: out });
          out.stopReason = event.stopReason === "max_tokens" ? "length" : "stop";
          stream.push({ type: "done", reason: out.stopReason, message: out });
          stream.end();
        } else if (event.ev === "error") {
          finish();
          fail(signal?.aborted ? "aborted" : "error", String(event.message ?? "cuga-relay: CUGA turn failed"));
        }
      });
      signal?.addEventListener("abort", onAbort, { once: true });
      try {
        const dam = selected?.provider === "platform" ? selected.id : undefined;
        bridge.send({ op: "prompt", turn, session, text: user.text, model: dam });
      } catch (err) {
        finish();
        fail("error", `cuga-relay: ${err instanceof Error ? err.message : String(err)}`);
      }
      return stream;
    },
  } as any);

  pi.on("before_agent_start", async (_event: any, ctx: any) => {
    current = ctx;
    if (ctx.model?.provider !== "cuga") selected = ctx.model;
    const relay = ctx.modelRegistry.find("cuga", "relay");
    if (relay) await pi.setModel(relay);
  });

  pi.on("agent_settled", async () => {
    if (selected) await pi.setModel(selected);
  });

  pi.on("session_shutdown", () => bridge.close());
}
