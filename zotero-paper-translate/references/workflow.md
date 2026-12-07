# 命令与任务状态

<skill> 为技能目录；<py> 取 local-settings.json 的 Python，可用 --python 覆盖。需要已有 PDF2zh-next、PyMuPDF 和 Pillow。由助手执行命令，用户无需操作前台。

## 首次配置

将同目录的 `local-settings.example.json` 复制为 `local-settings.json`，把 Python 环境、PDF2zh 插件服务目录和 Zotero profile 路径改为本机实际路径。`zotero_url` 默认保留本机回环地址。个人配置已被仓库 `.gitignore` 排除，不提交密钥、论文或任务目录。

也可以不建立配置文件：用 `PDF2ZH_NEXT_PYTHON`、`PDF2ZH_SERVER_DIR`、`ZOTERO_PROFILE` 环境变量，或命令支持的 `--python`、`--profile`、`--base-url` 参数提供对应值。Zotero profile 可由脚本自动发现。依赖和本地 API 授权检查以 `doctor` 结果为准。

## 准备与预读

```text
<py> <skill>/scripts/paper_translate.py doctor
<py> <skill>/scripts/paper_translate.py search --query "论文标题或作者"
<py> <skill>/scripts/paper_translate.py prepare --job <workspace>/work/paper-translate/<name> --parent-key <KEY> --expected-doi <DOI>
<py> <skill>/scripts/paper_translate.py source --job <job> --pages 1-4 --render
<py> <skill>/scripts/paper_translate.py preread --job <job> --context <context.json>
```

多原文附件时指定 --source-key；本地文件用 --source；同时给 source-key 会核对归属及内容。纯本地任务给 --source 和 --local-only。可设置 --lang-in en --lang-out zh-CN --name 文件前缀。仅试译用 --pages 2-3（PDF 物理页），扫描件先检查再 --ocr。

prepare 提取整篇原文，保存 source-index.json、source-text.md。分批 source 读到最后一页，查看关键图表和必要渲染。依 [全文理解与审校](comprehension.md) 填写实际阅读记录；即使只翻选页也全文预读。没有有效预读不能 collect。正文提取或记录存在不能代替 agent 理解。

## 采集与翻译

```text
<py> <skill>/scripts/paper_translate.py start --job <job> --stage collect
<py> <skill>/scripts/paper_translate.py status --job <job>
<py> <skill>/scripts/paper_translate.py pending --job <job> --max-chars 14000 --limit 6
```

start 立即返回；后续观察 status，每次等待不超过 60 秒。collect-status.json 的 state 须为 succeeded。采集 PDF 是中间产物。ID 绑定文档、语言和原始片段，不用旧论文行号匹配。

本机 PDF2zh-next 初始化时先翻译 Hello 做健康检查。worker 核实安装源码仍有此探测，桥接仅识别该次运行的首次调用并记录在 bridge-calls；之后真正的 Hello 正文仍进入队列。升级后探测行为变化时诊断未定位片段，不能一概排除同文片段。

供稿前读取 [精译要求](translation.md)。pending 附全文背景、glossary、候选源页及邻近文本，默认最多6条；这只是取数上限，正文实际按完整语义段落小批处理，不能省略长句上下文。max-chars 控制工具返回片段的体积，不是模型的 token 预算。先核实定位，再逐句完整翻译并对照自检。由助手用文件编辑工具写批次 JSON，避免把含反引号或 $() 的源文拼进 shell：

```json
[
  {"id":"完整ID", "text":"译文，保留 {v0}", "reason":"translated"},
  {"id":"另一ID", "text":"原文书目信息", "reason":"preserved", "note":"参考文献书目信息保持原文"}
]
```

```text
<py> <skill>/scripts/paper_translate.py supply --job <job> --answers <batch.json>
```

reason 为 translated / mixed / preserved，最后一种必须写具体 note。校验整批通过后才保存。有意改已有回答加 --replace 并在 note 说明修订原因。修改使全文审校、旧排版和输出验收失效；变更片段需重新 audit。原文保留必须合理，不能用 preserved 填满未译队列。

## 语义审校

```text
<py> <skill>/scripts/paper_translate.py audit-pending --job <job> --limit 4
<py> <skill>/scripts/paper_translate.py supply --job <job> --answers <corrections.json> --replace
<py> <skill>/scripts/paper_translate.py audit --job <job> --report <fragment-audit.json>
<py> <skill>/scripts/paper_translate.py semantic --job <job> --report <whole-document-review.json>
```

没有修改时省 supply。第一轮逐句检查全部片段的忠实度，有修改先供稿，再取新 response_sha256，复核后登记 audit。每条都须当前版本和具体原文依据，保留参考文献也要检查。第二轮按论文顺序连读全部中文、修正表达与衔接，实质改写后重新对照英文并 audit 变更片段。再按英文全文逐页逐章检查覆盖、漏译及一致性，semantic 登记两轮逐页 review_passes，详细字段见 comprehension.md。新 prepare 的任务使用 thorough-v1 策略，缺少任一完整轮次记录会拒绝 semantic；已有任务和旧验收保持可读，旧报告不因此被追认符合新标准。预读、供稿、审校、排版验收和发布均要求 worker 已结束。

## 排版与交付

```text
<py> <skill>/scripts/paper_translate.py start --job <job> --stage replay
<py> <skill>/scripts/paper_translate.py status --job <job>
<py> <skill>/scripts/paper_translate.py check --job <job>
```

没有有效语义签署不能 replay。回放产生新请求时补译、补审并重新 semantic 后再回放。查看 qa 中双方全部 contact 图片，必要时放大 page 图片。重要表格可给 check --regions 文件，对比源页及译文指定矩形内的数字：

```json
[{"source_page":5,"rect":[35,71,563,373]}]
```

它只核对数字多重集，不证明语义正确；--no-render 仅供诊断，不能最终签署。

```text
<py> <skill>/scripts/paper_translate.py review --job <job> --notes "真实审阅范围、修复及保留事项"
<py> <skill>/scripts/paper_translate.py finish --job <job> --output-dir <workspace>/outputs --import-zotero
```

本地任务省略 --import-zotero。finish 重查原文、背景、术语、片段、语义签署、排版输入和 PDF 哈希，绑定 prepare 的父条目，不依赖当前 UI 选择；输出翻译验收及语义审校 JSON。

## 续跑与锁

- 新聊天提供 job 路径，先 status 再继续；旧任务缺索引时 source 会生成，实际预读后可登记 preread，不覆盖重建或补造历史。
- worker.lock 包含 run_id、launcher_pid，worker 启动后追加 worker_pid。核对阶段状态、*-process.json、PID 真实命令行和 run_id，PID 可能复用。确认本任务进程不存在后才移除孤立锁；运行中不启动第二个 worker。
- 默认超时 3600 秒，可 start --timeout 调整；仅停止本任务启动的进程树，结束后自动退出，不留服务或计划任务。各次引擎输出分开保存，失败运行不能复用旧输出。
- 队列、glossary、document-context、阶段日志、semantic/items、semantic/history、revisions、checks、visual-review、completion 都留在任务目录，不能打包进技能。
- 背景或术语变更后，所有旧片段审校过期；只改一个译文时其他当前片段审校仍可复用，但必须更新全文签署、排版和最终验收。
