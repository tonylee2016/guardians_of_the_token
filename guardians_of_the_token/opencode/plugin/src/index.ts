// Guardians of the Token for OpenCode (V2 plugin API).
//
// Each tool call is checked by `python -m guardians_of_the_token.opencode.guard`:
// before it runs (a big read, fetch, or file dump is blocked with GOT's
// estimate) and after it runs (oversized output is replaced by a summary, with
// the full text saved to a file). Any failure lets the call through unchanged.
//
// Options (set by `guardians-install`):
//   python   the Python that has guardians-of-the-token installed
//   timeout  milliseconds to wait for the guard (default 30000)

import { spawn } from "node:child_process"

type Verdict = { block?: string; replace?: string }

type Options = { python?: unknown; timeout?: unknown }

const sessions = new Map<string, { model: string; used: number }>()

function runGuard(python: string, timeout: number, payload: object): Promise<Verdict> {
  return new Promise((resolve) => {
    let out = ""
    let done = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const finish = (verdict: Verdict) => {
      if (done) return
      done = true
      if (timer) clearTimeout(timer)
      resolve(verdict)
    }
    let child: ReturnType<typeof spawn>
    try {
      child = spawn(python, ["-m", "guardians_of_the_token.opencode.guard"], {
        stdio: ["pipe", "pipe", "ignore"],
      })
    } catch {
      return finish({})
    }
    timer = setTimeout(() => {
      child.kill()
      finish({})
    }, timeout)
    child.on("error", () => finish({}))
    child.stdout?.on("data", (chunk) => (out += chunk))
    child.on("close", () => {
      try {
        const parsed = JSON.parse(out)
        finish(parsed && typeof parsed === "object" ? parsed : {})
      } catch {
        finish({})
      }
    })
    child.stdin?.on("error", () => {})
    child.stdin?.end(JSON.stringify(payload))
  })
}

function resultText(result: { content?: unknown; output?: unknown }): string {
  const content = result.content
  if (typeof content === "string") return content
  if (Array.isArray(content)) {
    return content
      .map((part) => (part && typeof part === "object" && (part as any).type === "text" ? String((part as any).text) : ""))
      .join("\n")
  }
  if (result.output === undefined) return ""
  return typeof result.output === "string" ? result.output : JSON.stringify(result.output)
}

function exitCode(result: { output?: unknown; metadata?: unknown }): number | undefined {
  for (const source of [result.output, result.metadata]) {
    if (source && typeof source === "object") {
      const value = (source as any).exitCode ?? (source as any).exit
      if (typeof value === "number") return value
    }
  }
  return undefined
}

export default {
  id: "guardians-of-the-token",
  setup: async (ctx: any) => {
    const options: Options = ctx.options ?? {}
    const python = typeof options.python === "string" && options.python ? options.python : "python3"
    const timeout = typeof options.timeout === "number" && options.timeout > 0 ? options.timeout : 30_000
    const cwd = () => ctx.location?.directory ?? process.cwd()

    // Remember each session's model and rough context size for the estimates.
    try {
      await ctx.session.hook("context", (event: any) => {
        try {
          const used = Math.floor(JSON.stringify([event.system, event.messages]).length / 4)
          sessions.set(String(event.sessionID), { model: String(event.model?.id ?? ""), used })
        } catch {}
      })
    } catch {}

    await ctx.tool.hook("execute.before", async (event: any) => {
      const session = sessions.get(String(event.sessionID))
      const verdict = await runGuard(python, timeout, {
        event: "before",
        tool: event.tool,
        input: event.input,
        cwd: cwd(),
        model: session?.model ?? "",
        used_tokens: session?.used ?? 0,
      })
      if (typeof verdict.block === "string" && verdict.block) throw new Error(verdict.block)
    })

    await ctx.tool.hook("execute.after", async (event: any) => {
      if (event.status !== "completed" || !event.result) return
      const session = sessions.get(String(event.sessionID))
      const verdict = await runGuard(python, timeout, {
        event: "after",
        tool: event.tool,
        input: event.input,
        cwd: cwd(),
        model: session?.model ?? "",
        text: resultText(event.result),
        exit_code: exitCode(event.result),
      })
      if (typeof verdict.replace === "string" && verdict.replace) {
        event.result = {
          metadata: event.result.metadata,
          content: [{ type: "text", text: verdict.replace }],
        }
      }
    })
  },
}
