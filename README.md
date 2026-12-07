# Skills

用于 Codex 的技能集合。

## zotero-paper-translate

通读英文论文后，由当前助手小批逐句精译，完成忠实度和中文表达两轮全文审校，再用本地 PDF2zh-next / BabelDOC 生成中文单语及中英对照 PDF，并通过 Zotero 本地 API 后台挂回原论文条目。也支持仅输出本地文件和中断后续跑。

翻译与审校需要助手持续执行；PDF2zh-next 负责解析和排版。

### 安装与配置

1. 将本仓库中的 `zotero-paper-translate` 目录复制到本机技能目录，例如 `~/.codex/skills/`。
2. 准备已有的 PDF2zh-next Python 环境，包含 BabelDOC、PyMuPDF 和 Pillow。需要回写时，使用已启用本地 API 且已有 Codex 写入授权的 Zotero Desktop。脚本不会创建新的授权。
3. 将 `zotero-paper-translate/references/local-settings.example.json` 复制为同目录的 `local-settings.json`，填写本机 Python、PDF2zh 服务目录和 Zotero profile 路径。个人配置不应提交到仓库。
4. 从技能目录运行检查：

```text
python scripts/paper_translate.py doctor
```

具体命令和环境变量见 [工作流](zotero-paper-translate/references/workflow.md)。完整流程、精译标准、审校和验收要求见 [SKILL.md](zotero-paper-translate/SKILL.md)。

### 使用示例

```text
使用 $zotero-paper-translate，将 Zotero 中标题为“论文标题”的英文论文完整翻译为中文，完成两轮全文审校，输出中文单语和中英对照 PDF，并挂回原 Zotero 条目。
```

仅需要本地结果时明确说明“只输出本地 PDF”，命令使用 `--local-only`。

### 文件内容

- `SKILL.md`：技能入口与必经流程。
- `agents/openai.yaml`：技能界面元数据。
- `references/`：全文理解、精译、审校、排版验收、工作流和配置示例。
- `scripts/`：任务管理、翻译队列、排版桥接和 Zotero 后台导入。

仓库不包含个人环境配置、API 密钥、论文、翻译任务数据或 Python 缓存。
