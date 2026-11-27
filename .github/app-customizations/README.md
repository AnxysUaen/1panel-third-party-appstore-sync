# APP 自定义处理

上游同步流程会在拉取应用后重新执行这些脚本。每次正式同步（非 DRY RUN）都会
先把已配置脚本的应用重置为上游内容，再重新执行自定义处理，避免上游更新覆盖
本地修改。

每个上游 APP 对应一个同名 Bash 或 Python 脚本：

```text
app-customizations/
├── dbx.py
└── next-app.py
```

脚本以 APP 目录作为第一个参数（例如 `apps/dbx`），工作目录为仓库根目录。
脚本需要支持重复执行，并且只应修改该 APP 目录内的文件。

`dbx.py` 使用 PyYAML 将 `data.yml` 解析为结构化数据，修改
`additionalProperties.type` 后再序列化写回，避免依赖缩进或行号进行文本替换。
依赖版本记录在 `requirements.txt`，同步工作流会在执行前安装。
