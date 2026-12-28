"""Historical co-change replay evaluation (with temporal anti-leakage split) and governance metrics."""
from __future__ import annotations

import collections
import datetime
import json
import math
import statistics
from pathlib import Path
from typing import Any

from .common import _git, anchor_regex, glob_match, is_git_repo, read_text
from .query import _common_prefix_len, _entity_nodes, build_traversal_index, expand_smart_bfs, rank_coupled_files
from .scan import build_code_graph_payload, is_production_source, is_test_source, scan
from .verify import expand_slugs
from .watermark import STATE_REL, _SQL_TABLE_TOUCH, impacted_nodes, is_monitored_path, load_state, reverse_index

DEFAULT_EVAL_EXTS = (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml")
WEAK_ACK_REASONS = {"ok", "none", "n/a", "na", "no change", "unchanged", "pass", "skip", "无影响", "无需修改", "无需更新", "不涉及"}


def _parse_iso(ts: str | None) -> datetime.datetime | None:
    if not ts:
        return None
    s = ts.strip()
    if not s:
        return None
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        s = s + "T23:59:59+00:00"
    elif s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def classify_role(rel: str) -> str:
    low = rel.lower()
    padded = f"/{low}"
    if low.endswith(".xml"):
        return "MapperXML"
    if low.endswith(".sql"):
        return "MigrationSQL"
    if low.endswith((".vue", ".tsx", ".jsx")):
        return "FrontendView"
    if low.endswith((".ts", ".js")):
        if any(seg in padded for seg in ("/store/", "/stores/")):
            return "FrontendStore"
        if any(seg in padded for seg in ("/router/", "/routes/")):
            return "FrontendRouter"
        if "/api/" in padded:
            return "FrontendAPI"
    stem = Path(rel).stem
    if stem.endswith(("ReqVO", "ReqDTO", "Request")):
        return "ReqVO"
    if stem.endswith(("RespVO", "RespDTO", "Response")):
        return "RespVO"
    if stem.endswith(("VO", "Vo", "DTO", "Dto", "Bo", "BO", "Param", "Schema", "Payload")) or "/schemas/" in padded or stem in ("schemas", "schema"):
        return "VO/DTO"
    if stem.endswith(("DO", "Entity", "Model", "PO")) or any(seg in padded for seg in ("/dal/dataobject/", "/entity/", "/models/")) or stem in ("models", "model"):
        return "DO/Entity"
    if stem.endswith(("Convert", "Converter", "Assembler")):
        return "Convert"
    if stem.endswith(("Enum", "Enums")) or stem in ("enums",):
        return "Enum"
    if stem.endswith(("Controller", "Router", "Handler")) or any(seg in padded for seg in ("/routers/", "/endpoints/", "/controllers/")) or stem in ("views", "router", "routes", "endpoints"):
        return "Controller"
    if stem.endswith(("ServiceImpl", "Service", "ServiceSupport", "UseCase", "Facade", "Port", "Api", "ApiImpl")) or "/services/" in padded or stem in ("service", "services", "flows"):
        return "Service"
    if stem.endswith(("Mapper", "Repository", "Dao", "Repo")) or any(seg in padded for seg in ("/crud/", "/repositories/")) or stem in ("crud", "repository", "repositories"):
        return "Mapper"
    if stem.endswith(("Job", "Task", "Receiver", "Listener", "Consumer", "Scheduler")) or stem in ("tasks", "jobs"):
        return "Job/Listener"
    return "Other"


def detect_graph_birth(root: Path, graph_dir: Path, state: dict[str, Any] | None) -> dict[str, str | None]:
    if is_git_repo(root):
        try:
            rel_g = graph_dir.relative_to(root).as_posix()
        except ValueError:
            rel_g = ""
        if rel_g:
            readme_rel = f"{rel_g}/README.md"
            if (root / readme_rel).is_file():
                fproc = _git(root, "log", "--follow", "--diff-filter=A", "--format=%H|%cI", "--", readme_rel)
                if fproc.returncode == 0 and fproc.stdout.strip():
                    oldest = fproc.stdout.strip().splitlines()[-1]
                    sha, _, iso = oldest.partition("|")
                    if sha and iso:
                        return {"commit": sha.strip(), "timestamp": iso.strip(), "source": "git-first-add"}
            proc = _git(root, "log", "--diff-filter=A", "--reverse", "--format=%H|%cI", "--", rel_g)
            if proc.returncode == 0 and proc.stdout.strip():
                first = proc.stdout.strip().splitlines()[0]
                sha, _, iso = first.partition("|")
                if sha and iso:
                    return {"commit": sha.strip(), "timestamp": iso.strip(), "source": "git-first-add"}
    if state and state.get("updatedAt"):
        return {"commit": None, "timestamp": str(state["updatedAt"]), "source": "graph-state"}
    return {"commit": None, "timestamp": None, "source": "none"}


def resolve_split(root: Path, graph_dir: Path, state: dict[str, Any] | None, split_at: str) -> dict[str, str | None]:
    mode = (split_at or "auto").strip()
    if mode.lower() in ("none", "off", "false", ""):
        return {"commit": None, "timestamp": None, "source": "disabled"}
    if mode.lower() == "auto":
        return detect_graph_birth(root, graph_dir, state)
    if is_git_repo(root):
        proc = _git(root, "show", "-s", "--format=%H|%cI", mode)
        if proc.returncode == 0 and "|" in proc.stdout:
            sha, _, iso = proc.stdout.strip().splitlines()[0].partition("|")
            return {"commit": sha.strip(), "timestamp": iso.strip(), "source": "git-ref"}
    dt = _parse_iso(mode)
    if dt is not None:
        return {"commit": None, "timestamp": dt.isoformat(), "source": "iso-date"}
    return {"commit": None, "timestamp": None, "source": f"unresolved:{mode}"}


def _node_anchored_files(root: Path, graph_dir: Path, prof: dict[str, Any], inv: dict[str, Any]) -> dict[str, set[str]]:
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    slugs = prof.get("slugExpansions", {})
    out: dict[str, set[str]] = collections.defaultdict(set)
    for md in (sorted(graph_dir.rglob("*.md")) if graph_dir.is_dir() else []):
        rel = md.relative_to(graph_dir).as_posix()
        for m in a_re.finditer(read_text(md)):
            kind, raw_spec = m.group(1), m.group(2).strip()
            base = raw_spec.split("#", 1)[0].split("(", 1)[0].strip()
            if kind in ("be-java", "be-port", "be-gate"):
                simple = base.replace("/", ".").split(".")[-1]
                out[rel].update(inv["javaByName"].get(simple, []))
            elif kind in ("be-py", "be-go", "be-ts"):
                if (root / base).is_file():
                    out[rel].add(base)
            elif kind == "be-xml":
                for x in expand_slugs(base, slugs):
                    if x in inv["mapperXmls"]:
                        out[rel].add(inv["mapperXmls"][x]["file"])
            elif kind == "be-bpmn" and base in inv["bpmns"]:
                out[rel].add(inv["bpmns"][base])
            elif kind == "be-docx":
                for d in expand_slugs(base, slugs):
                    if d in inv["docx"]:
                        out[rel].add(inv["docx"][d])
    return out


def _code_predictor(inv: dict[str, Any]) -> tuple[dict[str, set[str]], dict[str, str], dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = dict(inv.get("entityNodes") or {})
    if not nodes:
        for name, rel in list(inv["controllers"].items()) + list(inv["services"].items()) + list(inv["mappers"].items()):
            nodes[f"be:class:{name}"] = {"file": rel}
        for key, xi in inv["mapperXmls"].items():
            nodes[f"be:xml:{key}"] = {"file": xi["file"]}
    ent_to_file: dict[str, str] = {}
    file_to_ents: dict[str, set[str]] = collections.defaultdict(set)
    for ent, meta in nodes.items():
        f = meta.get("file", "")
        if f and not ent.startswith("fe:"):
            ent_to_file[ent] = f
            file_to_ents[f].add(ent)
    cg = {"nodes": nodes, "edges": inv.get("edges", [])}
    return file_to_ents, ent_to_file, build_traversal_index(cg)


def _code_reach(seed_file: str, root: Path, file_to_ents: dict[str, set[str]],
                ent_to_file: dict[str, str], t_idx: dict[str, Any], depth: int) -> tuple[set[str], dict[str, tuple[int, str]]]:
    starts = sorted(file_to_ents.get(seed_file, ()))
    if not starts and seed_file.endswith(".sql") and (root / seed_file).is_file():
        adj = t_idx["adj"]
        for t in sorted({t.lower() for t in _SQL_TABLE_TOUCH.findall(read_text(root / seed_file))}):
            if f"db:table:{t}" in adj:
                starts.append(f"db:table:{t}")
    if not starts:
        return set(), {}
    seen = expand_smart_bfs(t_idx, starts, depth=depth)
    ranked = rank_coupled_files(t_idx, starts, seed_files={seed_file})
    files = {x["file"] for x in (ranked["mustCheck"] + ranked["extended"]) if x.get("file") and x["file"] != seed_file}
    files |= {ent_to_file[e] for e in seen if e in ent_to_file and ent_to_file[e] != seed_file}
    return files, seen


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))
    return float(s[idx])


