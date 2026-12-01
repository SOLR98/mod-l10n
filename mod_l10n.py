#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mod_l10n.py — Minecraft 模组语言文件通用工具（源码树 / jar / 资源包）

两条腿，对应翻译工作的两个阶段：

  ①  读取并导出文本（export）
      从 jar、源码仓库（src/main/resources/assets/<ns>/lang/en_us.json）或
      资源包里把条目导成「键 = 原文」的纯文本，可以直接丢给 AI；
      --missing 只导还没翻译的键，--chunk N 按 N 条分卷（适配 AI 上下文）。

  ②  组装结构并写入（import）
      把翻译好的文本/JSON 当参数喂回来，按原文的键顺序组装成合法 JSON
      （校验缺键、多余键、占位符），写回 jar，或直接写回源码树里的
      assets/<ns>/lang/zh_cn.json；已有译文默认保留合并，不会丢进度。

典型流程
--------
  # 1) 导出待翻译稿（源码仓库 / jar 都行）
  python3 mod_l10n.py export ./MyMod -o 待翻译
  python3 mod_l10n.py export ./MyMod -o 待翻译 --missing        # 只导没翻的
  python3 mod_l10n.py export ./MyMod -o 待翻译 --chunk 200     # 每 200 条一卷

  # 2) AI 翻完存回 txt，组装并写入
  python3 mod_l10n.py import 待翻译/*.txt -o ./MyMod --dry-run
  python3 mod_l10n.py import 待翻译/*.txt -o ./MyMod
  python3 mod_l10n.py import 待翻译/*.txt -o mods/foo.jar

  # 只要 JSON / 资源包，不动源码
  python3 mod_l10n.py import 待翻译/foo.txt -o zh_cn.json
  python3 mod_l10n.py pack 待翻译 -o 汉化资源包.zip --mc-version 1.21.1

  # 给 agent / API：JSON 任务文件、stdin 回传
  python3 mod_l10n.py export mods -o 待翻译 --missing --format job
  cat job.json | python3 mod_l10n.py import - -o mods/foo.jar -y

  # 批量：一个文件夹里的所有 jar
  python3 mod_l10n.py status mods -r                    # 看进度
  python3 mod_l10n.py export mods -r -o 待翻译 --missing --format values
  python3 mod_l10n.py import 待翻译 -o mods -r          # 写回全部

  # 现成汉化包直接灌进 jar
  python3 mod_l10n.py apply 汉化资源包.zip mods -r --dry-run

  # 巡检 / 校验
  python3 mod_l10n.py list ./MyMod
  python3 mod_l10n.py check 待翻译 ./MyMod
  python3 mod_l10n.py check 汉化资源包.zip mods/foo.jar

稿子格式（越往下越省 token）
--------------------------
  txt      键 = 原文          键名全带上，最直观，适合小文件或需要看键名的场合
  id       12|原文            去掉键名，按编号对回键（体积约减半）
  values   原文（一行一条）    连编号都不发给模型，编号存同名 .ids 旁注文件（最省）

  实测 Beyond_Integration 849 条：txt 88 KB → id 46 KB → values 43 KB。
  三个格式都能 --missing / --chunk / 合并写回，导入时自动识别格式。

约定
----
* 目标可以是：源码仓库目录、jar、zip；目录默认只扫第一层，-r 递归。
* 写 jar 会先备份成 <jar>.bak，并默认删掉失效的 META-INF/*.SF 签名。
* 源码树写入会跳过 build/、out/、.gradle/、node_modules/ 等构建产物目录，
  同一命名空间有 src/main/resources 与 src/generated 两份时优先前者。
* 已有 zh_cn.json 默认与新译文【合并】（--no-merge 才是整份替换），且合并时
  默认跳过「和英文一模一样」的条目（--keep-same 可强制写入），避免 AI 把没翻
  的行原样返回时冲掉已有中文。
* check 不传稿子时，直接检查目标里现有的 zh_cn.json；--strict 会把「和原文
  相同」也算作问题（适合当 CI / 提交前检查）。
* 语言文件统一 UTF-8 无 BOM；脚本会去 BOM、校验 JSON、保留键顺序。
* 所有写操作支持 --dry-run 演练。

Python 3.8+，零第三方依赖。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

PROG = "mod_l10n.py"

# 资源包 pack_format 对照表（只收录确认过的版本，其它请用 --format）
PACK_FORMATS = {
    "1.20.1": 15,
    "1.20.2": 18,
    "1.20.3": 22,
    "1.20.4": 22,
    "1.20.5": 32,
    "1.20.6": 32,
    "1.21": 34,
    "1.21.1": 34,
    "1.21.2": 42,
    "1.21.3": 42,
    "1.21.4": 46,
    "1.21.5": 55,
}

LANG_RE = re.compile(r"^assets/([^/]+)/lang/([A-Za-z0-9_-]+)\.json$")
LOCALE_RE = re.compile(r"^[a-z]{2,4}(?:_[a-z]{2,4})?$")
SIG_RE = re.compile(r"^META-INF/[^/]+\.(SF|RSA|DSA|EC)$", re.IGNORECASE)
FMT_RE = re.compile(r"%(?:\d+\$)?[-#+0,(]*\d*(?:\.\d+)?[a-zA-Z%]")
BRACE_RE = re.compile(r"\{[^{}\n]*\}")
NS_HEADER_RE = re.compile(r"^#\s*namespace\s*[:：]\s*([A-Za-z0-9_.-]+)\s*$")
ID_LINE_RE = re.compile(r"^(\d+)\|(.*)$")
EXCLUDE_PARTS = {"build", "out", ".gradle", ".git", "node_modules", ".idea", "target", "bin"}


class L10nError(Exception):
    pass


# ================================================================ 基础工具

def c(text: str, code: str) -> str:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    colors = {"red": "31", "green": "32", "yellow": "33", "cyan": "36", "dim": "2"}
    return f"\033[{colors.get(code, '0')}m{text}\033[0m"


def warn(msg: str) -> None:
    print(f"{c('[warn]', 'yellow')} {msg}")


def ok(msg: str) -> None:
    print(f"{c('[ok]', 'green')} {msg}")


def fail(msg: str) -> None:
    print(f"{c('[fail]', 'red')} {msg}", file=sys.stderr)


def die(msg: str, code: int = 2) -> None:
    fail(msg)
    raise SystemExit(code)


def _decode_lang_bytes(data: bytes, where: str) -> str:
    """解码语言文件：UTF-8 优先，其次带 BOM 的 UTF-16，最后 UTF-16 无 BOM 猜测。"""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if b"\x00" in data[:200]:
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                text = data.decode(enc)
                if "\x00" not in text:
                    warn(f"{where}: 不是 UTF-8，已按 {enc} 读取")
                    return text
            except UnicodeDecodeError:
                continue
    raise L10nError(f"{where} 不是 UTF-8 / UTF-16 编码")


def _repair_json_text(text: str) -> str:
    """尽量修复不规范的 JSON：注释、尾逗号、字符串里的裸换行、单引号。"""
    if '"' not in text and "'" in text:
        text = text.replace("'", '"')
    out: list[str] = []
    i, n = 0, len(text)
    in_str = escaped = False
    while i < n:
        ch = text[i]
        if in_str:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch in "\r\n\t":
                out.append({ "\r": "", "\n": "\\n", "\t": "\\t" }[ch])
            else:
                out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(ch)
        i += 1
    fixed = "".join(out)
    fixed = re.sub(r",(\s*[}\]])", r"\1", fixed)
    return fixed


def parse_json(data: bytes, where: str, *, lenient: bool = True) -> dict:
    """解析语言 JSON：去 BOM / 兼容 UTF-16；不合法时尝试修复后重试。"""
    text = _decode_lang_bytes(data, where)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        if not lenient:
            raise L10nError(
                f"{where} JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列 — {exc.msg}"
            ) from exc
        fixed = _repair_json_text(text)
        if fixed == text:
            raise L10nError(
                f"{where} JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列 — {exc.msg}"
            ) from exc
        try:
            obj = json.loads(fixed)
        except json.JSONDecodeError:
            raise L10nError(
                f"{where} JSON 语法错误（容错后仍失败）：第 {exc.lineno} 行第 {exc.colno} 列 — {exc.msg}"
            ) from exc
        warn(f"{where}: JSON 不规范（注释/尾逗号/裸换行/单引号），已容错解析")
    if not isinstance(obj, dict):
        raise L10nError(f"{where} 顶层必须是 JSON 对象")
    bad = [k for k, v in obj.items() if not isinstance(v, str)]
    if bad:
        raise L10nError(f"{where} 有 {len(bad)} 个值不是字符串，例如 {bad[:3]}")
    return obj


def try_parse_json(data: bytes, where: str) -> dict | None:
    """解析失败就返回 None 并警告，调用方可以跳过这一份继续处理别的。"""
    try:
        return parse_json(data, where)
    except L10nError as exc:
        warn(f"{exc}（已跳过这一份）")
        return None


def dump_json(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def normalize_lang_bytes(data: bytes) -> bytes:
    return data[3:] if data.startswith(b"\xef\xbb\xbf") else data


def signature(text: str) -> Counter:
    """占位符签名：%s / %1$s / {0} / {name} / %% / 换行。"""
    sig = Counter(FMT_RE.findall(text))
    sig.update(BRACE_RE.findall(text))
    return Counter({k: v for k, v in sig.items() if v})


def pretty_sig(sig: Counter) -> str:
    if not sig:
        return "无"
    return "、".join(f"{k}×{v}" if v > 1 else k for k, v in sig.items())


def compare_translation(ns: str, en: dict, zh: dict) -> list[str]:
    issues: list[str] = []
    missing = sorted(set(en) - set(zh))
    extra = sorted(set(zh) - set(en))
    if missing:
        issues.append(f"{ns}: 缺 {len(missing)} 条（游戏回退英文），如 {', '.join(missing[:4])}")
    if extra:
        issues.append(f"{ns}: 多 {len(extra)} 条（游戏用不到），如 {', '.join(extra[:4])}")
    broken = []
    for key in sorted(set(en) & set(zh)):
        a, b = signature(en[key]), signature(zh[key])
        if a != b:
            broken.append((key, a, b))
    for key, a, b in broken[:4]:
        issues.append(f"{ns}: 占位符对不上 {key} — 原文 {pretty_sig(a)} / 译文 {pretty_sig(b)}")
    if len(broken) > 4:
        issues.append(f"{ns}: 另有 {len(broken) - 4} 条占位符不一致")
    return issues


# ================================================================ 语言文件定位

@dataclass
class LangItem:
    ns: str
    locale: str
    kind: str                  # "zip" | "fs"
    container: Path            # jar/zip 路径，或源码仓根目录
    path: Path | None = None   # kind=fs 时的文件路径
    entry: str = ""            # kind=zip 时的条目名

    def read(self) -> bytes:
        if self.kind == "fs":
            return self.path.read_bytes()  # type: ignore[union-attr]
        with zipfile.ZipFile(self.container) as zf:
            return zf.read(self.entry)

    @property
    def label(self) -> str:
        return str(self.path) if self.kind == "fs" else f"{self.container.name}:{self.entry}"


@dataclass
class Target:
    kind: str                                  # "zip" | "fs"
    path: Path
    items: list[LangItem] = field(default_factory=list)
    can_write: bool = True

    def get(self, ns: str, locale: str) -> LangItem | None:
        for item in self.items:
            if item.ns == ns and item.locale == locale:
                return item
        return None

    def namespaces(self) -> list[str]:
        return sorted({i.ns for i in self.items})

    @property
    def title(self) -> str:
        if self.kind == "fs":
            return f"{self.path.name}/（源码树）"
        return self.path.name


def _fs_score(path: Path) -> int:
    """越小越优先：src/main/resources > 其它 > src/generated。"""
    s = str(path).replace("\\", "/")
    if "/src/main/resources/" in s:
        return 0
    if "/src/generated/" in s:
        return 2
    return 1


def scan_fs(root: Path) -> list[LangItem]:
    """在源码树里找 assets/<ns>/lang/<locale>.json。"""
    cands: list[tuple[int, int, Path, str, str]] = []
    for p in root.rglob("*.json"):
        parts = p.parts
        if any(seg in EXCLUDE_PARTS for seg in parts):
            continue
        if not LOCALE_RE.match(p.stem):
            continue
        ns = None
        for i in range(len(parts) - 2):
            if parts[i] == "assets" and parts[i + 2] == "lang":
                ns = parts[i + 1]
                break
        if not ns:
            continue
        cands.append((_fs_score(p), len(str(p)), p, ns, p.stem))

    chosen: dict[tuple[str, str], tuple[int, int, Path]] = {}
    for score, length, path, ns, loc in cands:
        key = (ns, loc)
        if key not in chosen or (score, length) < (chosen[key][0], chosen[key][1]):
            chosen[key] = (score, length, path)
    return [
        LangItem(ns=ns, locale=loc, kind="fs", container=root, path=p)
        for (ns, loc), (_s, _l, p) in sorted(chosen.items())
    ]


def scan_zip(path: Path) -> Target:
    with zipfile.ZipFile(path) as zf:
        items = [
            LangItem(ns=ns, locale=loc, kind="zip", container=path, entry=entry)
            for ns, loc, entry in lang_entries(zf)
        ]
    return Target(kind="zip", path=path, items=items, can_write=path.suffix.lower() == ".jar")


def scan_target(raw: str | Path, recursive: bool) -> list[Target]:
    """把一个目标展开成若干 Target：jar → 1 个，源码目录 → 1 个，jar 目录 → N 个。"""
    path = Path(raw).expanduser()
    if path.is_file() and path.suffix.lower() in {".jar", ".zip"}:
        try:
            return [scan_zip(path)]
        except zipfile.BadZipFile:
            raise L10nError(f"{path} 不是有效的 jar/zip") from None
    if path.is_dir():
        fs_items = scan_fs(path)
        if fs_items:
            return [Target(kind="fs", path=path, items=fs_items)]
        jars = sorted(path.glob("**/*.jar" if recursive else "*.jar"))
        if not jars:
            raise L10nError(f"{path} 里既没有 assets/<ns>/lang/*.json，也没有 jar")
        return [scan_zip(j) for j in jars]
    raise L10nError(f"目标不存在或类型不支持：{path}")


