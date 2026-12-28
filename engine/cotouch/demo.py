"""Zero-setup interactive demo (`cotouch demo`) that runs a real cross-layer diff check
in an isolated temporary workspace without touching the user's files or git config."""
from __future__ import annotations

import argparse
import locale
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, TextIO

EXPECTED_DEMO_CODES: tuple[str, ...] = ("FRONTEND_DTO_FIELD_UNSYNCED",)
EXPECTED_MISSING_FILE_SUFFIX: str = "orderDetail.vue"

_BACKEND_DIR = "mall-server"
_FRONTEND_DIR = "mall-admin-web"

DEMO_BACKEND_FILES: dict[str, str] = {
    "pom.xml": (
        "<project><groupId>com.acme.mall</groupId>"
        "<artifactId>mall-server</artifactId></project>\n"
    ),
    "db/V1__init.sql": (
        "CREATE TABLE mall_order (\n"
        "  id BIGINT PRIMARY KEY,\n"
        "  pay_channel VARCHAR(32),\n"
        "  status INT\n"
        ");\n"
    ),
    "src/main/java/com/acme/mall/model/MallOrder.java": (
        "package com.acme.mall.model;\n"
        "public class MallOrder {\n"
        "  private Long id;\n"
        "  private String payChannel;\n"
        "  private Integer status;\n"
        "}\n"
    ),
    "src/main/java/com/acme/mall/dto/MallOrderDetailVO.java": (
        "package com.acme.mall.dto;\n"
        "import com.acme.mall.model.MallOrder;\n"
        "public class MallOrderDetailVO extends MallOrder {\n"
        "  private String buyerNick;\n"
        "}\n"
    ),
    "src/main/java/com/acme/mall/mapper/MallOrderMapper.java": (
        "package com.acme.mall.mapper;\n"
        "import com.acme.mall.model.MallOrder;\n"
        "public interface MallOrderMapper {\n"
        "  MallOrder selectById(Long id);\n"
        "}\n"
    ),
    "src/main/resources/mapper/MallOrderMapper.xml": (
        "<mapper namespace=\"com.acme.mall.mapper.MallOrderMapper\">\n"
        "  <resultMap id=\"BaseResultMap\" type=\"com.acme.mall.model.MallOrder\">\n"
        "    <id column=\"id\" property=\"id\"/>\n"
        "    <result column=\"pay_channel\" property=\"payChannel\"/>\n"
        "    <result column=\"status\" property=\"status\"/>\n"
        "  </resultMap>\n"
        "  <select id=\"selectById\" resultMap=\"BaseResultMap\">"
        "SELECT * FROM mall_order WHERE id = #{id}</select>\n"
        "</mapper>\n"
    ),
    "src/main/java/com/acme/mall/controller/MallOrderController.java": (
        "package com.acme.mall.controller;\n"
        "import com.acme.mall.dto.MallOrderDetailVO;\n"
        "import org.springframework.web.bind.annotation.*;\n"
        "@RestController\n"
        "@RequestMapping(\"/mall/order\")\n"
        "public class MallOrderController {\n"
        "  @GetMapping(\"/detail\")\n"
        "  public CommonResult<MallOrderDetailVO> getDetail(Long id) { return null; }\n"
        "}\n"
    ),
}

DEMO_FRONTEND_FILES: dict[str, str] = {
    "package.json": '{"name": "mall-admin-web", "dependencies": {"vue": "^3.4.0"}}\n',
    "src/api/mall/order.ts": (
        "import request from '@/utils/request'\n"
        "export interface MallOrderDetailVO { id: number; payChannel: string; buyerNick?: string }\n"
        "export const getMallOrderDetail = (id: number) => "
        "request.get<MallOrderDetailVO>({ url: '/mall/order/detail?id=' + id })\n"
    ),
    "src/views/mall/orderDetail.vue": (
        "<script setup lang=\"ts\">\n"
        "import { ref } from 'vue'\n"
        "import { getMallOrderDetail } from '@/api/mall/order'\n"
        "const order = ref<any>({})\n"
        "async function load(id: number) {\n"
        "  order.value = await getMallOrderDetail(id)\n"
        "  console.log(order.value.payChannel)\n"
        "}\n"
        "</script>\n"
        "<template>\n"
        "  <div>{{ order.payChannel }}</div>\n"
        "</template>\n"
    ),
}