def _summarize_bucket(commits: list[tuple[str, str, list[str]]], predict_fn: Any) -> dict[str, Any]:
    pred_keys = ("docGraph", "docFocused", "codeGraph", "union", "rawUnion")
    recalls: dict[str, list[float]] = {k: [] for k in pred_keys}
    precs: dict[str, list[float]] = {k: [] for k in pred_keys}
    sizes: dict[str, list[int]] = {k: [] for k in pred_keys}
    hits: dict[str, int] = {k: 0 for k in ("docGraph", "docFocused", "codeGraph", "union", "rawUnion")}
    missed_role: collections.Counter[str] = collections.Counter()
    total_role: collections.Counter[str] = collections.Counter()
    seeds = 0

    for _, _, files in commits:
        fset = set(files)
        for s in files:
            seeds += 1
            others = fset - {s}
            preds = predict_fn(s)
            for hk in hits:
                if preds[hk]:
                    hits[hk] += 1
            for k in pred_keys:
                p = preds[k]
                hit_cnt = len(p & others)
                recalls[k].append(hit_cnt / len(others))
                precs[k].append(hit_cnt / len(p) if p else 0.0)
                sizes[k].append(len(p))
            u = preds["union"]
            for o in others:
                role = classify_role(o)
                total_role[role] += 1
                if o not in u:
                    missed_role[role] += 1

    if seeds == 0:
        return {"commitsEvaluated": 0, "seedInstances": 0, "seedHitRate": {k: 0.0 for k in hits},
                "zeroHitRate": 0.0, "predictors": {}, "missedByRole": []}

    hit_rates = {k: round(v / seeds, 4) for k, v in hits.items()}
    predictors = {
        k: {
            "meanRecall": round(statistics.mean(recalls[k]), 4),
            "medianRecall": round(float(statistics.median(recalls[k])), 4),
            "meanPrecision": round(statistics.mean(precs[k]), 4),
            "medianPrecision": round(float(statistics.median(precs[k])), 4),
            "medianPredictedSize": round(float(statistics.median(sizes[k])), 1),
            "p90PredictedSize": round(_pct([float(x) for x in sizes[k]], 0.9), 1),
        }
        for k in pred_keys
    }
    by_role = [
        {"role": r, "missed": missed_role[r], "total": t, "missRate": round(missed_role[r] / t, 4)}
        for r, t in sorted(total_role.items(), key=lambda kv: (-missed_role[kv[0]], -kv[1], kv[0]))
    ]
    return {
        "commitsEvaluated": len(commits),
        "seedInstances": seeds,
        "seedHitRate": hit_rates,
        "zeroHitRate": round(1.0 - hit_rates["union"], 4),
        "predictors": predictors,
        "missedByRole": by_role,
    }


