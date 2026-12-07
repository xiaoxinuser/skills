# Zotero 后台回写

本机验证：Zotero 10.0.8、PDF2zh-next 2.9.0、BabelDOC 0.6.2。版本变化重新检查，不假定所有 Zotero 都支持相同写 API。

原 PDF2zh 插件收到翻译完成结果，在 Zotero 内部调用 Zotero.Attachments.importFromFile。本技能用当前版本已有的授权本地 API，无需鼠标键盘或阅读器：

1. GET /api/，取得 Zotero-Server-ID。
2. POST /api/users/0/items，创建 imported_file 附件元数据并设置 parentItem。
3. POST /api/users/0/items/<key>/file，传 MD5、文件名、大小、毫秒 mtime 和 If-None-Match，取得上传地址。
4. POST 本机返回的 /api/local/uploads/<uploadKey>，传 PDF 字节。
5. POST 文件接口注册 uploadKey，读取父子关系和存储路径，用 SHA256 验证。

写入携带 Zotero-API-Key 和 Zotero-Server-ID。脚本只复用 profile/localAPIKeys.json 已有的持久 Codex 授权，不能打印、复制或分发密钥。个人 local-settings.json 只保存环境路径。

zotero_import.py 可单独调用，--dry-run 只读取比较；主流程 finish 只接收已通过 QA 的文件。导入先比较既有附件 SHA256，相同内容复用，不因标题不同而重复。新项使用稳定 key，中断重试继续上传；遇到不同内容不覆盖。原文、旧译文、笔记均保留。

只访问同一实例的本机回环地址，不直接写 SQLite。实现面向个人库 users/0，群组库需单独适配。API 不支持、授权失效或未启用时保留任务，说明具体阻塞；不擅自安装插件、启新权限或改前台 UI。它不会更新原 PDF2zh 插件进度浮窗，验收以本任务 completion.json 为准。
