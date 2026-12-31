// Galaxy Map activity for OpenCode 2.x, printed by `gmap hooks opencode`.
// Save as ~/.config/opencode/plugins/gmap/tui.js. It runs in the terminal UI,
// so TMUX_PANE is the pane on screen even when several clients share a server.
import { Plugin } from "@opencode/plugin/tui"
import { spawn } from "node:child_process"

const GMAP = "@GMAP@"

export default Plugin.define({
  id: "gmap.activity",
  setup(context) {
    if (!process.env.TMUX_PANE) return
    const data = context.data
    const running = new Set() // Session IDs with a turn in flight.
    const waiting = new Map() // Permission or form ID -> session ID.
    let sent, next, busy

    // One gmap at a time, so states land in order; only the newest one waits.
    const flush = () => {
      if (busy || !next) return
      const [event, payload] = next
      next = undefined
      busy = true
      const done = () => {
        if (!busy) return
        busy = false
        flush()
      }
      const child = spawn(GMAP, ["hook", event], { stdio: ["pipe", "ignore", "ignore"] })
      child.on("error", done)
      child.on("close", done)
      child.stdin.on("error", () => {})
      child.stdin.end(payload)
    }
    const send = (event, payload = {}) => {
      const text = JSON.stringify(payload)
      if (sent === event + text) return
      sent = event + text
      next = [event, text]
      flush()
    }

    const lastReply = (sessionID) => {
      const reply = data.session.message.list(sessionID)?.findLast((m) => m.type === "assistant")
      return (reply?.content ?? []).filter((part) => part.type === "text").map((part) => part.text).join("\n\n")
    }

    // The server reports every session; only the one on screen and its
    // subagents count.
    const report = () => {
      const route = context.ui.router.current()
      if (route.type !== "session") return
      const root = data.session.root(route.sessionID) ?? route.sessionID
      const mine = (id) => id === root || data.session.root(id) === root
      if ([...waiting.values()].some(mine)) return send("PermissionRequest")
      if (running.has(root)) return send("UserPromptSubmit")
      const tasks = [...running].filter(mine).map(() => ({ type: "subagent" }))
      for (const shell of data.shell.list(context.location) ?? [])
        if (shell.status === "running" && shell.metadata?.background && mine(shell.metadata.sessionID))
          tasks.push({ type: "shell" })
      send("Stop", { last_assistant_message: lastReply(root), background_tasks: tasks })
    }

    const handlers = {
      "session.execution.started": (d) => running.add(d.sessionID),
      "session.execution.succeeded": (d) => running.delete(d.sessionID),
      "session.execution.failed": (d) => running.delete(d.sessionID),
      "session.execution.interrupted": (d) => running.delete(d.sessionID),
      "permission.asked": (d) => waiting.set(d.id, d.sessionID),
      "permission.replied": (d) => waiting.delete(d.requestID),
      "form.created": (d) => waiting.set(d.form.id, d.form.sessionID),
      "form.replied": (d) => waiting.delete(d.id),
      "form.cancelled": (d) => waiting.delete(d.id),
      "shell.exited": () => {},
    }
    send("SessionStart")
    return data.listen(({ details }) => {
      const handle = handlers[details.type]
      if (!handle) return
      handle(details.data ?? {})
      report()
    })
  },
})