def collect_governance(root: Path, graph_dir: Path, prof: dict[str, Any]) -> dict[str, Any]:
    state = load_state(graph_dir)
    ack_counts: collections.Counter[str] = collections.Counter()
    weak_acks: list[dict[str, str]] = []
    seen_advances: set[str] = set()

    def record_advance(st_obj: dict[str, Any]) -> None:
        la = st_obj.get("lastAdvance") or {}
        at = str(la.get("at") or "")
        acks = la.get("acks") or {}
        key = f"{at}|{json.dumps(acks, sort_keys=True, ensure_ascii=False)}"
        if not (at or acks) or key in seen_advances:
            return
        seen_advances.add(key)
        for node, reason in acks.items():
            ack_counts[node] += 1
            r_clean = str(reason).strip()
            if len(r_clean) < 8 or r_clean.lower() in WEAK_ACK_REASONS:
                weak_acks.append({"at": at, "node": node, "reason": r_clean})

    if state:
        record_advance(state)
    if is_git_repo(root):
        try:
            state_rel = (graph_dir / STATE_REL).relative_to(root).as_posix()
        except ValueError:
            state_rel = ""
        if state_rel:
            proc = _git(root, "log", "-n", "100", "--format=%H", "--", state_rel)
            if proc.returncode == 0:
                for sha in (ln.strip() for ln in proc.stdout.splitlines() if ln.strip()):
                    blob = _git(root, "show", f"{sha}:{state_rel}")
                    if blob.returncode == 0:
                        try:
                            record_advance(json.loads(blob.stdout))
                        except json.JSONDecodeError:
                            continue

    today = datetime.date.today().isoformat()
    sups = prof.get("suppressions", [])
    expired = sum(1 for s in sups if str(s.get("expires", "")) < today)
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    d_warn = float(prof.get("anchorDensityWarn", 1.0) or 0.0)
    dense = 0
    if d_warn > 0 and graph_dir.is_dir():
        for md in graph_dir.rglob("*.md"):
            if any(seg.startswith(".") for seg in md.relative_to(graph_dir).parts):
                continue
            raw = read_text(md)
            if len(a_re.findall(raw)) / max(1, raw.count("\n")) > d_warn:
                dense += 1

    repeated = [{"node": n, "ackCount": c} for n, c in ack_counts.most_common() if c >= 2]
    return {
        "advanceEventsObserved": len(seen_advances),
        "totalAcks": sum(ack_counts.values()),
        "uniqueAckedNodes": len(ack_counts),
        "repeatedAckNodes": repeated[:15],
        "repeatedAckNodeShare": round(len(repeated) / len(ack_counts), 4) if ack_counts else 0.0,
        "weakAckCount": len(weak_acks),
        "weakAckSamples": weak_acks[:10],
        "gateRepinCount": len((state or {}).get("gateHistory", [])),
        "suppressions": {"total": len(sups), "active": len(sups) - expired, "expired": expired},
        "highDensityNodes": dense,
    }