def lang_entries(zf: zipfile.ZipFile) -> list[tuple[str, str, str]]:
    out = []
    for name in zf.namelist():
        m = LANG_RE.match(name)
        if m:
            out.append((m.group(1), m.group(2), name))
    return out


def mod_identity(zf: zipfile.ZipFile) -> tuple[str | None, str | None]:
    names = set(zf.namelist())
    for toml in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
        if toml in names:
            text = zf.read(toml).decode("utf-8", "replace")
            modid = re.search(r'^\s*modId\s*=\s*"([^"]+)"', text, re.M)
            disp = re.search(r'^\s*displayName\s*=\s*"([^"]*)"', text, re.M)
            return (modid.group(1) if modid else None, disp.group(1) if disp else None)
    if "fabric.mod.json" in names:
        try:
            meta = json.loads(zf.read("fabric.mod.json").decode("utf-8", "replace"))
            return meta.get("id"), meta.get("name")
        except json.JSONDecodeError:
            pass
    return None, None


# ================================================================ 写 jar

def backup_jar(jar: Path) -> Path:
    dest = jar.with_name(jar.name + ".bak")
    n = 1
    while dest.exists():
        dest = jar.with_name(f"{jar.name}.bak{n}")
        n += 1
    shutil.copy2(jar, dest)
    return dest


def rewrite_zip(jar: Path, replacements: dict[str, bytes], removals: set[str]) -> None:
    """原样搬运其余条目，只替换/新增 replacements，删除 removals。"""
    tmp = jar.with_name(jar.name + ".l10n.tmp")
    mode = jar.stat().st_mode
    try:
        with zipfile.ZipFile(jar) as src:
            comment = src.comment
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
                dst.comment = comment
                for info in src.infolist():
                    if info.filename in removals or info.filename in replacements:
                        continue
                    new = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    new.compress_type = info.compress_type
                    new.external_attr = info.external_attr
                    new.internal_attr = info.internal_attr
                    new.create_system = info.create_system
                    dst.writestr(new, src.read(info.filename))
                stamp = time.localtime()[:6]
                for name, data in replacements.items():
                    new = zipfile.ZipInfo(name, date_time=stamp)
                    new.compress_type = zipfile.ZIP_DEFLATED
                    dst.writestr(new, data)
        os.replace(tmp, jar)
        try:
            os.chmod(jar, mode)
        except OSError:
            pass
    finally:
        if tmp.exists():
            tmp.unlink()


def patch_jar(
    jar: Path,
    trans: dict[str, tuple[bytes, str]],
    locale: str,
    *,
    dry_run: bool = False,
    backup: bool = True,
    strip_sig: bool = True,
    nested: bool = False,
    force: bool = False,
    depth: int = 0,
) -> dict:
    """把 {命名空间: (json 字节, 来源)} 注入 jar，返回统计。"""
    res = {
        "jar": jar,
        "injected": [],
        "planned": [],
        "same": [],
        "skipped": [],
        "warnings": [],
        "errors": [],
        "nested": [],
        "changed": False,
        "backup": None,
    }
    try:
        with zipfile.ZipFile(jar) as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            namespaces = {
                n.split("/")[1]
                for n in names
                if n.startswith("assets/") and n.count("/") >= 2
            }
            signatures = [n for n in names if SIG_RE.match(n)]

            replacements: dict[str, bytes] = {}
            removals: set[str] = set()

            for ns in sorted(trans):
                data, label = trans[ns]
                if ns not in namespaces:
                    res["skipped"].append(f"{ns}（jar 里没有 assets/{ns}/）")
                    continue
                target = f"assets/{ns}/lang/{locale}.json"
                old = zf.read(target) if target in names else None
                if old == data and not force:
                    res["same"].append(target)
                    continue
                try:
                    obj = parse_json(data, label)
                except L10nError as exc:
                    res["errors"].append(str(exc))
                    continue
                en_name = f"assets/{ns}/lang/en_us.json"
                if en_name in names and en_name != target:
                    try:
                        en = parse_json(zf.read(en_name), f"{jar.name}:{en_name}")
                        res["warnings"].extend(compare_translation(ns, en, obj))
                    except L10nError as exc:
                        res["warnings"].append(f"{en_name} 解析失败，跳过键对比：{exc}")
                replacements[target] = data

            if nested and depth < 2:
                for info in infos:
                    if not info.filename.lower().endswith(".jar"):
                        continue
                    data = zf.read(info.filename)
                    with tempfile.TemporaryDirectory() as td:
                        inner = Path(td) / "inner.jar"
                        inner.write_bytes(data)
                        sub = patch_jar(
                            inner, trans, locale,
                            dry_run=dry_run, backup=False, strip_sig=strip_sig,
                            nested=True, force=force, depth=depth + 1,
                        )
                        if sub["errors"]:
                            res["errors"].extend(sub["errors"])
                        if sub["changed"] and not dry_run:
                            replacements[info.filename] = inner.read_bytes()
                            res["nested"].append(f"{info.filename}（{len(sub['injected'])} 个文件）")
                        elif sub["planned"]:
                            res["nested"].append(f"{info.filename}（{len(sub['planned'])} 个文件，演练）")

            res["planned"] = sorted(replacements)
            if not replacements:
                if dry_run:
                    for item in res["nested"]:
                        print(f"  [dry] 嵌套 {item}")
                return res

            if strip_sig and signatures:
                removals.update(signatures)
                res["warnings"].append(f"删除失效签名文件 {len(signatures)} 个（{signatures[0]} 等）")

            res["injected"] = [n for n in replacements if n.endswith(".json")]

            if dry_run:
                for name in sorted(replacements):
                    print(f"  [dry] 将写入 {name}")
                return res

            if backup:
                res["backup"] = backup_jar(jar)
            rewrite_zip(jar, replacements, removals)

            with zipfile.ZipFile(jar) as zf2:
                for name, data in replacements.items():
                    if zf2.read(name) != data:
                        res["errors"].append(f"写入后校验失败：{name}")

            res["changed"] = True
            return res
    except zipfile.BadZipFile as exc:
        res["errors"].append(f"{jar.name} 不是有效的 jar/zip：{exc}")
        return res
    except OSError as exc:
        res["errors"].append(f"{jar.name} 读写失败（被占用或只读？）：{exc}")
        return res


# ================================================================ 翻译稿 I/O

HEADER_RULES = [
    "# 用法：只改「 = 」右边的文字，左边的键名不要动，行首 # 是注释。",
    "# 保留 %s、%1$s、{0}、\\n 等占位符，数量和顺序必须与原文一致。",
    "# 不要删条目（删了会回退英文）；多写的键会被忽略。",
]


