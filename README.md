# mod_l10n

Minecraft 模组语言文件汉化工具。一个 Python 脚本，零第三方依赖，处理 **源码仓库 / jar / 资源包** 三种目标：

- **导出**：把 `en_us.json` 导成给 AI 或网页翻译用的稿子（支持只导未翻译、分卷、去掉键名/编号以压缩体积）
- **写回**：把译好的稿子按原文键顺序组装成合法 JSON，合并进已有的 `zh_cn.json`，写回 jar 或源码树（自动备份）
- **打包**：把 `assets/<ns>/lang/zh_cn.json` 打成可直接放进 `resourcepacks/` 的资源包
- **批量 / 给 agent 用**：整个 mods 目录一键导出导入，JSON 任务文件、stdin 管道、退出码约定
- **多语言**：`--source-locale` / `--target-locale` 支持任意语言对，翻译包自带语言信息
- **容错**：注释、尾逗号、裸换行、单引号、UTF-16 的语言 JSON 会自动修复；修不好只跳过那一份并告警，不中断整批

## 快速开始

### 玩家：双击（Windows）

把 `mod_l10n.py`、`一键导出翻译包.bat`、`一键导入译文.bat` 和 `mods/` 放在同一目录：

1. 双击 **一键导出翻译包.bat** → 生成 `翻译包/翻译包.json`（只含未翻译条目）
2. 把 JSON 提交到网页翻译，只改每条的 `text`
3. 译好的 JSON 放回 `翻译包/`
4. 双击 **一键导入译文.bat** → 先预演，确认后写回，自动备份 `.bak`

macOS / Linux 用同名的 `.sh`。

### 命令行

```bash
# 看进度
python3 mod_l10n.py status mods -r

# 导出未翻译的条目（源码库或 jar 都行）
python3 mod_l10n.py export ./MyMod -o 待翻译 --missing --format values

# 译完组装写回（默认与已有译文合并）
python3 mod_l10n.py import 待翻译 -o ./MyMod --dry-run
python3 mod_l10n.py import 待翻译 -o ./MyMod

# 打包成资源包
python3 mod_l10n.py pack 待翻译 -o 汉化包.zip --mc-version 1.21.1 --locale zh_cn
```

## 稿子格式（越往下越省 token）

| 格式 | 示例 | 说明 |
|---|---|---|
| `txt` | `block.demo.log = Iron Log` | 键名齐全，最直观 |
| `id` | `37\|Iron Log` | 去掉键名，按编号对回，体积约减半 |
| `values` | `Iron Log` | 纯译文行，编号存在 `.ids` 旁注文件里，最省 |
| `job` | `{"entries":[{"id":37,"text":"Iron Log"}]}` | 单模组 JSON，给 agent / API |
| `bundle` | 所有模组一个 JSON | 提交网页翻译用 |
| `json` | `assets/<ns>/lang/zh_cn.json` | 资源包结构 |

实测 Beyond_Integration 849 条：`txt` 88 KB → `id` 46 KB → `values` 43 KB。

## 安全设计

- 写 jar 前自动备份 `<jar>.bak`；失效的 `META-INF/*.SF` 签名会被移除
- 与已有 `zh_cn.json` **合并**写入，键顺序沿用旧文件，不会冲掉已有进度
- 合并时默认跳过「和英文完全相同」的行，防止未翻译内容覆盖已有中文
- 校验 JSON 语法、UTF-8/BOM、键集合、`%s` / `{0}` 占位符一致性
- 所有写操作支持 `--dry-run`；扫描源码树时跳过 `build/`、`.gradle/` 等目录

## 命令

| 命令 | 用途 |
|---|---|
| `export` | 导出翻译稿（txt / id / values / job / bundle / json） |
| `import` | 组装译文并写回 jar、源码树，或只输出 JSON |
| `apply` | 把现成 `zh_cn.json` / 汉化包直接灌进 jar 或源码树 |
| `check` | 校验缺键、多余键、占位符；不传稿子时检查目标现有译文 |
| `status` | 批量查看每个 jar 的汉化进度 |
| `pack` | 打包资源包 zip |

完整参数见 [使用说明.md](使用说明.md)；给 agent 的操作手册见 [AGENT.md](AGENT.md)。

## 环境

Python 3.8+，无第三方依赖。支持 Forge / NeoForge / Fabric 的 `assets/<namespace>/lang/*.json` 结构。

## License

[MIT](LICENSE)