def run_eval(root: Path, prof: dict[str, Any], graph_dir: Path, sib: dict[str, dict[str, Any]],
             since: str | None = None, until: str | None = None, split_at: str = "auto",
             min_files: int = 2, max_files: int = 25, max_commits: int = 500, depth: int = 2,
             scope: list[str] | None = None, include_sql: bool = False,
             inv: dict[str, Any] | None = None,
             learn_rules: bool = False, apply_rules: bool = False,
             max_fp_rate: float = 0.02, min_support: int = 2) -> dict[str, Any]:
    if not is_git_repo(root):
        return {"ok": False, "error": "NOT_A_GIT_REPO: historical replay evaluation requires git commit history"}
    inv = inv or scan(root, prof, sib)
    ecfg = prof.get("eval") or {}
    exts = {e.lower() for e in (ecfg.get("extensions") or DEFAULT_EVAL_EXTS)}
    if include_sql:
        exts.add(".sql")
    inc_globs = list(scope or ecfg.get("include") or [])
    exc_globs = list(ecfg.get("exclude") or [])
    broad_prefixes = tuple(ecfg.get("broadNodePrefixes") or ["capabilities/", "ledgers/"]) + ("README.md",)

    idx = reverse_index(graph_dir, prof)
    node_files = _node_anchored_files(root, graph_dir, prof, inv)
    file_to_ents, ent_to_file, t_idx = _code_predictor(inv)

    state = load_state(graph_dir)
    split_info = resolve_split(root, graph_dir, state, split_at)
    split_dt = _parse_iso(split_info["timestamp"])
    split_sha = split_info["commit"]
    post_shas: set[str] | None = None
    if split_sha:
        anc = _git(root, "rev-list", f"{split_sha}..HEAD")
        if anc.returncode == 0:
            post_shas = {ln.strip() for ln in anc.stdout.splitlines() if ln.strip()}

    git_args = ["log", "--no-merges", "--no-renames", "--name-only", "--format=@@%H|%cI"]
    if since:
        git_args.append(f"--since={since}")
    if until:
        git_args.append(f"--until={until}")
    if max_commits and max_commits > 0:
        git_args.append(f"-n{max_commits * 4}")
    proc = _git(root, *git_args)
    raw_commits: list[tuple[str, str, set[str]]] = []
    cur_sha, cur_ts, cur_files = "", "", set()
    for ln in proc.stdout.splitlines() if proc.returncode == 0 else []:
        if ln.startswith("@@"):
            if cur_sha:
                raw_commits.append((cur_sha, cur_ts, cur_files))
            hdr = ln[2:].strip()
            cur_sha, _, cur_ts = hdr.partition("|")
            cur_files = set()
        else:
            rel = ln.strip()
            if not rel:
                continue
            ext = "." + rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
            if ext not in exts or not is_production_source(rel) or is_test_source(rel) or not is_monitored_path(rel, prof):
                continue
            if inc_globs and not glob_match(rel, inc_globs):
                continue
            if exc_globs and glob_match(rel, exc_globs):
                continue
            if (root / rel).is_file():
                cur_files.add(rel)
    if cur_sha:
        raw_commits.append((cur_sha, cur_ts, cur_files))

    selected: list[tuple[str, str, list[str]]] = []
    for sha, ts, fset in raw_commits:
        if min_files <= len(fset) <= max_files:
            selected.append((sha, ts, sorted(fset)))
            if max_commits and len(selected) >= max_commits:
                break

    pred_cache: dict[str, dict[str, set[str]]] = {}

    def predict(seed: str) -> dict[str, set[str]]:
        cached = pred_cache.get(seed)
        if cached is not None:
            return cached
        imp = set(impacted_nodes(root, [seed], {}, idx, sib))
        doc_p = (set().union(*(node_files[n] for n in imp)) if imp else set()) - {seed}
        code_p, seen_ents = _code_reach(seed, root, file_to_ents, ent_to_file, t_idx, depth)

        # Bridge unanchored VO/DO/Rule files via 1-hop code neighbors to their owning focused doc nodes
        bridged_imp = set(imp)
        if not any(not n.startswith(broad_prefixes) for n in bridged_imp):
            for ent, (hop_d, _) in seen_ents.items():
                if hop_d <= 1:
                    bridged_imp.update(_entity_nodes(ent, idx))
        f_imp = sorted([n for n in bridged_imp if not n.startswith(broad_prefixes)], key=lambda n: len(node_files[n]))
        raw_f_doc = (set().union(*(node_files[n] for n in f_imp[:3])) if f_imp else set()) - {seed}
        seed_stem = Path(seed).stem
        seed_dir = str(Path(seed).parent.as_posix())
        ranked_f_doc = sorted(
            raw_f_doc,
            key=lambda cand: (
                0 if str(Path(cand).parent.as_posix()) == seed_dir else 1,
                -_common_prefix_len(seed_stem, Path(cand).stem),
                cand,
            ),
        )
        f_doc_p = set(ranked_f_doc[:20])
        union_p = set(code_p)
        for df in ranked_f_doc:
            if len(union_p) >= 39:
                break
            union_p.add(df)

        res = {
            "docGraph": doc_p,
            "docFocused": f_doc_p,
            "codeGraph": code_p,
            "union": union_p,
            "rawUnion": doc_p | code_p,
        }
        pred_cache[seed] = res
        return res

    post_commits: list[tuple[str, str, list[str]]] = []
    pre_commits: list[tuple[str, str, list[str]]] = []
    for item in selected:
        sha, ts, _ = item
        if post_shas is not None:
            is_post = sha in post_shas
        else:
            cdt = _parse_iso(ts)
            is_post = bool(split_dt is not None and cdt is not None and cdt > split_dt)
        if is_post:
            post_commits.append(item)
        else:
            pre_commits.append(item)

    out_eval: dict[str, Any] = {
        "ok": True,
        "config": {
            "since": since,
            "until": until,
            "minFiles": min_files,
            "maxFiles": max_files,
            "maxCommits": max_commits,
            "codeGraphDepth": depth,
            "extensions": sorted(exts),
            "scope": inc_globs,
            "broadNodePrefixes": list(broad_prefixes),
        },
        "temporalSplit": split_info,
        "overall": _summarize_bucket(selected, predict),
        "postGraph": _summarize_bucket(post_commits, predict),
        "preGraph": _summarize_bucket(pre_commits, predict),
        "governance": collect_governance(root, graph_dir, prof),
    }
    if learn_rules or apply_rules:
        from .evolve import _composite_head_signature, save_learned_rules, synthesize_and_verify_rules
        from .flags_store import flags_file_path, load_flags
        from .store import save_auto_learned_rules_to_store
        cg_payload = build_code_graph_payload(inv)
        fp_flags = flags_file_path(root, graph_dir)
        flags_list = load_flags(fp_flags) if fp_flags.is_file() else []
        synth = synthesize_and_verify_rules(
            root,
            cg_payload,
            sib_map=sib,
            flags=flags_list,
            max_commits=max_commits if max_commits and max_commits > 0 else 400,
            max_fp_rate=max_fp_rate,
            min_support=min_support,
        )
        if apply_rules:
            comp_sig, _ = _composite_head_signature(root, sib)
            if comp_sig:
                save_auto_learned_rules_to_store(root, comp_sig, synth.get("acceptedRules") or [])
            saved_p = save_learned_rules(root, synth.get("acceptedRules") or [], replace=False)
            synth["applied"] = True
            synth["savedTo"] = saved_p.relative_to(root).as_posix() if saved_p.is_relative_to(root) else str(saved_p)
        else:
            synth["applied"] = False
        out_eval["ruleSynthesis"] = synth
    return out_eval