def render_txt(
    ns: str,
    pairs: dict[str, str],
    *,
    src_locale: str,
    dst_locale: str,
    source_label: str = "",
    mod_name: str | None = None,
    part: tuple[int, int] | None = None,
) -> bytes:
    title = mod_name or ns
    if part:
        title += f"（{part[0]}/{part[1]}）"
    lines = [
        f"# ===== 翻译稿：{title} =====",
        f"# namespace: {ns}",
        f"# source: {source_label or '（未指定）'}",
        f"# locale: {src_locale} → {dst_locale}",
        f"# 条目: {len(pairs)}    导出: {time.strftime('%Y-%m-%d %H:%M')}",
        "#",
        *HEADER_RULES,
        "",
    ]
    for key, value in pairs.items():
        flat = value.replace("\r\n", "\n").replace("\r", "\n")
        if flat != flat.strip() or (len(flat) >= 2 and flat[0] == '"' and flat[-1] == '"'):
            # 首尾空白或自带引号：用 JSON 字符串包裹，原样保留
            lines.append(f"{key} = {json.dumps(flat, ensure_ascii=False)}")
        else:
            lines.append(f"{key} = {flat.replace(chr(10), chr(92) + 'n')}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_txt(data: bytes, where: str) -> tuple[str | None, dict[str, str]]:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise L10nError(f"{where} 不是 UTF-8 编码（{exc}）") from exc

    ns: str | None = None
    pairs: dict[str, str] = {}
    last_key: str | None = None
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        if line.startswith("#"):
            m = NS_HEADER_RE.match(line)
            if m:
                ns = m.group(1)
            continue
        if "\t" in line:
            key, value = line.split("\t", 1)
        elif "=" in line:
            key, value = line.split("=", 1)
        elif last_key is not None and raw[:1] in {" ", "\t"}:
            # 缩进行、没分隔符：当成上一条的续行（AI 偶尔会把长句折行）
            pairs[last_key] = pairs[last_key] + "\n" + line
            continue
        else:
            raise L10nError(f"{where} 第 {lineno} 行没有「=」或制表符：{line[:60]}")
        key = key.strip()
        if value.startswith(" "):
            value = value[1:]
        value = value.rstrip("\r\n\t")
        if not key:
            raise L10nError(f"{where} 第 {lineno} 行键名为空")
        quoted = False
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            try:
                value = json.loads(value)
                quoted = True
            except json.JSONDecodeError:
                value = value[1:-1]
        if not quoted:
            value = value.replace("\\n", "\n")
        if key in pairs:
            raise L10nError(f"{where} 第 {lineno} 行键重复：{key}")
        pairs[key] = value
        last_key = key
    if not pairs:
        raise L10nError(f"{where} 里没有解析出任何条目")
    return ns, pairs


def render_id(
    ns: str,
    indexed: list[tuple[int, str]],
    *,
    dst_locale: str,
    source_label: str = "",
    part: tuple[int, int] | None = None,
    dedupe: bool = False,
) -> bytes:
    """最省 token 的稿子：不带键名，只给「全局编号|原文」。"""
    head = f"# ns={ns} fmt=id count={len(indexed)} to={dst_locale}"
    if dedupe:
        head += " dedupe=1"
    if part:
        head += f" part={part[0]}/{part[1]}"
    if source_label:
        head += f" src={Path(source_label).name}"
    lines = [head, "# 只改 | 右边；编号不要动、行不要删。"]
    for idx, value in indexed:
        flat = value.replace("\r\n", "\n").replace("\r", "\n")
        if flat != flat.strip() or (len(flat) >= 2 and flat[0] == '"' and flat[-1] == '"'):
            lines.append(f"{idx}|{json.dumps(flat, ensure_ascii=False)}")
        else:
            lines.append(f"{idx}|" + flat.replace("\n", "\\n"))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _quote_needed(flat: str) -> bool:
    return (
        flat != flat.strip()
        or not flat
        or flat.startswith("#")
        or (len(flat) >= 2 and flat[0] == '"' and flat[-1] == '"')
    )


TRIVIAL_RE = re.compile(r"[\s\W\d_]+", re.UNICODE)
PLACEHOLDER_ONLY_RE = re.compile(r"(?:%[sd]|%%|\{[^{}]*\}|\s)+")


def _is_trivial(value: str) -> bool:
    """纯符号 / 纯数字 / 只有占位符：翻译了也和原文一样，没必要发给模型。"""
    if not value.strip():
        return True
    if TRIVIAL_RE.fullmatch(value):
        return True
    return bool(PLACEHOLDER_ONLY_RE.fullmatch(value))


PROMPT_TEXT = """# 翻译要求

把附件里的语言文件翻译成简体中文。

- 只输出译文：一行一条，顺序、行数必须和原文完全一致。
- 不要输出编号、键名、注释、解释，也不要加代码块标记。
- `%s`、`%1$s`、`{0}`、`%d` 这类占位符原样保留，数量和顺序都不能变。
- 文本里的 `\\n` 表示换行，保持原样。
- 模组名、物品 ID、TACZ/NeoForge 这类专有名词保留英文。
- 行首带 `#` 的说明行不用翻译（删掉或原样保留都行）。
"""


def render_values(
    ns: str,
    values: list[str],
    *,
    dst_locale: str,
    part: tuple[int, int] | None = None,
) -> bytes:
    """最省模式：不带键、不带编号，一行一条译文（编号另存 .ids 旁注文件，不喂给模型）。"""
    head = f"# ns={ns} fmt=values count={len(values)} to={dst_locale}"
    if part:
        head += f" part={part[0]}/{part[1]}"
    lines = [head, "# 一行一条，只改文字；行数不要变、不要删行。"]
    for value in values:
        flat = value.replace("\r\n", "\n").replace("\r", "\n")
        if _quote_needed(flat):
            lines.append(json.dumps(flat, ensure_ascii=False))
        else:
            lines.append(flat.replace("\n", "\\n"))
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_bundle(mods: list[dict], locale: str, source_locale: str = "en_us") -> bytes:
    """把所有 jar 的待译条目打成一个 JSON，方便提交到网页翻译。"""
    total = sum(len(m["entries"]) for m in mods)
    obj = {
        "tool": "mod_l10n",
        "version": 1,
        "locale": locale,
        "source": source_locale,
        "created": time.strftime("%Y-%m-%d %H:%M"),
        "root": str(Path.cwd()),
        "count": total,
        "instructions": (
            f"只翻译每个 entries[].text 为目标语言（{locale}）；"
            "jar / namespace / id 不要改，条数不要动；"
            "%s、%d、{0}、%1$s 等占位符原样保留；\\n 表示换行。"
        ),
        "mods": mods,
    }
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def looks_like_bundle(obj) -> bool:
    return (
        isinstance(obj, dict)
        and obj.get("tool") == "mod_l10n"
        and isinstance(obj.get("mods"), list)
    )


def render_job(
    ns: str,
    indexed: list[tuple[int, str]],
    *,
    dst_locale: str,
    source_label: str = "",
    part: tuple[int, int] | None = None,
) -> bytes:
    """给 agent / API 用的自包含任务文件：JSON 里带编号和原文，填完 text 直接导回。"""
    obj = {
        "namespace": ns,
        "locale": dst_locale,
        "count": len(indexed),
        "source": Path(source_label).name if source_label else "",
        "entries": [{"id": i, "text": v} for i, v in indexed],
    }
    if part:
        obj["part"] = f"{part[0]}/{part[1]}"
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def parse_job(obj: dict, where: str) -> tuple[str | None, list[tuple[int, str]]]:
    ns = obj.get("namespace")
    entries = obj.get("entries")
    if not isinstance(entries, list):
        raise L10nError(f"{where}: 任务文件里没有 entries 数组")
    items: list[tuple[int, str]] = []
    seen: set[int] = set()
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict) or "id" not in e:
            raise L10nError(f"{where}: 第 {n} 个条目缺 id")
        try:
            idx = int(e["id"])
        except (TypeError, ValueError):
            raise L10nError(f"{where}: 第 {n} 个条目 id 不是整数") from None
        text = e.get("text", "")
        if not isinstance(text, str):
            raise L10nError(f"{where}: 第 {n} 个条目 text 不是字符串")
        if idx in seen:
            raise L10nError(f"{where}: 编号 {idx} 重复")
        seen.add(idx)
        items.append((idx, text))
    if not items:
        raise L10nError(f"{where}: entries 是空的")
    return (ns if isinstance(ns, str) else None), items


def looks_like_job(obj) -> bool:
    return isinstance(obj, dict) and isinstance(obj.get("entries"), list)


def load_stdin_draft(namespace: str | None, ids_path: Path | None) -> dict[str, Draft]:
    """从 stdin 读一份稿件（txt / id / values / job JSON 自动识别）。"""
    data = sys.stdin.buffer.read()
    if not data.strip():
        raise L10nError("stdin 是空的")
    label = "<stdin>"
    text = data.decode("utf-8-sig", "replace")

    if looks_like_values(text) or (ids_path and not looks_like_id(text)
                                   and not text.lstrip().startswith("{")):
        if not ids_path:
            raise L10nError("stdin 是 values 稿，必须用 --ids 指定编号文件（导出时的 .ids）")
        ns, values = parse_values(data, label)
        ids = _read_ids(ids_path)
        if len(ids) != len(values):
            raise L10nError(f"stdin 有 {len(values)} 行，但 {ids_path.name} 有 {len(ids)} 个编号")
        ns = ns or _header_ns(ids_path) or namespace
        return {ns or "": Draft(ns=ns or "", ids=list(zip(ids, values)), labels=[label])}

    if looks_like_id(text):
        ns, items, dedupe = parse_id(data, label)
        return {ns or namespace or "": Draft(ns=ns or namespace or "", ids=items,
                                              dedupe=dedupe, labels=[label])}

    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise L10nError(f"stdin JSON 语法错误：{exc}") from exc
        if looks_like_job(obj):
            ns, items = parse_job(obj, label)
            return {ns or namespace or "": Draft(ns=ns or namespace or "", ids=items, labels=[label])}
        if isinstance(obj, dict) and all(isinstance(v, str) for v in obj.values()):
            ns = namespace or (str(obj.get("namespace")) if "namespace" in obj else None)
            return {ns or "": Draft(ns=ns or "", pairs=dict(obj), labels=[label])}
        raise L10nError("stdin 的 JSON 既不是任务文件也不是 键→值 对象")

    ns, pairs = parse_txt(data, label)
    return {ns or namespace or "": Draft(ns=ns or namespace or "", pairs=pairs, labels=[label])}


def looks_like_values(text: str) -> bool:
    for line in text.splitlines():
        if line.strip().startswith("#"):
            if "fmt=values" in line:
                return True
            continue
        break
    return False


def parse_values(data: bytes, where: str) -> tuple[str | None, list[str]]:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise L10nError(f"{where} 不是 UTF-8 编码（{exc}）") from exc

    ns: str | None = None
    bodies: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        s = line.strip()
        if not s or s.startswith("```"):
            continue
        if s.startswith("#"):
            m = re.search(r"\bns=([A-Za-z0-9_.-]+)", s)
            if m:
                ns = m.group(1)
            continue
        bodies.append(s)

    # 模型偶尔会自己加「1. / 1) / 1、」编号：多数行都有才统一去掉
    num = re.compile(r"^(\d+)[.)．、]\s*")
    if bodies and sum(1 for b in bodies if num.match(b)) >= max(2, int(len(bodies) * 0.6)):
        bodies = [num.sub("", b) for b in bodies]

    values: list[str] = []
    for s in bodies:
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                values.append(json.loads(s))
                continue
            except json.JSONDecodeError:
                values.append(s[1:-1])
                continue
        values.append(s.replace("\\n", "\n"))
    if not values:
        raise L10nError(f"{where} 里没有解析出任何条目")
    return ns, values


def looks_like_id(text: str) -> bool:
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        return bool(ID_LINE_RE.match(line.rstrip("\r")))
    return False


