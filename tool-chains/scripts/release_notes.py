#!/usr/bin/env python3
"""Generate GitHub Release notes for SEU-Sharing category packages.

The notes include the update summary, changed category/course scope, the
original commit, provenance parsed from changed SOURCE.md files, and thanks
to upstream authors and the contributor.

Only the Python standard library and the GitHub CLI (`gh`) are required.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

SLUGS = (
    "jiruanzhi", "wangan", "dianziyuxinxi", "wuli", "shuxue", "jixie",
    "zidonghua", "jichengdianlu", "nenghuan", "mayuan", "dianqi", "tongshi",
    "waiguoyu", "jiaowuchu", "yanjiushengyuan", "faxueyuan", "gongjuyumuban",
)

CATEGORY_ORDER = (
    "计软智", "网安", "电子与信息", "物理", "数学", "机械", "自动化",
    "集成电路", "能环", "马院", "电气", "通识", "外国语", "教务处",
    "研究生院", "法学院", "工具与模板",
)

METADATA_NAMES = {
    "readme.md", "readme--sources.md", "readme.upstream.md", "source.md",
}

STATUS_LABELS = {
    "added": "新增",
    "modified": "修改",
    "removed": "删除",
    "renamed": "重命名",
    "copied": "复制",
    "changed": "变更",
}


def run_gh(*args: str) -> str:
    proc = subprocess.run(
        ["gh", *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


def gh_json(endpoint: str):
    return json.loads(run_gh("api", endpoint))


def gh_file_text(repo: str, sha: str, path: str) -> str:
    payload = gh_json(f"repos/{repo}/contents/{quote(path, safe='/')}?ref={sha}")
    content = payload.get("content", "")
    return base64.b64decode(content).decode("utf-8", errors="replace")


def parse_source_marker(text: str) -> dict[str, str]:
    source: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("- 上游："):
            source["upstream"] = line.split("：", 1)[1].strip()
        elif line.startswith("- 作者 / 版权：") or line.startswith("- 作者/版权："):
            value = line.split("：", 1)[1].split("；", 1)[0].strip().strip("`")
            if value:
                source["author"] = value
        elif line.startswith("- 许可："):
            value = line.split("：", 1)[1].strip()
            match = re.match(r"\[([^\]]+)\]\([^)]+\)", value)
            source["license"] = match.group(1) if match else value.split("（", 1)[0].strip()
    return source


def format_author(commit: dict) -> str:
    author = commit.get("author") or {}
    login = author.get("login")
    if login:
        return f"[@{login}](https://github.com/{login})"
    return (commit.get("commit", {}).get("author", {}).get("name") or "未知提交者").strip()


def repo_owner_login(repo: str) -> str:
    data = gh_json(f"repos/{repo}") or {}
    return str((data.get("owner") or {}).get("login") or "").casefold()


def commit_author_login(commit: dict) -> str:
    author = commit.get("author") or {}
    login = author.get("login")
    if login:
        return str(login).casefold()
    return str((commit.get("commit", {}).get("author", {}).get("name") or "")).casefold()


def collect_sources(repo: str, sha: str, files: list[dict]) -> list[dict[str, str]]:
    sources: OrderedDict[str, dict[str, str]] = OrderedDict()
    for item in files:
        filename = item.get("filename", "")
        if Path(filename).name.lower() != "source.md":
            continue
        try:
            parsed = parse_source_marker(gh_file_text(repo, sha, filename))
        except Exception as exc:  # pragma: no cover - network fallback
            print(f"warning: failed to read {filename}: {exc}", flush=True)
            continue
        upstream = parsed.get("upstream", "").strip()
        if upstream and upstream not in sources:
            sources[upstream] = parsed
    return list(sources.values())


def collect_course_scope(files: list[dict]) -> list[tuple[str, str, Counter, list[str]]]:
    groups: dict[tuple[str, str], dict] = {}
    for item in files:
        filename = item.get("filename", "")
        parts = filename.split("/")
        if len(parts) < 4 or parts[0] != "Course-Sharing":
            continue
        category, course = parts[1], parts[2]
        relative = "/".join(parts[3:])
        group = groups.setdefault(
            (category, course),
            {"statuses": Counter(), "data_dirs": []},
        )
        status = item.get("status", "modified")
        group["statuses"][status] += 1
        if Path(relative).name.lower() not in METADATA_NAMES:
            parent = str(Path(relative).parent).replace("\\", "/")
            if parent == ".":
                parent = "课程根"
            group["data_dirs"].append(parent)

    def order_key(key: tuple[str, str]) -> tuple[int, str]:
        category, course = key
        index = CATEGORY_ORDER.index(category) if category in CATEGORY_ORDER else len(CATEGORY_ORDER)
        return index, course

    result = []
    for category, course in sorted(groups, key=order_key):
        group = groups[(category, course)]
        data_dirs = sorted(set(group["data_dirs"]))
        result.append((category, course, group["statuses"], data_dirs))
    return result


def render_scope(files: list[dict], categories: list[str]) -> str:
    scope = collect_course_scope(files)
    if not scope:
        category_text = "、".join(categories) if categories else "无"
        return f"- 本次重打包分类：{category_text}（提交文件清单未包含 `Course-Sharing/<分类>/<课程>/` 差异）"
    lines = []
    for category, course, statuses, data_dirs in scope:
        status_text = "、".join(
            f"{STATUS_LABELS.get(status, status)} {count}"
            for status, count in statuses.items()
            if count
        )
        line = f"- **{category} / {course}**：{status_text}"
        if data_dirs:
            shown = data_dirs[:5]
            dirs = "、".join(f"`{item}`" for item in shown)
            if len(data_dirs) > len(shown):
                dirs += " 等"
            line += f"；资料目录：{dirs}"
        lines.append(line)
    return "\n".join(lines)


def render_update_section(
    repo: str,
    sha: str,
    categories: list[str],
    timestamp: str,
    heading: str = "## 本次更新",
    summary_file: str = "",
) -> str:
    commit = gh_json(f"repos/{repo}/commits/{sha}")
    files = commit.get("files", [])
    message = (commit.get("commit", {}).get("message") or "").strip()
    subject = message.splitlines()[0] if message else sha
    author = format_author(commit)
    owner = repo_owner_login(repo)
    author_is_owner = bool(owner) and commit_author_login(commit) == owner
    short_sha = sha[:7]
    commit_url = f"https://github.com/{repo}/commit/{sha}"

    lines = [
        heading,
        "",
        f"- **更新时间**：{timestamp}",
        f"- **关联提交**：[`{short_sha}`]({commit_url}) — {subject}",
    ]
    if categories:
        lines.append("- **更新分类**：" + "、".join(categories))
    lines += ["", "### 更新内容", ""]

    summary = ""
    if summary_file:
        summary = Path(summary_file).read_text(encoding="utf-8").strip()
    if summary:
        lines += [summary, "", "**变更范围**（自动统计）：", ""]
    else:
        lines += ["**提交说明**：", ""]
        for message_line in message.splitlines():
            lines.append(f"> {message_line}" if message_line.strip() else ">")
        lines += ["", "**变更范围**（自动统计）：", ""]
    lines.append(render_scope(files, categories))

    sources = collect_sources(repo, sha, files)
    lines += ["", "### 来源与致谢", ""]
    thanks_parts: list[str] = []
    if sources:
        lines.append("- **来源**：")
        for source in sources:
            detail_parts = []
            if source.get("author"):
                detail_parts.append(f"作者 {source['author']}")
            if source.get("license"):
                detail_parts.append(f"许可 {source['license']}")
            detail = f"（{'；'.join(detail_parts)}）" if detail_parts else ""
            lines.append(f"  - {source['upstream']}{detail}")
        source_thanks = []
        for source in sources:
            upstream = source["upstream"]
            source_author = source.get("author")
            if source_author and source_author.casefold() == owner:
                continue
            if source_author:
                source_thanks.append(f"{upstream} 的作者 {source_author} 及维护者")
            else:
                source_thanks.append(f"{upstream} 的作者与维护者")
        if source_thanks:
            thanks_parts.append("感谢 " + "、".join(source_thanks) + "的无私分享")
    else:
        lines.append(
            f"- **来源**：本次更新由本仓库提交者 {author} 提交；"
            "未检测到新增外部来源标注，如涉及第三方内容请以对应目录 `SOURCE.md` / `README.md` 为准。"
        )
    if not author_is_owner:
        thanks_parts.append(f"感谢本次提交者 {author} 的整理与贡献")
    if thanks_parts:
        lines.append("- **致谢**：" + "；".join(thanks_parts) + "。")
    return "\n".join(lines).rstrip()


def render_downloads(
    repo: str, tag: str, manifests_dir: str, previous_tag: str = ""
) -> str:
    lines = [
        "## 分类下载",
        "",
        "每个授课分类一个独立压缩包；超过 2 GB 的分类按子分类再拆包。点击中文名下载。",
        "",
        "| 中文名 | 下载 |",
        "| --- | --- |",
    ]
    root = Path(manifests_dir)
    for slug in SLUGS:
        manifest = root / f"{slug}.manifest.tsv"
        if not manifest.exists():
            continue
        for raw_line in manifest.read_text(encoding="utf-8").splitlines():
            parts = raw_line.split("|")
            if len(parts) < 2 or not parts[0].strip():
                continue
            asset, label = parts[0].strip(), parts[1].strip()
            link = f"https://github.com/{repo}/releases/download/{tag}/{asset}"
            lines.append(f"| [{label}]({link}) | 单包 |")
    lines += [
        "",
        "> `网安`、`机械` 的细分项同样按子分类独立打包；不是整仓分片。",
        "",
        "> 每个分发包内含 `LICENSE`、`LICENSE-SCOPE.md` 与 `LICENSES/`。",
    ]
    if previous_tag:
        lines += [
            "",
            "> 本次仅重打包有改动的分类；未改动分类可复用上一 Release："
            f"[{previous_tag}](https://github.com/{repo}/releases/tag/{previous_tag})。",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate SEU-Sharing release notes")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--categories", default="")
    parser.add_argument("--previous-tag", default="")
    parser.add_argument("--manifests-dir", default="manifests")
    parser.add_argument("--output", required=True)
    parser.add_argument("--timestamp", default="")
    parser.add_argument("--summary-file", default="")
    parser.add_argument("--heading", default="## 本次更新")
    parser.add_argument("--update-only", action="store_true")
    args = parser.parse_args(argv)

    categories = [item.strip() for item in args.categories.split(",") if item.strip()]
    timestamp = args.timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    update = render_update_section(
        repo=args.repo,
        sha=args.sha,
        categories=categories,
        timestamp=timestamp,
        heading=args.heading,
        summary_file=args.summary_file,
    )
    if args.update_only:
        text = update
    else:
        downloads = render_downloads(
            args.repo, args.tag, args.manifests_dir, args.previous_tag
        )
        text = f"# 课程分类分发包 {args.tag}\n\n{update}\n\n{downloads}"

    Path(args.output).write_text(text.rstrip() + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
