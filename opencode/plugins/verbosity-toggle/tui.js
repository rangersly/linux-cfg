// 提供全局快捷键在 transcript 的 medium / low 两档之间切换。
import { readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Plugin } from "@opencode/plugin/tui"

const COMMAND_ID = "session.verbosity.toggle_medium_low"
const SHORTCUT = "alt+v"

// 与 OpenCode 本体解析 CLI 配置的路径规则保持一致。
function resolveConfigPath() {
  const configDir =
    process.env.OPENCODE_CONFIG_DIR ||
    path.join(process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"), "opencode")
  return path.join(configDir, "cli.json")
}

export default Plugin.define({
  id: "local.verbosity-toggle",
  setup(context) {
    context.keymap.layer(() => ({
      mode: "global",
      commands: [
        {
          id: COMMAND_ID,
          title: "Toggle verbosity (medium/low)",
          group: "Session",
          bind: SHORTCUT,
          palette: true,
          run() {
            // 环境变量内容优先于 cli.json，此时修改文件不会影响实际效果。
            if (process.env.OPENCODE_CLI_CONFIG_CONTENT) {
              context.ui.toast.show({
                message: "OPENCODE_CLI_CONFIG_CONTENT 覆盖了 cli.json，无法切换 verbosity",
                variant: "warning",
                duration: 4000,
              })
              return
            }

            let temporary
            try {
              // 通过真实路径写入，避免配置文件本身为软链接时替换掉链接。
              const file = realpathSync(resolveConfigPath())
              const config = JSON.parse(readFileSync(file, "utf8"))
              const current = config.session?.verbosity ?? "low"
              // 只保留 medium / low 两档；若当前是 high，则先回到 medium。
              const next = current === "medium" ? "low" : "medium"

              config.session = { ...(config.session ?? {}), verbosity: next }
              temporary = `${file}.${process.pid}.${Date.now()}.tmp`
              writeFileSync(temporary, `${JSON.stringify(config, null, 2)}\n`, {
                encoding: "utf8",
                mode: 0o600,
              })
              renameSync(temporary, file)

              context.ui.toast.show({
                title: "Transcript verbosity",
                message: next,
                variant: "success",
                duration: 2000,
              })
            } catch (error) {
              if (temporary) {
                try {
                  rmSync(temporary, { force: true })
                } catch {}
              }
              context.ui.toast.show({
                title: "Failed to toggle verbosity",
                message: error instanceof Error ? error.message : String(error),
                variant: "error",
                duration: 4000,
              })
            }
          },
        },
      ],
    }))
  },
})
