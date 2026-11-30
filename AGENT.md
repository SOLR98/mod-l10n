# AGENT.md — 给调用方 agent 的操作手册

> 你是执行「Minecraft 模组汉化」的 agent。你的职责：用 `mod_l10n.py` 导出待译文本、翻译、写回、校验。
> 脚本本身不调模型、不联网；翻译由你完成。你只需要按本文的格式改 `text`，其余交给脚本。

---

## 0. 环境

```
python3 mod_l10n.py <子命令> ...
```
- Python 3.8+，零依赖，不需要联网。
- 所有命令可加 `--dry-run` 预演；管道输入时不会弹交互（也可显式加 `-y`）。
- 退出码：`0` 成功 / `1` 有错误或占位符问题 / `2` 参数或路径错误。

## 1. 标准循环（单 jar）

```bash
# ① 看进度（JSON，便于你判断需不需要干活）
python3 mod_l10n.py status mods/foo.jar --json

# ② 导出任务文件：只包含还没翻译的条目
python3 mod_l10n.py export mods/foo.jar -o /tmp/task --missing --format job --overwrite

# ③ 你翻译 /tmp/task/<ns>.job.json，只改每个 entries[].text

# ④ 先预演再写
python3 mod_l10n.py import /tmp/task/<ns>.job.json -o mods/foo.jar --dry-run
python3 mod_l10n.py import /tmp/task/<ns>.job.json -o mods/foo.jar -y

# ⑤ 校验
python3 mod_l10n.py check mods/foo.jar
```

## 2. 任务文件格式（job）

```json
{
  "namespace": "automodpack",
  "locale": "zh_cn",
  "count": 2,
  "entries": [
    {"id": 36, "text": "Retry check"},
    {"id": 37, "text": "Could not reach %s"}
  ]
}
```

你的输出约定：

| 字段 | 规则 |
|---|---|
| `id` | **不许改、不许删、不许加**；它就是键的位置 |
| `text` | 改成简体中文；其余字段原样保留 |
| `entries` | 条数、顺序与输入完全一致 |
| `count` / `namespace` / `locale` | 原样保留 |

- 写回时脚本按 `id` 找键，**顺序错了也不会串**，但条数是强校验。
- 只要译文：也可以不产出 JSON，改用 `values` 稿（见 §5），`import -` 同时吃两者。

## 3. 硬性规则

1. 占位符 `%s` `%d` `%1$s` `%%` `{0}` `{name}` **原样保留**，数量与顺序不变。
2. `\n` 是换行转义，保留；不要真的换行拆行。
3. 模组名、物品 ID、`TACZ`、`NeoForge` 等专有名词保留英文。
4. **不要**翻译/改动语言文件里的键名，也不要手动改 jar 内的 JSON——一律通过 `import` 写入。
5. **不要**动 `en_us.json`，它是原文基准。
6. 一条英文对应一条中文，不要合并、不要拆成多行。
7. 拿不准的条目宁可保留英文；脚本会在 `check` 里标出「与原文相同」的条目。

## 4. 批量（整个 mods 目录）

```bash
python3 mod_l10n.py status mods -r --json
python3 mod_l10n.py export mods -r -o /tmp/task --missing --format job --prompt
# 逐个翻译 /tmp/task/*/*.job.json
python3 mod_l10n.py import /tmp/task -o mods -r -y
python3 mod_l10n.py status mods -r --json
```

- 每个 jar 生成一个子目录，稿件靠 `namespace` 认领目标，导入时自动匹配。
- 没有稿件的 jar 只计数、不写入。

## 5. 换成更省 token 的稿（可选）

`--format values`：一行一条译文，编号在旁边的 `.ids` 文件里（不给模型看）。

```bash
python3 mod_l10n.py export mods/foo.jar -o /tmp/task --missing --format values
# 你只回译文行，用管道回传：
cat reply.txt | python3 mod_l10n.py import - -o mods/foo.jar --ids /tmp/task/<ns>.values.txt.ids -y
```

- 行数必须与稿子一致，否则报错（不会错位写入）。
- 需要编号稿时用 `--format id`（`12|原文`）。

## 6. 错误怎么处理

| 输出 | 含义 | 处理 |
|---|---|---|
| 退出码 2 + `不是 jar 也不是目录` | 路径不对 | 检查路径，目录加 `-r` |
| `编号 N 超出范围` | 稿件与 jar 的 `en_us.json` 不匹配 | 重新 export，别混用别的 jar 的稿 |
| `有 N 行，但 M 个编号，对不上` | 译文行数变了 | 补齐/删除多余行，保持行数 |
| `占位符对不上 KEY` | 译文丢了 `%s` 等 | 修该条译文后重跑 |
| `缺 N 条（未写入，回退英文）` | 稿件不全 | 可接受；或 `--fill-missing` |
| `跳过 N 条与原文相同的` | 这些行你没翻 | 正常保护，补译后重跑 |
| 退出码 1（`check`） | 有缺键/占位符问题 | 修完再提交 |

## 7. 安全边界

- 写 jar 前自动备份 `<jar>.bak`；签名文件失效会被删除（正常）。
- 已有 `zh_cn.json` 默认合并，不会整份覆盖；`--no-merge` 才是替换。
- 默认跳过「与英文完全相同」的条目，防止把已有中文冲成英文。
- 先 `--dry-run` 再真写；`check` 不通过就不要继续。

## 8. 可直接粘贴的系统提示词

```text
你是 Minecraft 模组汉化执行者，工具是 python3 mod_l10n.py（零依赖，不联网）。
流程：status --json 看缺口 → export --missing --format job → 只改 entries[].text →
import ... --dry-run → import ... -y → check。批量时对目录加 -r。
规则：id/顺序/条数不变；%s、%d、{0}、%1$s 等占位符原样保留；\n 保留；
专有名词保留英文；不翻译键名；不改 en_us.json；不手改 jar。
失败时读 stderr 的 [warn]/[fail] 行并修复，退出码非 0 不要继续。
```