_CONSEQUENCE: dict[str, tuple[str, str]] = {
    "FRONTEND_DTO_FIELD_UNSYNCED": (
        "上线后前端按旧字段取值，页面会显示 undefined",
        "In production the frontend reads the old field and renders undefined",
    ),
    "FRONTEND_DTO_FIELD_UNSYNCED:ts": (
        "类型定义与后端不一致，引用它的页面会取不到值",
        "Type definition no longer matches the backend; pages using it will get empty values",
    ),
    "FRONTEND_API_CONTRACT_UNSYNCED": (
        "上线后前端调用接口字段对不上，请求或页面展示会出错",
        "In production frontend API calls will mismatch the backend contract",
    ),
    "FRONTEND_ENDPOINT_ORPHANED": (
        "上线后页面请求这个接口会直接报 404",
        "In production this frontend request will fail with HTTP 404",
    ),
    "BREAKING_API_ROUTE_CHANGE": (
        "上线后还在调旧接口地址的前端页面会直接 404",
        "In production frontend pages calling the old route will hit 404",
    ),
    "ENTITY_FIELD_UNSYNCED": (
        "上线后数据库查询结果里这个字段会一直是 null",
        "In production query results will leave this field null",
    ),
    "UNBOUND_MAPPER_XML_METHOD": (
        "上线后调用这个 Mapper 方法会直接抛 BindingException",
        "In production calling this mapper method will throw BindingException",
    ),
}


def detect_lang() -> str:
    """Detect whether to display Chinese ('zh') or English ('en') output."""
    val = ""
    for key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        raw = os.environ.get(key, "").strip()
        if raw:
            val = raw
            break
    if not val:
        try:
            loc = locale.getlocale()[0] or ""
        except Exception:
            loc = ""
        val = loc
    low = val.lower()
    if low.startswith("zh") or "chinese" in low:
        return "zh"
    return "en"


def _rmtree(path: Path) -> None:
    """Remove a directory tree including read-only .git objects on Windows."""
    if not path.exists():
        return

    def _on_err(fn: Any, p: str, _exc: Any) -> None:
        try:
            mode = stat.S_IWRITE | stat.S_IRUSR | stat.S_IWUSR
            if os.path.isdir(p):
                mode |= stat.S_IXUSR
            os.chmod(p, mode)
        except OSError:
            pass
        fn(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_on_err)
    else:
        shutil.rmtree(path, onerror=_on_err)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        fp = root / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8", newline="\n")


def _isolated_git_env() -> dict[str, str]:
    skip = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_PARAMETERS", "GIT_TEMPLATE_DIR"}
    env = {k: v for k, v in os.environ.items() if k not in skip}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _git(repo_dir: Path, *args: str, env: dict[str, str]) -> None:
    subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo_dir: Path, env: dict[str, str]) -> None:
    _git(repo_dir, "init", "-q", "--template=", env=env)
    _git(
        repo_dir,
        "-c", "user.name=cotouch-demo",
        "-c", "user.email=demo@cotouch.local",
        "-c", "commit.gpgsign=false",
        "add", "-A",
        env=env,
    )
    _git(
        repo_dir,
        "-c", "user.name=cotouch-demo",
        "-c", "user.email=demo@cotouch.local",
        "-c", "commit.gpgsign=false",
        "commit", "-qm", "init",
        env=env,
    )


def _emit(stream: TextIO, line: str = "") -> None:
    text = line + "\n"
    try:
        stream.write(text)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        stream.write(safe)


def _display_missing_file(raw_missing: str, sib: dict[str, dict[str, Any]]) -> str:
    if ":" in raw_missing and not Path(raw_missing).drive:
        alias, sub = raw_missing.split(":", 1)
        sinfo = sib.get(alias)
        if sinfo:
            repo_name = Path(sinfo["abs"]).name
            src_base = (sinfo.get("srcBase") or "").strip("/")
            if src_base and not sub.startswith(src_base + "/"):
                return f"{repo_name}/{src_base}/{sub}"
            return f"{repo_name}/{sub}"
    return raw_missing