def parse_id(data: bytes, where: str) -> tuple[str | None, list[tuple[int, str]], bool]:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise L10nError(f"{where} 不是 UTF-8 编码（{exc}）") from exc

    ns: str | None = None
    dedupe = False
    items: list[tuple[int, str]] = []
    seen: set[int] = set()
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            m = re.search(r"\bns=([A-Za-z0-9_.-]+)", s)
            if m:
                ns = m.group(1)
            if re.search(r"\bdedupe=1\b", s):
                dedupe = True
            continue
        m = ID_LINE_RE.match(line)
        if not m:
            raise L10nError(f"{where} 第 {lineno} 行不是「编号|译文」：{s[:60]}")
        idx = int(m.group(1))
        value = m.group(2)
        if value.startswith(" "):
            value = value[1:]
        value = value.rstrip("\r\n\t")
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                value = value[1:-1]
        else:
            value = value.replace("\\n", "\n")
        if idx in seen:
            raise L10nError(f"{where} 第 {lineno} 行编号重复：{idx}")
        seen.add(idx)
        items.append((idx, value))
    if not items:
        raise L10nError(f"{where} 里没有解析出任何条目")
    return ns, items, dedupe


@dataclass
class Draft:
    """一份翻译稿：键→值，或编号→值（省掉键名）。"""

    ns: str
    pairs: dict[str, str] | None = None
    ids: list[tuple[int, str]] | None = None
    dedupe: bool = False
    labels: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return "、".join(self.labels) if self.labels else self.ns

    def resolve(self, en: dict | None) -> dict[str, str]:
        if self.pairs is not None:
            return dict(self.pairs)
        if en is None:
            raise L10nError(f"{self.ns}: 编号格式的稿子需要有 en_us.json 才能对回键名")
        order = list(en)
        out: dict[str, str] = {}
        if self.dedupe:
            group: dict[str, int] = {}
            for i, key in enumerate(order, 1):
                group.setdefault(en[key], i)
            trans = dict(self.ids or [])
            for key in order:
                gid = group[en[key]]
                if gid in trans:
                    out[key] = trans[gid]
        else:
            for idx, value in self.ids or []:
                if idx < 1 or idx > len(order):
                    raise L10nError(
                        f"{self.ns}: 编号 {idx} 超出范围（原文只有 {len(order)} 条），稿子和原文对不上"
                    )
                out[order[idx - 1]] = value
        return out

    def merge(self, other: "Draft") -> None:
        if self.pairs is not None and other.pairs is not None:
            for key, value in other.pairs.items():
                if key in self.pairs and self.pairs[key] != value:
                    raise L10nError(f"键 {key} 在 {self.label} 和 {other.label} 里译文不同")
                self.pairs[key] = value
            self.labels.extend(other.labels)
            return
        if self.ids is not None and other.ids is not None:
            if self.dedupe != other.dedupe:
                raise L10nError("同一命名空间的分卷 dedupe 设置不一致")
            merged = {}
            for idx, value in self.ids + other.ids:
                if idx in merged and merged[idx] != value:
                    raise L10nError(f"编号 {idx} 在不同文件里译文不同")
                merged[idx] = value
            self.ids = sorted(merged.items())
            self.labels.extend(other.labels)
            return
        raise L10nError(f"{self.ns}: 不要混用「键=值」和「编号|值」两种稿子")


def infer_namespace(path: Path) -> str | None:
    parts = path.parts
    for i, part in enumerate(parts[:-1]):
        if part == "assets" and i + 1 <= len(parts) - 2:
            return parts[i + 1]
    stem = path.stem
    if stem and not LOCALE_RE.match(stem) and re.fullmatch(r"[A-Za-z0-9_.-]+", stem):
        return stem
    return None


def _header_ns(path: Path) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[:3]:
            m = re.search(r"\bns=([A-Za-z0-9_.-]+)", line)
            if m:
                return m.group(1)
    except OSError:
        pass
    return None


def _read_ids(path: Path) -> list[int]:
    ids: list[int] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if not s.isdigit():
            raise L10nError(f"{path} 第 {lineno} 行不是编号：{s[:40]}")
        ids.append(int(s))
    return ids


def _sidecar_for(f: Path, ns: str | None, count: int, explicit: Path | None) -> Path:
    if explicit:
        return explicit
    direct = f.with_name(f.name + ".ids")
    if direct.exists():
        return direct
    pool: list[Path] = []
    for p in sorted(f.parent.glob("*.ids")):
        try:
            ids = _read_ids(p)
        except L10nError:
            continue
        if len(ids) != count:
            continue
        first = p.read_text(encoding="utf-8").splitlines()[:1]
        if ns and first and f"ns={ns}" in first[0]:
            pool.insert(0, p)
        else:
            pool.append(p)
    if len(pool) == 1:
        return pool[0]
    if not pool:
        raise L10nError(
            f"{f} 是 values 稿，但找不到配套的 .ids 旁注（导出时会一起生成；改名后可用 --ids 指定）"
        )
    raise L10nError(
        f"{f} 有多个可能的 .ids 旁注，请用 --ids 指定：{', '.join(p.name for p in pool)}"
    )


