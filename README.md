# Skills

用于 Codex 的技能集合。

## zotero-paper-translate

将英文论文翻译成中文，生成 **中文单语 PDF** 和 **中英对照 PDF**。可以把两份译文挂回 Zotero 原论文条目，也可以只在本地保存。

助手先通读全文，再分批逐句翻译。第一轮审校逐句对照英文，第二轮通读中文，检查表达和术语是否一致。本地 PDF2zh-next / BabelDOC 负责解析和排版，助手逐页检查两份 PDF。未完成的任务支持断点续跑。

### 安装与配置

1. 将本仓库中的 `zotero-paper-translate` 目录复制到本机技能目录，例如 `~/.codex/skills/`。
2. 准备包含 PDF2zh-next、BabelDOC、PyMuPDF 和 Pillow 的 Python 环境。要将译文挂回 Zotero，请先确认 Zotero Desktop 已启用本地 API，且 Codex 已获得写入授权。脚本不会创建新的授权。
3. 将 [配置示例](zotero-paper-translate/references/local-settings.example.json) 复制为同目录的 `local-settings.json`，填写本机 Python、PDF2zh 服务目录和 Zotero profile 路径。个人配置不应提交到仓库。
4. 在技能目录中运行以下命令，检查环境和授权。

   ```text
   python scripts/paper_translate.py doctor
   ```

具体命令和环境变量见 [工作流](zotero-paper-translate/references/workflow.md)。完整流程、精译标准、审校和验收要求见 [SKILL.md](zotero-paper-translate/SKILL.md)。

### 使用示例

**将两份译文挂回 Zotero**

```text
使用 $zotero-paper-translate，将 Zotero 中标题为“论文标题”的英文论文全文翻译成中文。完成两轮审校后，把中文单语和中英对照 PDF 挂回原条目。
```

**只在本地保存**

```text
使用 $zotero-paper-translate，翻译我提供的英文 PDF。只输出本地中文单语和中英对照 PDF，保留工作文件，不写入 Zotero。
```

手动运行仅本地任务时，在 `prepare` 阶段指定 `--source` 和 `--local-only`，运行 `finish` 时省略 `--import-zotero`。

### 译文保存与清理

| 任务状态 | 译文和工作文件的去向 |
| --- | --- |
| 两份译文均已回写并通过核验 | 在 Zotero 原条目下保留两份译文，助手清理本次任务的工作文件和本地副本。 |
| 任务中断、只挂回一份或核验未通过 | 保留本地文件和进度，方便排查并继续任务。 |
| 仅本地输出 | 在 `outputs/` 保留两份译文和审校报告，同时保留任务目录。 |

**清理前要核验两份附件。** 助手先确认两份 PDF 都挂在原论文条目下，再核对附件标识和页数，并逐份检查 Zotero 中的文件与验收版 PDF 的 SHA-256 是否一致。

助手只清理本次任务生成的文件，包括原文副本、翻译队列、临时配置、排版中间文件、检查图片、译文副本和验收报告。原始论文、用户已有文件和 Zotero 中的附件都会保留。若文件移入系统回收站，仍可恢复，也会继续占用磁盘空间。

清理由助手按 [技能流程第 8 步](zotero-paper-translate/SKILL.md#必经流程) 执行。单独运行 `finish --import-zotero` 不会清理工作区。

### 文件内容

- `SKILL.md` 定义技能的适用范围和执行步骤。
- `agents/openai.yaml` 配置技能在界面中的显示信息。
- `references/` 包含全文理解、精译、审校、排版验收和工作流说明，以及配置示例。
- `scripts/` 包含任务管理、翻译队列、排版和 Zotero 后台导入脚本。

仓库不包含个人环境配置、API 密钥、论文、翻译任务数据或 Python 缓存。
