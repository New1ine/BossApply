# BossApply

通过 ADB 控制安卓手机上 BOSS 直聘 App 的桌面自动投递工具，支持 **普通海投** 与 **AI 海投**（接入本地/远程 Ollama 按完整 JD 筛选）。

## 功能

- **普通海投**：按岗位/要求关键词、排除词和薪资区间自动筛选并打招呼。
- **AI 海投**：自动展开完整 JD，调用 Ollama 模型按你的预期打分并投递（仅传 JD 与岗位条件，不传个人隐私）。
- **连接与读取**：支持 USB / Wi-Fi 无线调试，提供「ADB 命令」与「手机组件」两种读取方式。
- **本地 AI 管理**：设置抽屉支持一键安装便携版 Ollama（或导入 ZIP）与下载/管理模型。

## 快速开始

1. 从 [Releases](https://github.com/New1ine/BossApply/releases) 下载 `BossApply-Windows.zip` 并解压。
2. 运行 `BossApply.exe`，通过 USB 或 Wi-Fi 调试连接手机后即可使用。
3. 升级版本时，将旧目录的 `local-ai/` 复制到新目录同级即可复用已下载的 Ollama 和模型。

## 从源码运行

需要 Python 3.11+ 与 ADB（首次源码运行前需准备好 `build/android/` 下的安卓产物）：

```powershell
git clone https://github.com/New1ine/BossApply.git
cd BossApply
pip install -r requirements.txt
python gui.py
```

Windows 打包：`.\scripts\build_windows.bat`

## 更多文档

- [使用方式与评分说明](docs/job-only-usage.md)
- [AI 自动投递说明](docs/ai-delivery.md)
- [模型引导与排错](docs/model-setup.md)
- [本地便携版 Ollama 说明](local-ai/README.md)

## 免责声明与协议

本项目仅供学习与技术研究，与 BOSS 直聘无任何关联。使用本工具产生的一切风险由使用者自行承担。  
采用 [MIT License](LICENSE) 开源。