def load_text_sources(sources: list[Path], namespace: str | None,
                      ids_path: Path | None = None) -> dict[str, Draft]:
    """读取翻译稿（txt / 编号稿 / json / 目录 / zip），同一命名空间自动合并。"""
    result: dict[str, Draft] = {}

    def add(draft: Draft) -> None:
        if not draft.ns:
            raise L10nError(
                f"{draft.label} 里没有命名空间；在稿子头部加「# namespace: xxx」，或用 --namespace 指定"
            )
        if draft.ns in result:
            result[draft.ns].merge(draft)
        else:
            result[draft.ns] = draft

    files: list[Path] = []
    for src in sources:
        src = src.expanduser()
        if src.is_dir():
            found = sorted(
                [p for p in src.rglob("*.txt") if p.is_file()]
                + [p for p in src.rglob("*.json") if p.is_file() and p.name != "pack.mcmeta"]
            )
            if not found:
                raise L10nError(f"{src} 里没有 .txt / .json 翻译稿")
            files.extend(found)
        elif src.is_file() and src.suffix.lower() in {".txt", ".json", ".zip", ".jar"}:
            files.append(src)
        else:
            raise L10nError(f"看不懂的翻译稿：{src}")

    for f in files:
        if f.suffix.lower() == ".txt":
            data = f.read_bytes()
            text = data.decode("utf-8-sig", "replace")
            low = f.name.lower()
            force_values = ".values." in low or low.endswith(".values.txt")
            force_id = ".id." in low or low.endswith(".id.txt")
            if looks_like_values(text) or (force_values and not force_id):
                ns, values = parse_values(data, str(f))
                side = _sidecar_for(f, ns or namespace, len(values), ids_path)
                ids = _read_ids(side)
                if not ns:
                    ns = _header_ns(side)
                if len(ids) != len(values):
                    raise L10nError(
                        f"{f} 有 {len(values)} 行，但 {side.name} 有 {len(ids)} 个编号，对不上"
                    )
                add(Draft(ns=ns or namespace or infer_namespace(f) or "",
                          ids=list(zip(ids, values)), labels=[str(f)]))
            elif looks_like_id(text) or force_id:
                ns, items, dedupe = parse_id(data, str(f))
                add(Draft(ns=ns or namespace or infer_namespace(f) or "", ids=items,
                          dedupe=dedupe, labels=[str(f)]))
            else:
                ns, pairs = parse_txt(data, str(f))
                add(Draft(ns=ns or namespace or infer_namespace(f) or "", pairs=pairs,
                          labels=[str(f)]))
        elif f.suffix.lower() == ".json":
            raw = f.read_bytes()
            try:
                obj = json.loads(raw.decode("utf-8-sig"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise L10nError(f"{f} JSON 解析失败：{exc}") from exc
            if looks_like_job(obj):
                ns, items = parse_job(obj, str(f))
                add(Draft(ns=ns or namespace or infer_namespace(f) or "", ids=items,
                          labels=[str(f)]))
            else:
                pairs = parse_json(raw, str(f))
                add(Draft(ns=namespace or infer_namespace(f) or "", pairs=pairs, labels=[str(f)]))
        else:
            with zipfile.ZipFile(f) as zf:
                hits = [(ns, n) for ns, _loc, n in lang_entries(zf)]
                if not hits:
                    raise L10nError(f"{f} 里没有 assets/<ns>/lang/*.json")
                for ns, name in hits:
                    add(Draft(ns=ns, pairs=parse_json(zf.read(name), f"{f.name}:{name}"),
                              labels=[f"{f.name}:{name}"]))
    return result


def assemble_lang(
    pairs: dict[str, str],
    *,
    order: list[str] | None,
    en: dict | None,
    fill_missing: bool = False,
    keep_extra: bool = False,
    label: str = "",
) -> tuple[bytes, list[str]]:
    """按原文键顺序组装语言 JSON；返回 (字节, 警告)。"""
    warnings: list[str] = []
    keys = list(order) if order is not None else list(pairs)
    obj: dict[str, str] = {}
    missing: list[str] = []

    for key in keys:
        if key in pairs:
            obj[key] = pairs[key]
        elif fill_missing and en is not None and key in en:
            obj[key] = en[key]
            missing.append(key)
        else:
            missing.append(key)

    extra = [k for k in pairs if order is not None and k not in order]
    if keep_extra:
        for key in extra:
            obj[key] = pairs[key]

    if missing:
        hint = "已用英文占位" if fill_missing else "未写入，游戏内回退英文"
        warnings.append(f"{label}缺 {len(missing)} 条（{hint}）：{', '.join(missing[:4])}")
    if extra and not keep_extra:
        warnings.append(f"{label}忽略 {len(extra)} 条未知键：{', '.join(extra[:4])}")
    if en is not None:
        known = {k: v for k, v in pairs.items() if k in en}
        same = [k for k in known if known[k].strip() == en[k].strip()]
        if same:
            warnings.append(f"{label}{len(same)} 条译文与原文相同（可能还没翻）：{', '.join(same[:4])}")
        broken = [k for k in known if signature(en[k]) != signature(known[k])]
        for key in broken[:4]:
            warnings.append(
                f"{label}占位符对不上 {key} — 原文 {pretty_sig(signature(en[key]))} / "
                f"译文 {pretty_sig(signature(known[key]))}"
            )
        if len(broken) > 4:
            warnings.append(f"{label}另有 {len(broken) - 4} 条占位符不一致")
    return dump_json(obj), warnings


# ================================================================ 子命令

def cmd_list(args: argparse.Namespace) -> int:
    targets: list[Target] = []
    for raw in args.targets:
        targets.extend(scan_target(raw, args.recursive))
    if not targets:
        die("没有找到任何目标")

    payload = []
    for t in targets:
        items = t.items
        if args.locale:
            items = [i for i in items if i.locale == args.locale]
        modid = disp = None
        if t.kind == "zip":
            with zipfile.ZipFile(t.path) as zf:
                modid, disp = mod_identity(zf)
        counts = {}
        for item in items:
            try:
                counts[item.label] = len(parse_json(item.read(), item.label))
            except L10nError as exc:
                warn(str(exc))
                counts[item.label] = -1
        if args.json:
            payload.append({
                "target": str(t.path), "kind": t.kind, "modid": modid, "name": disp,
                "lang": [{"namespace": i.ns, "locale": i.locale, "keys": counts[i.label]} for i in items],
            })
            continue
        print(c(t.title + (f"  —  {disp}" if disp else ""), "cyan"))
        if not items:
            print("  （没有语言文件）")
        for item in sorted(items, key=lambda i: (i.ns, i.locale)):
            keys = counts[item.label]
            shown = "解析失败" if keys < 0 else f"{keys:>5} 条"
            flag = c("  ← 已译", "green") if item.locale == "zh_cn" else ""
            extra = f"  {item.path.relative_to(t.path)}" if item.kind == "fs" and args.verbose else ""
            print(f"  {item.ns:<28} {item.locale:<8} {shown}{flag}{extra}")
    if args.json:
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        print()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    targets: list[Target] = []
    for raw in args.targets:
        targets.extend(scan_target(raw, args.recursive))
    if not targets:
        die("没有找到任何目标")

    out_root = Path(args.output).expanduser()
    total = keys_total = 0
    bundle_mods: list[dict] = []
    for t in targets:
        ns_list = sorted({i.ns for i in t.items if i.locale == args.source_locale})
        if not ns_list:
            warn(f"{t.title} 里没有 {args.source_locale} 语言文件")
            continue
        base = out_root if len(targets) == 1 else out_root / t.path.stem
        for ns in ns_list:
            src = t.get(ns, args.source_locale)
            if src is None:
                continue
            raw_src = src.read()
            pairs = try_parse_json(raw_src, src.label)
            if pairs is None:
                continue
            title = ns
            if t.kind == "zip":
                with zipfile.ZipFile(t.path) as zf:
                    _mid, disp = mod_identity(zf)
                title = disp or ns

            done = None
            if args.missing:
                existing = t.get(ns, args.target_locale)
                if existing is not None:
                    done = try_parse_json(existing.read(), existing.label)
                    if done is None:
                        warn(f"{t.title}: 现有 {args.target_locale} 读不了，按没有处理（会全量导出）")
                else:
                    warn(f"{t.title}: {ns} 没有 {args.target_locale}，--missing 等同于全量")

            # 全局编号和原文一一对应：--missing / --chunk 之后编号仍是原来的位置，
            # 导入时按 en_us 的键顺序还原，不会错位。
            indexed = [(i, k, v) for i, (k, v) in enumerate(pairs.items(), 1)]
            if done is not None:
                indexed = [(i, k, v) for i, k, v in indexed if not str(done.get(k, "")).strip()]
            if args.dedupe:
                seen: set[str] = set()
                unique = []
                for i, k, v in indexed:
                    if v in seen:
                        continue
                    seen.add(v)
                    unique.append((i, k, v))
                indexed = unique

            if args.skip_trivial:
                skipped = [(k, v) for _i, k, v in indexed if _is_trivial(v)]
                if skipped:
                    print(f"  {c('[skip]', 'dim')} {ns}: 跳过 {len(skipped)} 条无需翻译的（纯符号/占位符）")
                indexed = [(i, k, v) for i, k, v in indexed if not _is_trivial(v)]

            if not indexed:
                ok(f"{t.title}: {ns} 没有待翻译条目")
                continue

            if args.format == "bundle":
                if t.kind != "zip":
                    warn(f"{t.title}: 翻译包只支持 jar，源码树请用 --format job")
                    continue
                bundle_mods.append({
                    "jar": str(t.path),
                    "namespace": ns,
                    "count": len(indexed),
                    "en_hash": hashlib.sha256(raw_src).hexdigest()[:12],
                    "entries": [{"id": i, "text": v} for i, _k, v in indexed],
                })
                keys_total += len(indexed)
                continue

            if args.format in {"json", "both"}:
                dest = base / "assets" / ns / "lang" / f"{args.target_locale}.json"
                if dest.exists() and not args.overwrite:
                    warn(f"已存在，跳过（--overwrite 覆盖）：{dest}")
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(dump_json({k: v for _i, k, v in indexed}))
                    total += 1
                    keys_total += len(indexed)
                    print(f"  {c('json', 'green')} {dest}  （{len(indexed)} 条）")

            if args.format not in {"txt", "id", "values", "job", "both"}:
                continue

            chunk = max(1, args.chunk) if args.chunk else 0
            parts = [indexed[i:i + chunk] for i in range(0, len(indexed), chunk)] if chunk else [indexed]
            for idx, part in enumerate(parts, 1):
                is_id = args.format == "id"
                is_values = args.format == "values"
                is_job = args.format == "job"
                if is_id:
                    name = f"{ns}.id.txt" if len(parts) == 1 else f"{ns}.id.part{idx:02d}.txt"
                elif is_values:
                    name = f"{ns}.values.txt" if len(parts) == 1 else f"{ns}.values.part{idx:02d}.txt"
                elif is_job:
                    name = f"{ns}.job.json" if len(parts) == 1 else f"{ns}.job.part{idx:02d}.json"
                else:
                    name = f"{ns}.txt" if len(parts) == 1 else f"{ns}.part{idx:02d}.txt"
                dest = base / name
                if dest.exists() and not args.overwrite:
                    warn(f"已存在，跳过（--overwrite 覆盖）：{dest}")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                part_tag = (idx, len(parts)) if len(parts) > 1 else None
                if is_id:
                    dest.write_bytes(render_id(
                        ns, [(i, v) for i, _k, v in part],
                        dst_locale=args.target_locale,
                        source_label=str(t.path),
                        part=part_tag,
                        dedupe=args.dedupe,
                    ))
                elif is_job:
                    dest.write_bytes(render_job(
                        ns, [(i, v) for i, _k, v in part],
                        dst_locale=args.target_locale,
                        source_label=str(t.path), part=part_tag,
                    ))
                elif is_values:
                    dest.write_bytes(render_values(
                        ns, [v for _i, _k, v in part],
                        dst_locale=args.target_locale, part=part_tag,
                    ))
                    side = dest.with_name(dest.name + ".ids")
                    side.write_text(
                        f"# ns={ns} count={len(part)}\n"
                        + "\n".join(str(i) for i, _k, _v in part) + "\n",
                        encoding="utf-8",
                    )
                else:
                    dest.write_bytes(render_txt(
                        ns, {k: v for _i, k, v in part},
                        src_locale=args.source_locale,
                        dst_locale=args.target_locale,
                        source_label=str(t.path),
                        mod_name=None if t.kind == "zip" else title,
                        part=part_tag,
                    ))
                total += 1
                keys_total += len(part)
                tag = f"（{idx}/{len(parts)}）" if len(parts) > 1 else ""
                label = "job" if is_job else ("values" if is_values else ("id" if is_id else "txt"))
                print(f"  {c(label, 'green')} {dest}{tag}  {len(part)} 条")

    if args.format == "bundle":
        if not bundle_mods:
            warn("没有待翻译条目，未生成翻译包")
            return 0
        dest = out_root
        if dest.suffix.lower() != ".json":
            dest = dest / "翻译包.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(render_bundle(bundle_mods, args.target_locale, args.source_locale))
        count = sum(len(m["entries"]) for m in bundle_mods)
        print(f"  {c('bundle', 'green')} {dest}  {len(bundle_mods)} 个模组 / {count} 条")
        ok(f"翻译包已生成：{dest}")
        print("把这个 JSON 提交到网页翻译，翻完用 import 导回：")
        print(f"  python3 {PROG} import \"{dest}\" -o <mods 目录> -y")
        return 0

    if args.prompt:
        out_root.mkdir(parents=True, exist_ok=True)
        prompt_path = out_root / "翻译要求.md"
        prompt_path.write_text(PROMPT_TEXT, encoding="utf-8")
        print(f"  {c('prompt', 'green')} {prompt_path}  （连同稿子一起发给模型）")

    ok(f"共导出 {total} 个文件、{keys_total} 条到 {out_root}")
    if total and args.format == "txt":
        print("省 token：--format id（去掉键名，约省一半）；--format values（纯译文行，最省）")
    if total:
        print("下一步：只改译文那一列，然后")
        print(f"  python3 {PROG} import <翻译稿> -o <jar 或源码目录> [--dry-run]")
    return 0


def _merge_order(en_order, existing: dict | None) -> list[str]:
    """已有译文的键顺序优先（便于 diff），新键按英文顺序补在后面。"""
    if not existing:
        return list(en_order)
    return list(existing) + [k for k in en_order if k not in existing]


def _drop_untranslated(pairs: dict, en: dict | None, existing: dict | None,
                       skip_same: bool) -> tuple[dict, int]:
    """合并时把「和原文一模一样」的条目不写入，避免把已有译文冲掉。"""
    if not skip_same or not existing or not en:
        return dict(pairs), 0
    kept, dropped = {}, 0
    for key, value in pairs.items():
        if key in en and key in existing and value.strip() == en[key].strip():
            dropped += 1
            continue
        kept[key] = value
    return kept, dropped


def _merge_pairs(pairs: dict, existing: dict | None, merge: bool) -> dict:
    if not merge or not existing:
        return dict(pairs)
    merged = dict(existing)
    merged.update(pairs)
    return merged


def _write_fs(tree: Target, ns: str, data: bytes, locale: str, dry_run: bool) -> bool:
    en = tree.get(ns, "en_us")
    if en is None:
        return False
    dest = en.path.parent / f"{locale}.json"  # type: ignore[union-attr]
    if dry_run:
        print(f"  [dry] 将写入 {dest}")
        return True
    write_atomic(dest, data)
    print(f"  {c('write', 'green')} {dest}  {len(json.loads(data))} 条")
    return True


def _import_bundles(args: argparse.Namespace, bundles: list[tuple[Path, dict]]) -> int:
    """把一个（或多个）翻译包 JSON 写回各自的 jar。"""
    dirs = [Path(p).expanduser() for p in args.output]
    if not dirs or not all(d.is_dir() for d in dirs):
        die("导入翻译包时 -o 必须是 mods 目录（翻译包里记录了 jar 文件名）")

    changed = errors = 0
    for path, data in bundles:
        print(c(path.name, "cyan"))
        locale = args.target_locale or str(data.get("locale") or "") or "zh_cn"
        src_locale = str(data.get("source") or "") or "en_us"
        print(f"  语言：{src_locale} → {locale}")
        for mod in data.get("mods", []):
            jar_name = str(mod.get("jar", ""))
            ns = str(mod.get("namespace", ""))
            entries = mod.get("entries") or []
            if not jar_name or not ns or not entries:
                warn(f"{path.name}: 有模组条目缺 jar/namespace/entries，跳过")
                errors += 1
                continue
            jar = None
            cand = Path(jar_name)
            root = data.get("root")
            if not cand.is_absolute() and root:
                cand = Path(root) / jar_name
            if cand.is_file():
                jar = cand
            if jar is None:
                for d in dirs:
                    if (d / jar_name).is_file():
                        jar = d / jar_name
                        break
            if jar is None:
                hits = [p for d in dirs for p in d.rglob(Path(jar_name).name)]
                if len(hits) == 1:
                    jar = hits[0]
            if jar is None:
                warn(f"找不到 {jar_name}（-o 目录里没有），跳过")
                errors += 1
                continue

            try:
                with zipfile.ZipFile(jar) as zf:
                    names = set(zf.namelist())
                    en_name = f"assets/{ns}/lang/{src_locale}.json"
                    if en_name not in names and src_locale != "en_us":
                        en_name = f"assets/{ns}/lang/en_us.json"
                    if en_name not in names:
                        warn(f"{jar.name}: 没有 {ns} 的 {src_locale} 原文，跳过")
                        errors += 1
                        continue
                    en_bytes = zf.read(en_name)
                    en = try_parse_json(en_bytes, en_name)
                    if en is None:
                        errors += 1
                        continue
                    order = list(en)
                    digest = hashlib.sha256(en_bytes).hexdigest()[:12]
                    if mod.get("en_hash") and mod["en_hash"] != digest:
                        warn(f"{jar.name}: 英文原文与导出时不同（模组更新过？），按编号写入，请核对")
                    pairs: dict[str, str] = {}
                    for e in entries:
                        try:
                            idx = int(e.get("id"))
                        except (TypeError, ValueError):
                            warn(f"{jar.name}: 有条目 id 不是整数，跳过该条")
                            continue
                        if idx < 1 or idx > len(order):
                            warn(f"{jar.name}: 编号 {idx} 超出范围（共 {len(order)} 条），跳过该条")
                            continue
                        pairs[order[idx - 1]] = str(e.get("text", ""))
                    existing_name = f"assets/{ns}/lang/{locale}.json"
                    existing = None
                    if existing_name in names:
                        try:
                            existing = parse_json(zf.read(existing_name), existing_name)
                        except L10nError as exc:
                            warn(f"{jar.name}: 现有 {locale} 读不了，按空处理（{exc}）")
                    incoming, dropped = _drop_untranslated(pairs, en, existing, args.skip_same)
                    if dropped:
                        print(f"  {c('[skip]', 'dim')} {jar.name}: 跳过 {dropped} 条与原文相同的")
                    merged = _merge_pairs(incoming, existing, args.merge)
                    out, warns = assemble_lang(
                        merged,
                        order=_merge_order(order, existing if args.merge else None),
                        en=en, fill_missing=args.fill_missing,
                        keep_extra=True if existing else args.keep_extra,
                        label=f"{ns}: ",
                    )
                    for w in warns:
                        warn(f"{jar.name}: {w}")
            except zipfile.BadZipFile:
                fail(f"{jar} 不是有效的 jar")
                errors += 1
                continue

            res = patch_jar(
                jar, {ns: (out, path.name)}, locale,
                dry_run=args.dry_run, backup=not args.no_backup,
                strip_sig=not args.keep_signature, nested=args.nested, force=args.force,
            )
            for exc in res["errors"]:
                fail(f"{jar.name}: {exc}")
                errors += 1
            for w in res["warnings"]:
                warn(f"{jar.name}: {w}")
            if res["changed"]:
                changed += 1
                ok(f"{jar.name}: 写入 {len(res['injected'])} 个文件"
                   + (f"，备份 {res['backup'].name}" if res["backup"] else ""))
            elif res["planned"]:
                print(f"  {c('[dry]', 'cyan')} {jar.name}: 将写入 {len(res['planned'])} 个文件")
            elif res["same"]:
                print(f"  {c('[skip]', 'dim')} {jar.name}: 已是最新")

    print()
    ok(f"完成：{changed} 个 jar 已更新，{errors} 个错误")
    return 0 if errors == 0 else 1


def cmd_import(args: argparse.Namespace) -> int:
    ids_path = Path(args.ids).expanduser() if args.ids else None
    sources = [Path(p) for p in args.translations]
    bundles = []
    for p in sources:
        if p.suffix.lower() == ".json" and p.is_file():
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if looks_like_bundle(obj):
                bundles.append((p, obj))
    if bundles:
        return _import_bundles(args, bundles)
    if args.target_locale is None:
        args.target_locale = "zh_cn"
    stdin_texts: dict[str, Draft] = {}
    if any(str(p) == "-" for p in sources):
        stdin_texts = load_stdin_draft(args.namespace, ids_path)
        sources = [p for p in sources if str(p) != "-"]
    texts = load_text_sources(sources, args.namespace, ids_path) if sources else {}
    for ns, draft in stdin_texts.items():
        if ns in texts:
            texts[ns].merge(draft)
        else:
            texts[ns] = draft
    if not texts:
        die("没有读到任何稿件")
    if args.target_locale == "en_us":
        die("目标语言不能是 en_us")

    out_json: list[Path] = []
    targets: list[Target] = []
    for raw in args.output:
        p = Path(raw).expanduser()
        if p.suffix.lower() == ".json":
            out_json.append(p)
        elif p.exists():
            targets.extend(scan_target(p, args.recursive))
        else:
            die(f"输出目标不存在：{p}（jar 需已存在；只想要 json 请写 xxx.json）")

    if out_json:
        if len(out_json) > 1 or len(texts) > 1:
            die("写 .json 时一次只能一个命名空间、一个输出文件")
        ns = next(iter(texts))
        pairs = texts[ns].resolve(None)
        data, warns = assemble_lang(pairs, order=None, en=None,
                                    fill_missing=args.fill_missing,
                                    keep_extra=args.keep_extra, label=f"{ns}: ")
        for w in warns:
            warn(w)
        if args.dry_run:
            print(f"[dry] 将写入 {out_json[0]}（{len(pairs)} 条）")
            return 0
        write_atomic(out_json[0], data)
        ok(f"已写出 {out_json[0]}（{len(pairs)} 条）")
        return 0

    if not targets:
        die("没有输出目标：用 -o 指定 jar、jar 目录、源码目录或 .json")

    zip_targets = [t for t in targets if t.kind == "zip"]
    fs_targets = [t for t in targets if t.kind == "fs"]
    if not args.dry_run and not args.yes and sys.stdin.isatty() and len(zip_targets) > 1:
        answer = input(f"将修改 {len(zip_targets)} 个 jar（自动备份），继续？[y/N] ").strip().lower()
        if answer not in {"y", "yes", "是"}:
            die("已取消", 0)

    changed = errors = no_match = 0

    # ---- 源码树
    for tree in fs_targets:
        print(c(tree.title, "cyan"))
        matched = False
        for ns, draft in sorted(texts.items()):
            en = tree.get(ns, "en_us")
            if en is None:
                print(f"  {c('[skip]', 'dim')} {ns}（源码树里没有 {ns} 的 en_us.json）")
                continue
            matched = True
            en_pairs = try_parse_json(en.read(), en.label)
            if en_pairs is None:
                errors += 1
                continue
            try:
                pairs = draft.resolve(en_pairs)
            except L10nError as exc:
                fail(str(exc))
                errors += 1
                continue
            existing_item = tree.get(ns, args.target_locale)
            existing = None
            if existing_item is not None:
                try:
                    existing = parse_json(existing_item.read(), existing_item.label)
                except L10nError as exc:
                    warn(f"{ns}: 现有 {args.target_locale} 读不了，按空处理（{exc}）")
            incoming, dropped = _drop_untranslated(pairs, en_pairs, existing, args.skip_same)
            if dropped:
                print(f"  {c('[skip]', 'dim')} {ns}: 跳过 {dropped} 条与原文相同的（视为未翻译）")
            merged = _merge_pairs(incoming, existing, args.merge)
            data, warns = assemble_lang(
                merged, order=_merge_order(list(en_pairs), existing if args.merge else None),
                en=en_pairs, fill_missing=args.fill_missing,
                keep_extra=args.keep_extra or bool(existing and args.merge),
                label=f"{ns}: ",
            )
            for w in warns:
                warn(w)
            if _write_fs(tree, ns, data, args.target_locale, args.dry_run):
                changed += 1
        if not matched:
            warn(f"{tree.title}: 稿子的命名空间 {', '.join(texts)} 都没匹配上；"
                 f"这里有 {', '.join(tree.namespaces()) or '（无）'}；单文件请用 --namespace 指定")

    # ---- jar
    for jar in zip_targets:
        if not jar.can_write:
            warn(f"{jar.path} 不是 .jar，跳过写入")
            continue
        try:
            with zipfile.ZipFile(jar.path) as zf:
                names = set(zf.namelist())
                namespaces = {
                    n.split("/")[1] for n in names
                    if n.startswith("assets/") and n.count("/") >= 2
                }
                todo = [ns for ns in sorted(texts) if ns in namespaces]
                if not todo:
                    no_match += 1
                    continue
                trans: dict[str, tuple[bytes, str]] = {}
                print(c(jar.title, "cyan"))
                for ns in todo:
                    draft = texts[ns]
                    en_name = f"assets/{ns}/lang/en_us.json"
                    en = None
                    if en_name in names:
                        en = try_parse_json(zf.read(en_name), f"{jar.title}:{en_name}")
                        if en is None:
                            errors += 1
                            continue
                    try:
                        pairs = draft.resolve(en)
                    except L10nError as exc:
                        fail(f"{jar.title}: {exc}")
                        errors += 1
                        continue
                    existing_name = f"assets/{ns}/lang/{args.target_locale}.json"
                    existing = None
                    if existing_name in names:
                        try:
                            existing = parse_json(zf.read(existing_name), f"{jar.title}:{existing_name}")
                        except L10nError as exc:
                            warn(f"{jar.title}: 现有 {args.target_locale} 读不了，按空处理（{exc}）")
                    incoming, dropped = _drop_untranslated(pairs, en, existing, args.skip_same)
                    if dropped:
                        print(f"  {c('[skip]', 'dim')} {ns}: 跳过 {dropped} 条与原文相同的（视为未翻译）")
                    merged = _merge_pairs(incoming, existing, args.merge)
                    data, warns = assemble_lang(
                        merged,
                        order=_merge_order(list(en), existing if args.merge else None) if en else None,
                        en=en, fill_missing=args.fill_missing,
                        keep_extra=args.keep_extra or bool(existing and args.merge),
                        label=f"{ns}: ",
                    )
                    for w in warns:
                        warn(w)
                    trans[ns] = (data, f"{draft.label} → {ns}")
                    print(f"  组装 {ns}: {len(merged)} 条")
        except zipfile.BadZipFile:
            fail(f"{jar.path} 不是有效的 jar")
            errors += 1
            continue

        if not trans:
            print(f"  {c('[skip]', 'dim')} 没有匹配的命名空间")
            warn(f"{jar.title}: 稿子的命名空间 {', '.join(texts)} 都没匹配上；"
                 f"jar 里有 {', '.join(jar.namespaces()) or '（无）'}；单文件请用 --namespace 指定")
            continue

        res = patch_jar(
            jar.path, trans, args.target_locale,
            dry_run=args.dry_run, backup=not args.no_backup,
            strip_sig=not args.keep_signature, nested=args.nested, force=args.force,
        )
        for exc in res["errors"]:
            fail(f"{jar.path.name}: {exc}")
            errors += 1
        for w in res["warnings"]:
            warn(f"{jar.path.name}: {w}")
        if res["changed"]:
            changed += 1
            ok(f"{jar.path.name}: 已写入 {len(res['injected'])} 个文件"
               + (f"，备份 {res['backup'].name}" if res["backup"] else ""))
            for item in res["nested"]:
                print(f"      嵌套 {item}")
        elif res["planned"]:
            print(f"  {c('[dry]', 'cyan')} 将写入 {len(res['planned'])} 个文件")
        elif res["same"]:
            print(f"  {c('[skip]', 'dim')} 已是最新")

    if no_match:
        print(f"{c('[skip]', 'dim')} {no_match} 个 jar 没有匹配的稿件（命名空间对不上）")
    print()
    ok(f"完成：{changed} 处已更新，{errors} 个错误")
    return 0 if errors == 0 else 1


def load_translations(source: Path, locale: str, namespace: str | None) -> dict[str, tuple[bytes, str]]:
    """读取现成翻译（资源包 / 目录 / 源码树 / 单个 json），返回 {ns: (字节, 来源)}。"""
    result: dict[str, tuple[bytes, str]] = {}

    def add(ns: str, data: bytes, label: str, where: str) -> None:
        data = normalize_lang_bytes(data)
        if try_parse_json(data, where) is None:
            return
        if ns in result:
            raise L10nError(f"{ns} 的翻译出现了两次：{result[ns][1]} 与 {label}")
        result[ns] = (data, label)

    if source.is_dir():
        items = [i for i in scan_fs(source) if i.locale == locale]
        if not items:
            raise L10nError(f"{source} 下没有 assets/<ns>/lang/{locale}.json")
        for item in items:
            add(item.ns, item.read(), item.label, item.label)
        return result

    if source.is_file() and source.suffix.lower() in {".zip", ".jar"}:
        with zipfile.ZipFile(source) as zf:
            hits = [(ns, n) for ns, loc, n in lang_entries(zf) if loc == locale]
            if not hits:
                raise L10nError(f"{source} 里没有 {locale} 语言文件（检查拼写）")
            for ns, name in hits:
                add(ns, zf.read(name), f"{source.name}:{name}", f"{source.name}:{name}")
        return result

    if source.is_file() and source.suffix.lower() == ".json":
        if not namespace:
            raise L10nError("给单个 json 时必须用 --namespace 指定命名空间")
        add(namespace, source.read_bytes(), str(source), str(source))
        return result

    raise L10nError(f"看不懂的翻译来源：{source}")


def cmd_apply(args: argparse.Namespace) -> int:
    trans = load_translations(Path(args.source).expanduser(), args.locale, args.namespace)
    targets: list[Target] = []
    for raw in args.targets:
        targets.extend(scan_target(raw, args.recursive))
    if not targets:
        die("没有找到任何目标")

    zip_targets = [t for t in targets if t.kind == "zip"]
    fs_targets = [t for t in targets if t.kind == "fs"]
    if not args.dry_run and not args.yes and sys.stdin.isatty() and len(zip_targets) > 1:
        answer = input(f"将修改 {len(zip_targets)} 个 jar（自动备份），继续？[y/N] ").strip().lower()
        if answer not in {"y", "yes", "是"}:
            die("已取消", 0)

    changed = errors = 0
    for tree in fs_targets:
        print(c(tree.title, "cyan"))
        for ns, (data, label) in sorted(trans.items()):
            pairs = parse_json(data, label)
            en = tree.get(ns, "en_us")
            en_pairs = try_parse_json(en.read(), en.label) if en else None
            existing_item = tree.get(ns, args.locale)
            existing = None
            if existing_item is not None:
                try:
                    existing = parse_json(existing_item.read(), existing_item.label)
                except L10nError as exc:
                    warn(f"{ns}: 现有 {args.locale} 读不了，按空处理（{exc}）")
            incoming, dropped = _drop_untranslated(pairs, en_pairs, existing, args.skip_same)
            if dropped:
                print(f"  {c('[skip]', 'dim')} {ns}: 跳过 {dropped} 条与原文相同的（视为未翻译）")
            merged = _merge_pairs(incoming, existing, args.merge)
            out, warns = assemble_lang(
                merged,
                order=_merge_order(list(en_pairs), existing if args.merge else None) if en_pairs else None,
                en=en_pairs, keep_extra=True, label=f"{ns}: ",
            )
            for w in warns:
                warn(w)
            if en is None:
                warn(f"{ns}: 源码树里没有 en_us.json，按译文的键顺序写出")
                if not args.dry_run:
                    dest = tree.path / "assets" / ns / "lang" / f"{args.locale}.json"
                    write_atomic(dest, out)
                changed += 1
            elif _write_fs(tree, ns, out, args.locale, args.dry_run):
                changed += 1

    for jar in zip_targets:
        res = patch_jar(
            jar.path, trans, args.locale,
            dry_run=args.dry_run, backup=not args.no_backup,
            strip_sig=not args.keep_signature, nested=args.nested, force=args.force,
        )
        for exc in res["errors"]:
            fail(f"{jar.path.name}: {exc}")
            errors += 1
        for w in res["warnings"]:
            warn(f"{jar.path.name}: {w}")
        if res["changed"]:
            changed += 1
            ok(f"{jar.path.name}: 注入 {len(res['injected'])} 个文件"
               + (f"，备份 {res['backup'].name}" if res["backup"] else ""))
            for item in res["nested"]:
                print(f"      嵌套 {item}")
        elif res["planned"]:
            print(f"{c('[dry]', 'cyan')} {jar.path.name}: 将注入 {len(res['planned'])} 个文件")
        elif res["same"]:
            print(f"{c('[skip]', 'dim')} {jar.path.name}: 已是最新")
        elif res["skipped"]:
            print(f"{c('[skip]', 'dim')} {jar.path.name}: {', '.join(res['skipped'])}")

    print()
    ok(f"完成：{changed} 处已更新，{errors} 个错误")
    return 0 if errors == 0 else 1


def cmd_check(args: argparse.Namespace) -> int:
    drafts: dict[str, Draft] | None = None
    if args.source:
        src = Path(args.source).expanduser()
        if str(args.source) == "-":
            drafts = load_stdin_draft(args.namespace, Path(args.ids).expanduser() if args.ids else None)
        elif src.is_dir() or (src.is_file() and src.suffix.lower() in {".txt", ".json"}):
            drafts = load_text_sources([src], args.namespace,
                                       Path(args.ids).expanduser() if args.ids else None)
        else:
            raw = load_translations(src, args.locale, args.namespace)
            drafts = {
                ns: Draft(ns=ns, pairs=parse_json(data, label), labels=[label])
                for ns, (data, label) in raw.items()
            }

    targets: list[Target] = []
    for raw_target in args.targets:
        targets.extend(scan_target(raw_target, args.recursive))
    if not targets:
        die("没有找到任何目标")

    problems = 0
    for t in targets:
        print(c(t.title, "cyan"))
        entries: list[tuple[str, dict]] = []
        if drafts is None:
            for item in t.items:
                if item.locale != args.locale:
                    continue
                try:
                    entries.append((item.ns, parse_json(item.read(), item.label)))
                except L10nError as exc:
                    fail(str(exc))
                    problems += 1
            if not entries:
                warn(f"没有 {args.locale} 语言文件可查（先 export / import，或 apply 灌入）")
                continue
        else:
            for ns, draft in sorted(drafts.items()):
                en_item = t.get(ns, "en_us")
                if en_item is None:
                    warn(f"{ns}: 目标里没有 en_us.json，无法对比")
                    continue
                try:
                    entries.append((ns, draft.resolve(parse_json(en_item.read(), en_item.label))))
                except L10nError as exc:
                    fail(str(exc))
                    problems += 1

        touched = False
        for ns, pairs in entries:
            src_item = t.get(ns, "en_us")
            if src_item is None:
                warn(f"{ns}: 没有 en_us.json，无法对比")
                continue
            en = try_parse_json(src_item.read(), src_item.label)
            if en is None:
                problems += 1
                continue
            issues = compare_translation(ns, en, pairs)
            same = [k for k in en if k in pairs and pairs[k].strip() == en[k].strip() and pairs[k].strip()]
            touched = True
            if same:
                msg = f"{ns}: {len(same)} 条与原文相同（可能没翻）：{', '.join(same[:3])}"
                if args.strict:
                    problems += 1
                    warn(msg)
                else:
                    print(f"  {c('[info]', 'dim')} {msg}")
            if issues:
                problems += len(issues)
                for issue in issues:
                    warn(issue)
            elif not same:
                ok(f"{ns}: 完整（{len(pairs)} 条，键与占位符一致）")
        if not touched:
            warn("没有可对比的命名空间")
    return 0 if problems == 0 else 1


def cmd_status(args: argparse.Namespace) -> int:
    """批量看一个文件夹 / 源码库里每个 jar 的汉化进度。"""
    targets: list[Target] = []
    for raw in args.targets:
        targets.extend(scan_target(raw, args.recursive))
    if not targets:
        die("没有找到任何目标")

    rows = []
    for t in targets:
        for ns in t.namespaces():
            en_item = t.get(ns, "en_us")
            if en_item is None:
                continue
            try:
                en = parse_json(en_item.read(), en_item.label)
            except L10nError as exc:
                warn(str(exc))
                continue
            zh_item = t.get(ns, args.locale)
            try:
                zh = parse_json(zh_item.read(), zh_item.label) if zh_item else {}
            except L10nError as exc:
                warn(str(exc))
                zh = {}
            done = sum(1 for k in en if k in zh and zh[k].strip())
            rows.append({
                "target": t.title,
                "path": str(t.path),
                "namespace": ns,
                "total": len(en),
                "done": done,
                "missing": len(en) - done,
            })

    if not rows:
        die("这些目标里没有 en_us.json")
    rows.sort(key=lambda r: (-r["missing"], r["target"]))

    if args.json:
        json.dump(rows, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return 0

    width = max(len(r["target"]) for r in rows)
    for r in rows:
        pct = 100 * r["done"] // r["total"] if r["total"] else 100
        bar = "#" * (pct // 10) + "-" * (10 - pct // 10)
        mark = c("  ✔", "green") if r["missing"] == 0 else ""
        print(
            f"{r['target']:<{width}}  {r['namespace']:<22} "
            f"{r['done']:>4}/{r['total']:<4} [{bar}] {pct:>3}%  "
            f"{r['missing']:>4} 待译{mark}"
        )

    total = sum(r["total"] for r in rows)
    done = sum(r["done"] for r in rows)
    print()
    ok(f"{len(rows)} 个语言文件，已译 {done}/{total}（{100 * done // total if total else 100}%），还差 {total - done} 条")
    if total > done:
        print(f"  批量导出：python3 {PROG} export <目录> -o 待翻译 --missing --format values --prompt")
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    src = Path(args.dir).expanduser()
    if not src.is_dir():
        die(f"不是目录：{src}")
    fmt = args.format
    if fmt is None:
        if not args.mc_version:
            die("请用 --format 指定 pack_format，或用 --mc-version 指定版本（支持："
                + "、".join(sorted(PACK_FORMATS)) + "）")
        fmt = PACK_FORMATS.get(args.mc_version)
        if fmt is None:
            die(f"不认识版本 {args.mc_version}，请直接用 --format 指定（如 34）")
    if not (src / "assets").is_dir():
        warn(f"{src} 里没有 assets/ 目录，确定这是翻译目录树吗？")

    out = Path(args.output).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    meta = {"pack": {"pack_format": fmt, "description": args.description}}
    files, ignored = [], 0
    for p in sorted(src.rglob("*")):
        if not p.is_file() or p.name == "pack.mcmeta" or p.name == "pack.png":
            continue
        rel = os.path.relpath(p, src).replace("\\", "/")
        m = LANG_RE.match(rel)
        if m and (not args.locale or m.group(2) == args.locale):
            files.append(p)
        else:
            ignored += 1
    if not files:
        die(f"{src} 里没有 assets/<ns>/lang/*.json，打包会得到空资源包")
    if ignored:
        warn(f"忽略 {ignored} 个非语言文件（资源包只打包 assets/<ns>/lang/*.json）")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pack.mcmeta", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
        icon = Path(args.icon).expanduser() if args.icon else (src / "pack.png")
        if icon.is_file():
            zf.write(icon, "pack.png")
        elif args.icon:
            warn(f"图标不存在：{icon}")
        for f in files:
            if f.name == "pack.png":
                continue
            zf.writestr(os.path.relpath(f, src), f.read_bytes())
    ok(f"已生成 {out}（pack_format={fmt}，{len(files) + 1} 个文件，{out.stat().st_size} 字节）")
    return 0


# ================================================================ CLI

def build_parser() -> argparse.ArgumentParser:
    epilog = """\
两步走示例
----------
  export ./MyMod -o 待翻译 --missing --chunk 200   # ① 导出没翻的，每卷 200 条
  export ./MyMod -o 待翻译 --missing --format id   # ① 更省 token：去掉键名
  export ./MyMod -o 待翻译 --missing --format values --prompt  # ① 最省：只发译文行
  import 待翻译/*.txt -o ./MyMod                   # ② 翻完组装写回（先 --dry-run）

其它
----
  apply  现成 zh_cn.json / 汉化包直接灌进 jar 或源码树
  check  只校验，不改文件
  pack   把 assets/ 目录打成资源包 zip
  list   列出语言文件
"""
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Minecraft 模组语言文件通用工具：导出给 AI 的翻译稿 / 组装译文写回 jar 或源码树 / 打包资源包",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=epilog,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="列出语言文件与模组名")
    p.add_argument("targets", nargs="+", help="源码目录 / jar / zip")
    p.add_argument("-r", "--recursive", action="store_true", help="目录下递归找 jar")
    p.add_argument("--locale", help="只看某个语言，如 zh_cn")
    p.add_argument("-v", "--verbose", action="store_true", help="显示源码树里的相对路径")
    p.add_argument("--json", action="store_true", help="JSON 输出")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("export", help="① 导出翻译稿（txt 给 AI，或 json 结构）")
    p.add_argument("targets", nargs="+", help="源码目录 / jar / zip")
    p.add_argument("-o", "--output", default="lang_export", help="输出目录，默认 lang_export")
    p.add_argument("-r", "--recursive", action="store_true")
    p.add_argument("--format", choices=["txt", "id", "values", "job", "bundle", "json", "both"], default="txt",
                   help="txt=键 = 值；id=编号|原文；values=纯译文行；job=单模组 JSON；bundle=所有模组合成一个 JSON（网页翻译）；json=资源包结构；both=txt+json")
    p.add_argument("--compact", dest="format", action="store_const", const="id",
                   help="同 --format id")
    p.add_argument("--dedupe", action="store_true",
                   help="相同原文只导出一次（配合 id 格式，省得更多）")
    p.add_argument("--skip-trivial", action="store_true",
                   help="跳过纯数字/纯符号/只有占位符的条目（译了也和原文一样）")
    p.add_argument("--prompt", action="store_true",
                   help="额外生成「翻译要求.md」，压掉模型的编号和解释性输出")
    p.add_argument("--source-locale", default="en_us", help="从哪个语言导出，默认 en_us")
    p.add_argument("--target-locale", default="zh_cn", help="目标语言，默认 zh_cn")
    p.add_argument("--missing", action="store_true", help="只导目标语言里还缺/为空的键（增量翻译）")
    p.add_argument("--chunk", type=int, default=0, help="每 N 条分一卷，如 200（0=不分卷）")
    p.add_argument("--overwrite", action="store_true", help="覆盖已存在的输出文件")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("import", help="② 把译文组装成 JSON 并写入（jar / 源码树 / json）")
    p.add_argument("translations", nargs="+", help="翻译稿：txt / json / 目录 / zip")
    p.add_argument("-o", "--output", nargs="+", required=True,
                   help="输出：jar、jar 目录、源码目录，或 xxx.json（只生成 JSON）")
    p.add_argument("-r", "--recursive", action="store_true", help="输出目录递归找 jar")
    p.add_argument("--namespace", help="稿子里没有命名空间时手动指定")
    p.add_argument("--ids", help="values 稿改名后，手动指定配套的 .ids 旁注文件")
    p.add_argument("--target-locale", default="zh_cn", help="写入的语言文件名，默认 zh_cn")
    p.add_argument("--fill-missing", action="store_true", help="缺的条目用英文占位（默认不写）")
    p.add_argument("--keep-extra", action="store_true", help="保留原文里没有的多余键")
    p.add_argument("--no-merge", dest="merge", action="store_false", help="不合并已有译文，整份替换")
    p.add_argument("--keep-same", dest="skip_same", action="store_false",
                   help="合并时保留与原文相同的译文（默认跳过，防止冲掉已有中文）")
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不改文件")
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--keep-signature", action="store_true")
    p.add_argument("--nested", action="store_true", help="连嵌套 jar（jarjar）一起处理")
    p.add_argument("--force", action="store_true", help="内容相同也重写")
    p.add_argument("-y", "--yes", action="store_true", help="批量修改不再询问")
    p.set_defaults(func=cmd_import, merge=True, skip_same=True)

    p = sub.add_parser("apply", help="现成 zh_cn.json / 汉化包直接灌进 jar 或源码树")
    p.add_argument("source", help="资源包 zip / 目录 / 源码树 / 单个 json")
    p.add_argument("targets", nargs="+", help="jar / jar 目录 / 源码目录")
    p.add_argument("-r", "--recursive", action="store_true")
    p.add_argument("--locale", default="zh_cn")
    p.add_argument("--namespace", help="源是单个 json 时必填")
    p.add_argument("--no-merge", dest="merge", action="store_false", help="不合并已有译文")
    p.add_argument("--keep-same", dest="skip_same", action="store_false",
                   help="合并时保留与原文相同的译文（默认跳过）")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--keep-signature", action="store_true")
    p.add_argument("--nested", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(func=cmd_apply, merge=True, skip_same=True)

    p = sub.add_parser("check", help="对比译文与原文，报告缺键 / 多余键 / 占位符问题")
    p.add_argument("source", nargs="?", help="翻译稿 txt/json、资源包或源码树；省略则检查目标里现有的译文")
    p.add_argument("targets", nargs="+", help="jar / 目录 / 源码树")
    p.add_argument("-r", "--recursive", action="store_true")
    p.add_argument("--locale", default="zh_cn", help="被检查的译文语言，默认 zh_cn")
    p.add_argument("--namespace")
    p.add_argument("--ids", help="values 稿的 .ids 旁注文件")
    p.add_argument("--strict", action="store_true", help="把「与原文相同」也算作问题（退出码 1）")
    p.set_defaults(func=cmd_check)

    for name, func_, hlp in (
        ("autopack", cmd_autopack, "一键：扫描 ./mods 并导出 翻译包/翻译包.json"),
        ("autoapply", cmd_autoapply, "一键：把 翻译包/翻译包.json 写回 ./mods"),
    ):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--dir", default=".", help="整合包根目录，默认当前目录")
        p.add_argument("--target-locale", default=None, help="目标语言，默认 zh_cn / 读翻译包里的")
        p.add_argument("--source-locale", default="en_us", help="原文语言，默认 en_us")
        if name == "autoapply":
            p.add_argument("--dry-run", action="store_true", help="只预演不写")
        p.set_defaults(func=func_)

    p = sub.add_parser("status", help="批量看目录里每个 jar 的汉化进度")
    p.add_argument("targets", nargs="+", help="jar 目录 / jar / 源码目录")
    p.add_argument("-r", "--recursive", action="store_true")
    p.add_argument("--locale", default="zh_cn", help="目标语言，默认 zh_cn")
    p.add_argument("--json", action="store_true", help="JSON 输出")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("pack", help="把翻译目录打成资源包 zip")
    p.add_argument("dir", help="含 assets/<命名空间>/lang/xx.json 的目录")
    p.add_argument("-o", "--output", default="汉化资源包.zip")
    p.add_argument("--mc-version", help="游戏版本，如 1.21.1")
    p.add_argument("--format", type=int, help="直接指定 pack_format（如 34）")
    p.add_argument("--description", default="汉化资源包")
    p.add_argument("--locale", help="只打包某个语言，如 zh_cn（默认全部）")
    p.add_argument("--icon", help="pack.png 图标路径（默认用目录里的 pack.png）")
    p.set_defaults(func=cmd_pack)

    return parser


def _export_namespace(base: Path, out: Path, args) -> argparse.Namespace:
    return argparse.Namespace(
        targets=[str(base / "mods")],
        recursive=True,
        output=str(out),
        format="bundle",
        source_locale=getattr(args, "source_locale", "en_us") or "en_us",
        target_locale=args.target_locale or "zh_cn",
        missing=True,
        chunk=0,
        dedupe=False,
        skip_trivial=False,
        prompt=False,
        overwrite=True,
    )


def _import_namespace(bundle: Path, base: Path, args) -> argparse.Namespace:
    return argparse.Namespace(
        translations=[str(bundle)],
        output=[str(base / "mods")],
        namespace=None,
        ids=None,
        target_locale=args.target_locale,
        fill_missing=False,
        keep_extra=False,
        merge=True,
        skip_same=True,
        dry_run=args.dry_run,
        no_backup=False,
        keep_signature=False,
        nested=False,
        force=False,
        yes=True,
        recursive=True,
        json=False,
    )


def cmd_autopack(args: argparse.Namespace) -> int:
    """双击脚本调用：扫描 ./mods，导出 翻译包/翻译包.json。"""
    base = Path(args.dir).expanduser().resolve()
    mods = base / "mods"
    if not mods.is_dir():
        die(f"{base} 下没有 mods 文件夹；请把脚本、mod_l10n.py 和 mods 放在同一个目录")
    out = base / "翻译包" / "翻译包.json"
    code = cmd_export(_export_namespace(base, out, args))
    if code == 0 and out.is_file():
        print()
        print(f"下一步：打开 {out}，把文件内容提交到网页翻译。")
        print("翻完放回原处，再运行「一键导入译文」。")
    return code


def cmd_autoapply(args: argparse.Namespace) -> int:
    """双击脚本调用：把 ./翻译包/翻译包.json 写回 ./mods。"""
    base = Path(args.dir).expanduser().resolve()
    bundle = base / "翻译包" / "翻译包.json"
    if not bundle.is_file():
        die(f"没找到 {bundle}；请先运行「一键导出翻译包」")
    if not (base / "mods").is_dir():
        die(f"{base} 下没有 mods 文件夹")
    return cmd_import(_import_namespace(bundle, base, args))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except L10nError as exc:
        die(str(exc), 1)
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
