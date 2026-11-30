# 项目内本地模型目录

2026-11-29 已将本机原 `E:\AI` 完整迁入此目录。启停脚本以自身所在位置解析路径，不依赖 E 盘或全局 PATH。Git 只保留本说明、`layout.json` 与两个启停脚本；运行时、模型权重、日志和下载归档均忽略。克隆仓库不会自动取得这些大文件，也不会自动下载模型。

目录约定（相对于 `local-ai/`）：

| 路径 | 用途 | 随完整本地 AI 包分发 |
| --- | --- | --- |
| `Ollama/v0.40.19/` | Ollama 可执行文件及配套库，保留整个目录 | 是 |
| `OllamaModels/` | 模型 blobs、manifests 等完整存储 | 是，或作为独立模型包解压到此处 |
| `Ollama/Start-Ollama.ps1`、`Stop-Ollama.ps1` | 相对路径启停脚本 | 是 |
| `layout.json` | 运行时与模型位置 | 是 |
| `Ollama/logs/`、`Ollama/server.pid`、`Ollama/deployment.json` | 本机日志及部署记录 | 否 |
| `Downloads/` | 原始安装 ZIP 备份 | 否 |

当前已有模型为 `qwen3.5:4b-q4_K_M`（约 3.3 GB）与 `qwen2.5:7b-instruct-q4_K_M`（约 4.7 GB）。迁移没有下载新模型。模型用于历史实验，不能据此认定筛选质量或阈值已通过验证。

从项目根目录或分发目录手动启动/停止：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\local-ai\Ollama\Start-Ollama.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\local-ai\Ollama\Stop-Ollama.ps1
```

服务仅监听 `127.0.0.1:11434`，禁用云功能，最多加载一个模型、一个并行请求；不安装自启、不修改全局环境。启动脚本设置的环境变量仅用于子进程，并恢复调用者环境。桌面 AI 服务地址仍填 `http://127.0.0.1:11434`，模型名由用户选择；AI 默认关闭。本阶段桌面不自动启动服务。

用户确定的交付方式：普通运行组件随 EXE 分发，手机 APK/JAR 继续由 EXE 携带和安装；模型权重不默认随包分发。阶段五已增加硬件/服务检查、模型选择、显式确认下载及开始 AI 前的就绪检查，见[首次使用说明](../docs/model-setup.md)。本地服务使用此目录的模型存储；已有其他服务及远程服务的存储位置由目标服务的 `OLLAMA_MODELS` 决定，桌面不能强行改写。Git 只记录位置约定。推理服务仍需独立安装或手动启动，引导不自动安装运行时。

现有 Windows 构建脚本仍生成 `dist/BossApply.exe`，不内嵌 Ollama 或模型，也不会复制本地 AI 文件或生成完整 ZIP。当前可打包测试版；阶段四另行实现了默认关闭的 AI 自动投递，但真实发送未验证，阶段五下载仅做模拟验证。需要预装模型的独立离线包可另附此目录；安装下载归档和本机日志无需分发。后续若改为 PyInstaller `--onedir`，还必须保留其生成的 `_internal/` 等配套目录。模型权重不要加入 `--onefile` 内嵌资源，以免每次启动都解压多 GB 模型。

旧实验报告和原始记录保持历史路径及内容不变，见 `docs/local-model-testing-2026-11-28.md`。迁移前后文件清单、服务验证记录位于本机 `build/verification/local-ai-migration/`。本次只验证部署位置、服务启停和模型清单，不等于真实模型筛选质量或真机验证。