def _file_role_label(display_path: str, is_zh: bool) -> str:
    low = display_path.lower()
    if low.endswith((".vue", ".tsx", ".jsx")):
        return "前端页面" if is_zh else "Frontend page"
    if low.endswith((".ts", ".js")):
        return "前端接口类型" if is_zh else "Frontend API type"
    if low.endswith(".xml"):
        return "MyBatis 映射" if is_zh else "MyBatis mapper"
    return "受影响文件" if is_zh else "Affected file"


def _format_finding(finding: dict[str, Any], is_zh: bool, sib: dict[str, dict[str, Any]]) -> tuple[str, str]:
    code = str(finding.get("code") or "")
    raw_missing = str(finding.get("missingFile") or "")
    display_path = _display_missing_file(raw_missing, sib)
    role = _file_role_label(display_path, is_zh)
    broken = [str(x) for x in (finding.get("brokenFields") or ()) if x]
    if broken:
        fields_str = ", ".join(broken[:4])
        if is_zh:
            headline = f"[HIGH] {role} {display_path} 还在用旧字段 {fields_str}"
        else:
            headline = f"[HIGH] {role} {display_path} still uses {fields_str}"
    else:
        headline = f"[HIGH] {role} {display_path}"

    pair = (
        _CONSEQUENCE.get(f"{code}:ts")
        if display_path.lower().endswith((".ts", ".js"))
        else None
    ) or _CONSEQUENCE.get(code)
    if pair is not None:
        consequence = pair[0] if is_zh else pair[1]
    else:
        consequence = str(finding.get("message") or code)
    return headline, f"       → {consequence}"


def _emit_kept_paths(
    stream: TextIO,
    is_zh: bool,
    work_dir: Path,
    be: Path,
    fe: Path,
    include_next_steps: bool = True,
) -> None:
    if is_zh:
        _emit(stream, f"   临时项目已保留：{work_dir}")
        _emit(stream, f"   后端：{be}")
        _emit(stream, f"   前端：{fe}")
        if include_next_steps:
            _emit(stream, "   用编辑器打开它，让你的 AI 改改字段试试看。")
            _emit(stream, f"   手动复查：cd {be} && cotouch check-diff --peer ../{_FRONTEND_DIR}")
    else:
        _emit(stream, f"   Temp project kept at: {work_dir}")
        _emit(stream, f"   Backend:  {be}")
        _emit(stream, f"   Frontend: {fe}")
        if include_next_steps:
            _emit(stream, "   Open it in your editor and ask your AI to rename a field to try it yourself.")
            _emit(stream, f"   Re-run manually: cd {be} && cotouch check-diff --peer ../{_FRONTEND_DIR}")


def run_demo(
    keep: bool = False,
    lang: str | None = None,
    out: TextIO | None = None,
    base_dir: Path | None = None,
) -> int:
    """Run an offline, self-contained cross-layer omission demo in a throwaway temp workspace."""
    stream = out if out is not None else sys.stdout
    resolved_lang = lang if lang in ("zh", "en") else detect_lang()
    is_zh = resolved_lang == "zh"

    if shutil.which("git") is None:
        if is_zh:
            _emit(stream, "未找到 git 命令。请先安装 git 并加入 PATH，再运行 `cotouch demo`。")
        else:
            _emit(stream, "git was not found on PATH. Please install git and re-run `cotouch demo`.")
        return 2

    from . import check_diff
    from .runtime import _ctx, _get_code_graph

    work_dir = Path(tempfile.mkdtemp(prefix="cotouch-demo-", dir=str(base_dir) if base_dir is not None else None))
    try:
        be = work_dir / _BACKEND_DIR
        fe = work_dir / _FRONTEND_DIR

        if is_zh:
            _emit(stream, "① 正在临时目录生成迷你商城项目（Java 后端 + MyBatis XML + Vue 前端）…")
        else:
            _emit(stream, "1. Creating a mini shop project in a temp folder (Java + MyBatis XML + Vue)...")

        _write_files(be, DEMO_BACKEND_FILES)
        _write_files(fe, DEMO_FRONTEND_FILES)

        git_env = _isolated_git_env()
        try:
            _init_git_repo(be, git_env)
            _init_git_repo(fe, git_env)
        except subprocess.CalledProcessError as ex:
            raw_err = (ex.stderr or ex.stdout or "").strip()
            first_line = raw_err.splitlines()[0].strip() if raw_err else ""
            if is_zh:
                suffix = f"：{first_line}" if first_line else ""
                _emit(stream, f"git 初始化临时演示项目失败（退出码 {ex.returncode}）{suffix}。请确认本机 git 可正常运行后重试。")
            else:
                suffix = f": {first_line}" if first_line else ""
                _emit(stream, f"git failed while initializing the temp demo repo (exit {ex.returncode}){suffix}. Please verify git works and retry.")
            if keep:
                _emit_kept_paths(stream, is_zh, work_dir, be, fe, include_next_steps=False)
            return 2

        if is_zh:
            _emit(stream, "② 模拟 AI 只改后端：MallOrder.payChannel → paymentMethod（XML 已同步，编译通过）")
        else:
            _emit(stream, "2. Simulating an AI edit: MallOrder.payChannel -> paymentMethod (backend compiles)")

        order_fp = be / "src/main/java/com/acme/mall/model/MallOrder.java"
        xml_fp = be / "src/main/resources/mapper/MallOrderMapper.xml"
        order_fp.write_text(
            order_fp.read_text(encoding="utf-8").replace("payChannel", "paymentMethod"),
            encoding="utf-8",
            newline="\n",
        )
        xml_fp.write_text(
            xml_fp.read_text(encoding="utf-8").replace('property="payChannel"', 'property="paymentMethod"'),
            encoding="utf-8",
            newline="\n",
        )

        if is_zh:
            _emit(stream, "③ cotouch 检查中（纯本地运行，0 网络、0 大模型调用）…")
        else:
            _emit(stream, "3. Running cotouch check (100% local, 0 network calls, 0 LLM calls)...")

        ns = argparse.Namespace(
            root=str(be),
            graph_dir="docs/cotouch",
            repo=[],
            peer=[str(fe)],
            discover_peers=False,
        )
        root, gdir, prof, sib = _ctx(ns, required=False)
        cg = _get_code_graph(root, gdir, prof, sib, refresh=True)
        res = check_diff.run_check_diff(root, prof, gdir, cg)

        high_findings = [f for f in (res.get("findings") or ()) if f.get("severity") == "HIGH"]
        found_codes = {str(f.get("code") or "") for f in high_findings}
        has_expected_codes = all(code in found_codes for code in EXPECTED_DEMO_CODES)
        has_expected_file = any(
            str(f.get("missingFile") or "").endswith(EXPECTED_MISSING_FILE_SUFFIX)
            for f in high_findings
        )

        if not (has_expected_codes and has_expected_file):
            if is_zh:
                _emit(stream, "演示未按预期拦截，请提 issue：https://github.com/Malommmm/cotouch/issues")
            else:
                _emit(stream, "Demo did not catch the expected omission — please open an issue: https://github.com/Malommmm/cotouch/issues")
            if keep:
                _emit_kept_paths(stream, is_zh, work_dir, be, fe, include_next_steps=False)
            return 1

        _emit(stream)
        for f in high_findings:
            headline, detail = _format_finding(f, is_zh, sib)
            _emit(stream, headline)
            _emit(stream, detail)
        _emit(stream)

        count = len(high_findings)
        if is_zh:
            _emit(
                stream,
                f"✅ 拦住了 {count} 处 AI 漏改。进入你自己的项目运行 `cotouch setup` 即可让 AI 自动检查。",
            )
        else:
            noun = "omission" if count == 1 else "omissions"
            _emit(
                stream,
                f"✅ cotouch caught {count} AI {noun}. Run `cotouch setup` in your repo for auto-checks.",
            )

        if keep:
            _emit_kept_paths(stream, is_zh, work_dir, be, fe, include_next_steps=True)
        else:
            if is_zh:
                _emit(stream, "   临时项目已清理，你的文件没有被改动。")
            else:
                _emit(stream, "   Temp project cleaned up — none of your files were touched.")

        return 0
    finally:
        if not keep:
            _rmtree(work_dir)
