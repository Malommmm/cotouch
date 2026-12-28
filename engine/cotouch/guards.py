"""Generic zero-LLM static contract & symmetry guards (Rules A-F + optional e2e_harness validation).

All heuristics are strictly MEDIUM (0.0% `--strict` false-block redline). Only explicitly declared
`coupledTriplets` with `strict: true` targeting writable peers may emit HIGH in `check-diff`.
"""
from __future__ import annotations

import collections
import fnmatch
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .common import git_changed, git_head, glob_match, is_git_repo
from .contracts_common import camel_to_snake, snake_to_camel
from .scan import is_production_source, is_test_source

DEFAULT_AUTHORITY_FIELDS: frozenset[str] = frozenset({
    "actions", "allowedActions", "identity", "roleIdentity",
    "canApprove", "canReview", "canEdit", "canDelete", "canHandoff", "canSubmit",
    "editable", "editableFields", "viewable", "actionCodes",
})

_STRONG_AUTHORITY_FIELDS: frozenset[str] = frozenset({
    "actions", "allowedActions", "identity", "roleIdentity",
    "canApprove", "canReview", "canHandoff", "actionCodes",
})

_NON_VERSION_GUARD_RE = re.compile(
    r"(?:Log|Audit|Trace|Metric|Cache|Rate|Limit|Throttle|Idempotent|Repeat|Swagger|Operation|Permission|Auth|Role)",
    re.I,
)

_AUTH_EXEMPT_ANNOT_NAMES: frozenset[str] = frozenset({
    "permitall", "anonymous", "anonymousaccess", "saignore", "tenantignore",
    "ignoreauth", "noauth", "public", "allowanonymous", "skipauth",
    "loginexempt", "authexempt", "allowany",
})

_CHILD_ACTION_DELEGATE_RE = re.compile(r"(?:RowAction|ActionBar|TableAction|CellAction|ActionCell|OpCol)", re.I)

_VERSION_GUARD_HINT_RE = re.compile(
    r"(?:Access|Write|Version|Optimistic|Lock|Guard|Concurrency|Context)", re.I
)

_DEFAULT_NO_ADVANCE_ARGS: dict[str, str] = {
    "advanceVersion": "false",
    "bumpVersion": "false",
    "incrementVersion": "false",
    "read": "true",
    "readonly": "true",
    "readOnly": "true",
    "correction": "true",
    "contextOnly": "true",
}

_FRAMEWORK_BASE_SKIP_RE = re.compile(
    r"^(?:Serializable|Cloneable|Comparable|AutoCloseable|Closeable|Runnable|Callable|"
    r"InitializingBean|DisposableBean|ApplicationListener|Ordered|PriorityOrdered|"
    r"CommandLineRunner|ApplicationRunner|HandlerInterceptor|WebMvcConfigurer|"
    r"IService|ServiceImpl|BaseMapper|BaseMapperX|JpaRepository|CrudRepository|"
    r"PagingAndSortingRepository|Object|Exception|RuntimeException)$"
)

_COMMON_JVM_HOOK_SKIP = frozenset({
    "toString", "hashCode", "equals", "getClass", "compareTo", "clone", "finalize",
    "run", "call", "close", "afterPropertiesSet", "destroy", "getOrder",
})

_PATTERN_METHOD_FILTER_RE = re.compile(
    r"^(?:can|has|is|check|require|sync|patch|evict|count|filter|verify|validate|audit|guard|resolve|ensure|assert)[A-Z]"
)

_DEFAULT_TRIPLET_TRIGGER_KEYWORDS: tuple[str, ...] = (
    "status", "statustags", "perm", "hasanypermissions", "haspermission",
    "view", "filter", "where", "revoked", "deleted", "actions", "identity",
    "role", "pending", "under_review", "draft", "office", "mine", "todo",
)

_READ_MODEL_NAME_RE = re.compile(
    r"(?:Repository|ReadService|Projection|Snapshot|QueryService|QueryMapper|ViewService|ReadModel)",
    re.I,
)

_CAMEL_SPLIT_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)|\d+")
_READ_CALL_PREFIX_RE = re.compile(
    r"^(?:get|fetch|load|list|query|find|peek|read|check|has|is|count|preview|export)[A-Z_]"
)
_IDENT_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_PURE_WORD_KW_RE = re.compile(r"^[A-Za-z0-9_]+$")


def _ident_tokens(name: str) -> set[str]:
    return {t.lower() for t in _CAMEL_SPLIT_RE.findall(name) if len(t) >= 3}


def _norm_simple_ret(val: Any) -> str:
    s = str(val).strip()
    if s == "Boolean.TRUE":
        return "true"
    if s == "Boolean.FALSE":
        return "false"
    return s


def _extract_code_kw_tokens(text: str) -> set[str]:
    """Extract lowercase whole identifiers + camelCase / snake_case sub-words without matching mid-word substrings."""
    toks: set[str] = set()
    for ident in _IDENT_WORD_RE.findall(text):
        low = ident.lower()
        toks.add(low)
        for seg in ident.split("_"):
            if not seg:
                continue
            toks.add(seg.lower())
            for cp in _CAMEL_SPLIT_RE.findall(seg):
                if cp:
                    toks.add(cp.lower())
    return toks


def _short_name(nid: str) -> str:
    tail = nid.split(":", 2)[-1]
    return tail.rsplit(".", 1)[-1].rsplit("/", 1)[-1]


def _normalize_url_pattern(pat: str) -> tuple[str, str]:
    s = pat.strip()
    parts = s.split(None, 1)
    if len(parts) == 2 and parts[0].upper() in ("GET", "POST", "PUT", "DELETE", "PATCH", "ANY", "*"):
        return parts[0].upper(), parts[1].strip()
    return "ANY", s


def _endpoint_matches_pattern(ep_method: str, ep_path: str, pat: str) -> bool:
    p_verb, p_path = _normalize_url_pattern(pat)
    if p_verb not in ("ANY", "*") and ep_method.upper() != p_verb:
        return False
    return glob_match(ep_path, [p_path]) or fnmatch.fnmatch(ep_path, p_path) or ep_path == p_path


# ----------------------------------------------------------------------------- Rule A: Authority Fields


def detect_unconsumed_authority_fields(
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    api_resp_fields: dict[str, set[str]],
    api_to_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]],
    prof: dict[str, Any] | None = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule A: Backend exposes authority fields (e.g. `identity`/`actions`) while bound UI falls back to status+perm."""
    policies = (prof or {}).get("auditPolicies") or {}
    custom_auth = {str(x) for x in (policies.get("authorityFields") or ()) if str(x).strip()}
    auth_fields = DEFAULT_AUTHORITY_FIELDS | custom_auth
    strong_auth = _STRONG_AUTHORITY_FIELDS | custom_auth
    fq = (filter_query or "").strip().lower()

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for api_nid, be_fields in sorted(api_resp_fields.items()):
        exposed_strong = sorted(be_fields & strong_auth)
        if not exposed_strong:
            continue
        exposed_all = sorted(be_fields & auth_fields)
        api_meta = nodes.get(api_nid) or {}
        api_path = str(api_meta.get("path") or api_nid[4:].split(" ", 1)[-1])
        api_label = f"{api_meta.get('method', 'ANY')} {api_path}"
        for _, _, cons in api_to_consumers.get(api_nid, ()):
            ui_nids = list(dict.fromkeys(list(cons.get("uiNodes") or ()) + list(cons.get("hookNodes") or ())))
            for ui_nid in ui_nids:
                ui_meta = nodes.get(ui_nid) or {}
                ui_file = str(ui_meta.get("file") or "")
                if not ui_file:
                    continue
                if focus_files is not None and ui_file not in focus_files:
                    continue
                if fq and fq not in f"{api_label} {ui_file}".lower():
                    continue
                sig = ui_meta.get("uiAuthoritySignals")
                if not isinstance(sig, dict):
                    continue
                preds = sig.get("statusPredicates") or []
                if not preds or not sig.get("hasPermissionGuard"):
                    continue
                if not sig.get("hasActionModeDecision"):
                    continue
                consumed = set(sig.get("consumedFields") or ()) | set(ui_meta.get("uiFields") or ())
                # Check 1-hop dedicated row-action child components (NOT imported detail modals/dialogs/forms!)
                for fe_e in out_by.get(ui_nid, ()):
                    if fe_e.get("relation") in ("FE_IMPORTS", "DEPENDS_ON"):
                        ch_meta = nodes.get(fe_e["target"]) or {}
                        ch_file = str(ch_meta.get("file") or "")
                        if ch_file and _CHILD_ACTION_DELEGATE_RE.search(ch_file):
                            ch_sig = ch_meta.get("uiAuthoritySignals") or {}
                            consumed.update(ch_sig.get("consumedFields") or ())
                            consumed.update(ch_meta.get("uiFields") or ())
                # Must consume at least one approval/action authority field (consuming only `canDelete`/`editable` does not cover approval!)
                if consumed & set(exposed_strong):
                    continue
                k = (api_nid, ui_file)
                if k in seen:
                    continue
                seen.add(k)
                first_pred = preds[0]
                findings.append({
                    "severity": "MEDIUM",
                    "code": "LEGACY_STATUS_PREDICATE",
                    "endpoint": api_label,
                    "frontendFile": ui_file,
                    "line": int(first_pred.get("line") or 0),
                    "predicateExpr": str(first_pred.get("expr") or ""),
                    "unconsumedAuthorityFields": exposed_all[:8],
                    "reason": (
                        f"`{ui_file}:{first_pred.get('line', 0)}` infers UI actions via legacy status/permission predicate "
                        f"`{first_pred.get('expr', '')}` without consuming backend authority field(s) "
                        f"{', '.join(f'`{f}`' for f in exposed_all[:4])} exposed by `{api_label}`."
                    ),
                })
    findings.sort(key=lambda x: (x["frontendFile"], x["line"], x["endpoint"]))
    return findings


# ----------------------------------------------------------------------------- Rule B: Sibling Symmetry & Enum Dispatch


def analyze_sibling_symmetry(
    nodes: dict[str, Any],
    edges: list[dict[str, Any]],
    prof: dict[str, Any] | None = None,
    focus_entities: set[str] | None = None,
    changed_files: set[str] | None = None,
    changed_added_text_by_file: dict[str, str] | None = None,
    touched_methods_by_file: dict[str, set[str]] | None = None,
    mode: str = "audit",
) -> dict[str, Any]:
    """Rule B: Abstract-base hook override matrix (B1), interface sibling pattern matrix (B2), enum dispatch gaps (B3)."""
    policies = (prof or {}).get("auditPolicies") or {}
    min_group = max(3, int(policies.get("siblingAsymmetryMinGroup") or 3))
    threshold = float(policies.get("siblingAsymmetryThreshold") or 0.70)

    out_impls: dict[str, list[str]] = collections.defaultdict(list)
    for e in edges:
        if e.get("relation") == "IMPLEMENTS":
            out_impls[e["source"]].append(e["target"])

    by_base_class: dict[str, list[str]] = collections.defaultdict(list)
    by_iface: dict[str, list[str]] = collections.defaultdict(list)
    class_ancestors: dict[str, list[str]] = {}

    for nid, meta in nodes.items():
        if not nid.startswith("be:class:") or meta.get("isAbstract"):
            continue
        # Walk up to 3 hops of IMPLEMENTS so intermediate abstract bases & transitive interfaces group cleanly
        seen_sup: set[str] = set()
        anc_chain: list[str] = []
        queue: list[tuple[str, int]] = [(nid, 0)]
        while queue:
            cur, depth = queue.pop(0)
            if depth >= 3:
                continue
            cur_meta = nodes.get(cur) or {}
            cur_ext = set(cur_meta.get("extendsTypes") or ())
            cur_imp = set(cur_meta.get("implementsTypes") or ())
            for sup in out_impls.get(cur, ()):
                if sup in seen_sup:
                    continue
                sup_short = _short_name(sup)
                if _FRAMEWORK_BASE_SKIP_RE.match(sup_short):
                    continue
                seen_sup.add(sup)
                sup_meta = nodes.get(sup) or {}
                is_cls_sup = (
                    sup_short in cur_ext
                    or (not cur_imp and sup_meta.get("role") != "interface" and sup_meta.get("isAbstract"))
                )
                is_iface_sup = (
                    sup_short in cur_imp
                    or sup_meta.get("role") == "interface"
                    or (cur_meta.get("role") == "interface" and sup_short in cur_ext)
                )
                if is_cls_sup and not (cur_meta.get("role") == "interface"):
                    by_base_class[sup].append(nid)
                    anc_chain.append(sup)
                    queue.append((sup, depth + 1))
                elif is_iface_sup:
                    by_iface[sup].append(nid)
                    queue.append((sup, depth + 1))
        class_ancestors[nid] = anc_chain

    # Pre-index method spans for abstract/intermediate classes so 2-hop overrides resolve accurately
    methods_by_cls: dict[str, dict[str, dict[str, Any]]] = {}
    for cnid, cmeta in nodes.items():
        if cnid.startswith("be:class:") and cmeta.get("methodSpans"):
            methods_by_cls[cnid] = {
                str(m["name"]): m for m in cmeta["methodSpans"] if isinstance(m, dict) and m.get("name")
            }

    unfold_files: set[str] = set()
    override_asymmetries: list[dict[str, Any]] = []

    # ---- B1: Abstract/Base Class Hook Override Matrix
    for base_nid, raw_subs in sorted(by_base_class.items()):
        subs = sorted(set(raw_subs))
        if len(subs) < min_group:
            continue
        if focus_entities is not None and base_nid not in focus_entities and not (set(subs) & focus_entities):
            continue
        base_meta = nodes.get(base_nid) or {}
        base_file = str(base_meta.get("file") or "")
        if changed_files is not None:
            family_files = {base_file} | {str((nodes.get(s) or {}).get("file") or "") for s in subs}
            if not (family_files & changed_files):
                continue

        base_methods = methods_by_cls.get(base_nid) or {}
        # Collect candidate hooks overridden by >= 2 subclasses (directly or via an intermediate abstract base) with simpleReturn
        hook_overrides: dict[str, dict[str, dict[str, Any]]] = collections.defaultdict(dict)
        sub_all_overrides: dict[str, dict[str, dict[str, Any]]] = {}
        for snid in subs:
            ov_map: dict[str, dict[str, Any]] = {}
            # Walk concrete class + intermediate abstract ancestors stopping BEFORE base_nid (closest wins)
            chain = [snid]
            for anc in class_ancestors.get(snid, ()):
                if anc == base_nid:
                    break
                chain.append(anc)
            for hop_cls in chain:
                for mn, m in (methods_by_cls.get(hop_cls) or {}).items():
                    if mn in _COMMON_JVM_HOOK_SKIP or mn in ov_map:
                        continue
                    if m.get("isOverride") or mn in base_methods:
                        ov_map[mn] = m
                        if "simpleReturn" in m:
                            hook_overrides[mn][snid] = m
            sub_all_overrides[snid] = ov_map

        for hook_name, ov_subs in sorted(hook_overrides.items()):
            if len(ov_subs) < 2:
                continue
            bm = base_methods.get(hook_name)
            base_ret = _norm_simple_ret(bm["simpleReturn"]) if (bm and "simpleReturn" in bm) else "default"
            # Count simpleReturn values across all concrete subclasses
            val_counts: collections.Counter[str] = collections.Counter()
            sub_rows: list[dict[str, Any]] = []
            for snid in subs:
                smeta = nodes.get(snid) or {}
                sfile = str(smeta.get("file") or "")
                if snid in ov_subs:
                    eff = _norm_simple_ret(ov_subs[snid].get("simpleReturn", "<override>"))
                    overridden = True
                elif hook_name in sub_all_overrides.get(snid, {}):
                    raw_r = sub_all_overrides[snid][hook_name].get("simpleReturn", "<override>")
                    eff = _norm_simple_ret(raw_r) if raw_r != "<override>" else "<override>"
                    overridden = True
                else:
                    eff = f"inherited({base_ret})"
                    overridden = False
                val_counts[eff] += 1
                sub_rows.append({
                    "entity": snid,
                    "className": _short_name(snid),
                    "file": sfile,
                    "overridden": overridden,
                    "effectiveValue": eff,
                })

            # Find dominant explicit override value
            explicit_counts = collections.Counter(
                r["effectiveValue"] for r in sub_rows if r["overridden"] and not r["effectiveValue"].startswith("inherited(")
            )
            if not explicit_counts:
                continue
            maj_val, maj_cnt = explicit_counts.most_common(1)[0]
            ratio = maj_cnt / len(subs)
            eff_thresh = 0.50 if (mode == "diff" and changed_files) else threshold
            if ratio < eff_thresh or maj_cnt == len(subs):
                continue

            outliers: list[dict[str, Any]] = []
            hook_toks = _ident_tokens(hook_name) - {"uses", "require", "field", "get", "has", "is", "supports"}
            for r in sub_rows:
                if r["effectiveValue"] == maj_val:
                    continue
                # Check whether this outlier overrides a related legacy hook on the same base class
                legacy_hooks: list[str] = []
                if not r["overridden"] and hook_toks:
                    for other_mn, other_m in sub_all_overrides.get(r["entity"], {}).items():
                        if other_mn == hook_name:
                            continue
                        if len(_ident_tokens(other_mn) & hook_toks) >= 2:
                            other_ret = _norm_simple_ret(other_m["simpleReturn"]) if "simpleReturn" in other_m else "..."
                            legacy_hooks.append(f"{other_mn}() -> {other_ret}")
                out_rec = {**r}
                if legacy_hooks:
                    out_rec["relatedLegacyHooks"] = sorted(legacy_hooks)[:3]
                outliers.append(out_rec)
                if r["file"]:
                    unfold_files.add(r["file"])
            if not outliers:
                continue
            # In diff mode: fire when the diff touched this hook OR when a newly-added/edited subclass itself diverges from a >=threshold majority
            if mode == "diff" and changed_files is not None:
                fam_files = {base_file} | {r["file"] for r in sub_rows if r.get("file")}
                touched_by_span = any(
                    hook_name in (touched_methods_by_file or {}).get(f, set()) for f in fam_files
                )
                touched_by_txt = any(
                    hook_name in (changed_added_text_by_file or {}).get(f, "") for f in fam_files
                )
                changed_outliers = [o for o in outliers if o.get("file") in changed_files]
                if touched_by_span or touched_by_txt:
                    # Keep untouched outliers + any outlier that was edited without matching majority
                    pass
                elif changed_outliers and ratio >= threshold:
                    outliers = changed_outliers
                else:
                    continue

            override_asymmetries.append({
                "severity": "MEDIUM",
                "code": "SIBLING_OVERRIDE_ASYMMETRY",
                "baseClass": _short_name(base_nid),
                "baseEntity": base_nid,
                "baseFile": base_file,
                "hookMethod": hook_name,
                "baseDefault": base_ret,
                "majorityValue": maj_val,
                "majorityCount": maj_cnt,
                "totalSubclasses": len(subs),
                "ratio": round(ratio, 3),
                "outliers": outliers,
                "matrix": sub_rows,
            })

    # ---- B2: Same-Interface Sibling Implementation Pattern Asymmetry
    pattern_asymmetries: list[dict[str, Any]] = []
    for iface_nid, raw_impls in sorted(by_iface.items()):
        impls = sorted(set(raw_impls))
        if len(impls) < min_group:
            continue
        if focus_entities is not None and iface_nid not in focus_entities and not (set(impls) & focus_entities):
            continue
        iface_meta = nodes.get(iface_nid) or {}
        iface_file = str(iface_meta.get("file") or "")
        impl_files = {str((nodes.get(im) or {}).get("file") or "") for im in impls}
        if changed_files is not None and not ((impl_files | {iface_file}) & changed_files):
            continue

        # Collect domain collaborator calls per implementation
        calls_by_impl: dict[str, set[str]] = {}
        call_freq: collections.Counter[str] = collections.Counter()
        for im in impls:
            im_meta = nodes.get(im) or {}
            sig_set: set[str] = set()
            for mp in (im_meta.get("methodCollabCalls") or {}).values():
                if not isinstance(mp, dict):
                    continue
                for ctype, mlist in mp.items():
                    for mn in (mlist or ()):
                        if _PATTERN_METHOD_FILTER_RE.match(str(mn)):
                            sig_set.add(f"{ctype}.{mn}")
            calls_by_impl[im] = sig_set
            for sig_k in sig_set:
                call_freq[sig_k] += 1

        max_outliers = max(2, len(impls) // 3)
        for sig_k, cnt in call_freq.most_common(12):
            ratio_p = cnt / len(impls)
            eff_p_thresh = 0.50 if (mode == "diff" and changed_files) else max(0.65, threshold)
            if cnt < 2 or ratio_p < eff_p_thresh or cnt == len(impls):
                continue
            missing_impls = [im for im in impls if sig_k not in calls_by_impl[im]]
            if not missing_impls or len(missing_impls) > max_outliers:
                continue
            if changed_files is not None:
                m_tail = sig_k.rsplit(".", 1)[-1]
                touched_call = (
                    changed_added_text_by_file is None
                    or any(m_tail in txt for f, txt in changed_added_text_by_file.items() if f in impl_files)
                )
                changed_missing = [
                    im for im in missing_impls if str((nodes.get(im) or {}).get("file") or "") in changed_files
                ]
                if touched_call:
                    untouched_missing = [
                        im for im in missing_impls if str((nodes.get(im) or {}).get("file") or "") not in changed_files
                    ]
                    missing_impls = untouched_missing if untouched_missing else changed_missing
                elif changed_missing and ratio_p >= max(0.65, threshold):
                    missing_impls = changed_missing
                else:
                    continue
                if not missing_impls:
                    continue
            out_list = [
                {"entity": im, "className": _short_name(im), "file": str((nodes.get(im) or {}).get("file") or "")}
                for im in missing_impls
            ]
            for o in out_list:
                if o["file"]:
                    unfold_files.add(o["file"])
            pattern_asymmetries.append({
                "severity": "MEDIUM",
                "code": "SIBLING_IMPL_PATTERN_ASYMMETRY",
                "interface": _short_name(iface_nid),
                "interfaceEntity": iface_nid,
                "interfaceFile": iface_file,
                "implFiles": sorted(f for f in impl_files if f),
                "patternCall": sig_k,
                "coveredCount": cnt,
                "totalImpls": len(impls),
                "ratio": round(ratio_p, 3),
                "outliers": out_list,
            })

    # ---- B3: Enum Dispatch Map Coverage Gap
    enum_entries_by_name: dict[str, list[tuple[str, str, list[str]]]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        if nid.startswith("be:class:") and meta.get("enumConstants"):
            ec = list(meta["enumConstants"])
            if len(ec) >= 4:
                enum_entries_by_name[_short_name(nid)].append((nid, str(meta.get("file") or ""), ec))

    uses_enum_by_src: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        if e.get("relation") == "USES_ENUM":
            uses_enum_by_src[str(e.get("source") or "")].add(str(e.get("target") or ""))

    def _resolve_enum_entry(disp_nid: str, disp_file: str, enm: str) -> tuple[str, str, list[str]] | None:
        cands = enum_entries_by_name.get(enm) or []
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        linked = [c for c in cands if c[0] in uses_enum_by_src.get(disp_nid, ())]
        if len(linked) == 1:
            return linked[0]
        # Prefer unique longest common directory prefix match
        d_parts = disp_file.split("/")
        scored: list[tuple[int, tuple[str, str, list[str]]]] = []
        for c in cands:
            e_parts = c[1].split("/")
            pfx = 0
            for a, b in zip(d_parts, e_parts):
                if a == b:
                    pfx += 1
                else:
                    break
            scored.append((pfx, c))
        scored.sort(key=lambda x: -x[0])
        if len(scored) >= 2 and scored[0][0] > scored[1][0]:
            return scored[0][1]
        return None

    enum_dispatch_gaps: list[dict[str, Any]] = []
    enum_by_nid: dict[str, tuple[str, str, list[str]]] = {
        enid: (enid, efile, ec)
        for elist in enum_entries_by_name.values()
        for enid, efile, ec in elist
    }
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:") or not meta.get("enumDispatches"):
            continue
        cfile = str(meta.get("file") or "")
        for disp in meta["enumDispatches"]:
            enm = str(disp.get("enum") or "")
            resolved_e = _resolve_enum_entry(nid, cfile, enm) if enm else None
            if not resolved_e and not enm:
                # Resolve unqualified Java `switch (e) { case A: ... }` against enums actually used by this class
                disp_set = set(disp.get("constants") or ())
                cand_es: list[tuple[int, tuple[str, str, list[str]]]] = []
                for used_enid in uses_enum_by_src.get(nid, ()):
                    entry_e = enum_by_nid.get(used_enid)
                    if not entry_e:
                        continue
                    ov = len(disp_set & set(entry_e[2]))
                    if ov >= 3 and ov >= len(disp_set) * 0.7:
                        cand_es.append((ov, entry_e))
                if len(cand_es) == 1:
                    resolved_e = cand_es[0][1]
                    enm = _short_name(resolved_e[0])
            if not resolved_e:
                continue
            enum_nid, enum_file, all_c = resolved_e
            if focus_entities is not None and nid not in focus_entities and enum_nid not in focus_entities:
                continue
            if changed_files is not None and cfile not in changed_files and (not enum_file or enum_file not in changed_files):
                continue
            used = set(disp.get("constants") or ()) & set(all_c)
            missing = [c for c in all_c if c not in used]
            if not missing or len(missing) > 2:
                continue
            if len(used) / len(all_c) < 0.70:
                continue
            enum_dispatch_gaps.append({
                "severity": "MEDIUM",
                "code": "ENUM_DISPATCH_COVERAGE_GAP",
                "file": cfile,
                "entity": nid,
                "enumEntity": enum_nid,
                "enumFile": enum_file,
                "line": int(disp.get("line") or 0),
                "enum": enm,
                "coveredCount": len(used),
                "totalCount": len(all_c),
                "missingConstants": missing,
            })

    return {
        "overrideAsymmetries": override_asymmetries,
        "patternAsymmetries": pattern_asymmetries,
        "enumDispatchGaps": enum_dispatch_gaps,
        "unfoldFiles": unfold_files,
    }


# ----------------------------------------------------------------------------- Rule C: Coupled Contract Triplets


def _normalize_member_path(raw: str) -> str:
    s = raw.replace("\\", "/").strip()
    if ":" in s and not Path(s).drive:
        alias, rest = s.split(":", 1)
        while rest.startswith("./"):
            rest = rest[2:]
        return f"{alias}:{rest.lstrip('/')}"
    while s.startswith("./"):
        s = s[2:]
    return s


def _canonical_member_variants(
    raw_path: str,
    prof: dict[str, Any],
    sib_map: dict[str, dict[str, Any]] | None = None,
) -> set[str]:
    """Return same-repo canonical path variants (e.g. `web:src/a.vue` <-> `web:a.vue`) without cross-repo suffix leaks."""
    mp = _normalize_member_path(raw_path)
    out = {mp}
    if ":" in mp and not Path(mp).drive:
        alias, rest = mp.split(":", 1)
        sib_cfg = (prof.get("siblingRepos") or {}).get(alias)
        src_base = str(
            (sib_cfg.get("srcBase") if isinstance(sib_cfg, dict) else "")
            or ((sib_map or {}).get(alias) or {}).get("srcBase")
            or ""
        ).strip("/")
        if src_base:
            if rest.startswith(src_base + "/"):
                out.add(f"{alias}:{rest[len(src_base) + 1 :]}")
            else:
                out.add(f"{alias}:{src_base}/{rest}")
    return out


def _is_readonly_member(member_path: str, prof: dict[str, Any], sib_map: dict[str, dict[str, Any]] | None = None) -> bool:
    if ":" not in member_path or Path(member_path).drive:
        return False
    alias = member_path.split(":", 1)[0]
    if sib_map and alias in sib_map:
        return bool(sib_map[alias].get("readOnly", False))
    sib_cfg = (prof.get("siblingRepos") or {}).get(alias)
    return bool(sib_cfg.get("readOnly", False)) if isinstance(sib_cfg, dict) else False


def check_coupled_triplets(
    deltas: dict[str, dict[str, Any]],
    prof: dict[str, Any],
    sib_map: dict[str, dict[str, Any]] | None = None,
    strip_comment_fn: Any = None,
    is_log_only_fn: Any = None,
) -> list[dict[str, Any]]:
    """Rule C: Declared Badge-List-Action coupled triplets (HIGH for writable strict peers, MEDIUM for readOnly peers)."""
    triplets = prof.get("coupledTriplets") or []
    if not triplets or not deltas:
        return []
    # Index deltas strictly by same-repo canonical path variants (never cross-repo bare suffix!)
    delta_by_canon: dict[str, tuple[str, dict[str, Any]]] = {}
    changed_canon: set[str] = set()
    for dk, dv in deltas.items():
        variants = _canonical_member_variants(dk, prof, sib_map)
        if dv.get("rawSiblingRel"):
            variants |= _canonical_member_variants(str(dv["rawSiblingRel"]), prof, sib_map)
        changed_canon.update(variants)
        for v in variants:
            delta_by_canon.setdefault(v, (dk, dv))

    findings: list[dict[str, Any]] = []
    for trip in triplets:
        if not isinstance(trip, dict):
            continue
        tid = str(trip.get("id") or "triplet")
        members_map = trip.get("members") or {}
        if not isinstance(members_map, dict) or len(members_map) < 2:
            continue
        raw_kws = trip.get("triggerKeywords")
        kws = tuple(str(k).strip() for k in raw_kws if str(k).strip()) if raw_kws else _DEFAULT_TRIPLET_TRIGGER_KEYWORDS
        word_kws = {kw.lower() for kw in kws if _PURE_WORD_KW_RE.match(kw)}
        punct_kw_res = [
            re.compile(rf"(?<![A-Za-z0-9_]){re.escape(kw)}(?![A-Za-z0-9_])", re.I)
            for kw in kws
            if not _PURE_WORD_KW_RE.match(kw)
        ]
        is_strict = bool(trip.get("strict", False))

        # Determine which member roles were edited with real, non-comment trigger-keyword code lines
        triggered_roles: dict[str, str] = {}
        role_files: dict[str, list[str]] = {}
        for role_k, flist in members_map.items():
            norm_fs = [_normalize_member_path(f) for f in (flist or ()) if str(f).strip()]
            role_files[str(role_k)] = norm_fs
            for mf in norm_fs:
                matched_pair = None
                for mv in _canonical_member_variants(mf, prof, sib_map):
                    if mv in delta_by_canon:
                        matched_pair = delta_by_canon[mv]
                        break
                if not matched_pair:
                    continue
                dk, delta = matched_pair
                if delta.get("isDeleted") or (is_log_only_fn is not None and is_log_only_fn(dk, delta)):
                    continue
                eff_add = delta["effectiveAdded"] if "effectiveAdded" in delta else (delta.get("added") or ())
                eff_rem = delta["effectiveRemoved"] if "effectiveRemoved" in delta else (delta.get("removed") or ())
                eff_lines = list(eff_add) + list(eff_rem)
                if strip_comment_fn is not None:
                    eff_lines = [strip_comment_fn(dk, ln) for ln in eff_lines]
                joined = "\n".join(ln for ln in eff_lines if ln and ln.strip())
                if not joined:
                    continue
                hit_kw = bool(word_kws and (_extract_code_kw_tokens(joined) & word_kws)) or any(
                    kr.search(joined) for kr in punct_kw_res
                )
                if hit_kw:
                    triggered_roles[str(role_k)] = mf
                    break

        if not triggered_roles:
            continue

        edited_role, edited_file = next(iter(sorted(triggered_roles.items())))
        for peer_role, peer_files in sorted(role_files.items()):
            if peer_role in triggered_roles or not peer_files:
                continue
            # Check if ANY file in peer_role was changed in deltas (using same-repo canonical matching)
            if any(
                bool(_canonical_member_variants(pf, prof, sib_map) & changed_canon)
                for pf in peer_files
            ):
                continue
            target_peer = peer_files[0]
            peer_ro = all(_is_readonly_member(pf, prof, sib_map) for pf in peer_files)
            if peer_ro:
                sev = "MEDIUM"
                code = "COUPLED_TRIPLET_READONLY_PEER"
                msg = (
                    f"Coupled triplet `{tid}`: edited `{edited_role}` (`{edited_file}`) on filter/status/permission logic, "
                    f"while read-only `{peer_role}` peer `{target_peer}` cannot be edited in this repo — verify alignment & issue a frontend receipt."
                )
            else:
                sev = "HIGH" if is_strict else "MEDIUM"
                code = "COUPLED_TRIPLET_UNSYNCED"
                msg = (
                    f"Coupled triplet `{tid}`: edited `{edited_role}` (`{edited_file}`) on filter/status/permission logic, "
                    f"but coupled `{peer_role}` peer `{target_peer}` was untouched (sync or add `// cotouch-ack: {tid}`)."
                )
            findings.append({
                "code": code,
                "severity": sev,
                "editedFile": edited_file,
                "missingFile": target_peer,
                "tripletId": tid,
                "editedRole": edited_role,
                "missingRole": peer_role,
                "readOnlyPeer": peer_ro,
                "message": msg,
            })
    return findings


def verify_coupled_triplets(
    inv: dict[str, Any],
    prof: dict[str, Any],
    root: Path,
) -> tuple[list[str], list[str]]:
    """Verify declared `coupledTriplets` members exist and `portTripletCoverage` interfaces are 100% covered."""
    errors: list[str] = []
    warnings: list[str] = []
    triplets = prof.get("coupledTriplets") or []
    port_covs = prof.get("portTripletCoverage") or []
    if not triplets and not port_covs:
        return errors, warnings

    primary_rels = set(inv.get("primaryRels") or ())
    sibs = inv.get("siblings") or {}

    def _member_exists(mpath: str) -> bool:
        mp = _normalize_member_path(mpath)
        if ":" in mp and not Path(mp).drive:
            alias, rest = mp.split(":", 1)
            if alias not in sibs:
                return False  # Unknown/typo sibling alias MUST fail verify, never silently pass
            si = sibs[alias]
            if not si.get("available"):
                return True  # Known sibling currently offline/degraded is already reported by sibling check
            s_files = set(si.get("files") or ())
            src_base = str(((prof.get("siblingRepos") or {}).get(alias) or {}).get("srcBase") or si.get("srcBase") or "").strip("/")
            alt = rest[len(src_base) + 1 :] if (src_base and rest.startswith(src_base + "/")) else rest
            if rest in s_files or alt in s_files:
                return True
            repo_base = si.get("abs") or si.get("root")
            if repo_base and ((Path(repo_base) / rest).is_file() or (Path(repo_base) / alt).is_file()):
                return True
            src_root = si.get("srcRoot")
            if src_root and (Path(src_root) / alt).is_file():
                return True
            return False
        return mp in primary_rels or (root / mp).is_file()

    files_by_role: dict[str, set[str]] = collections.defaultdict(set)
    for trip in triplets:
        if not isinstance(trip, dict):
            continue
        tid = str(trip.get("id") or "triplet")
        for role_k, flist in (trip.get("members") or {}).items():
            for mf in (flist or ()):
                nmp = _normalize_member_path(str(mf))
                files_by_role[str(role_k)].update(_canonical_member_variants(nmp, prof, sibs))
                if not _member_exists(nmp):
                    errors.append(f"DEAD_TRIPLET_MEMBER: {tid} ({role_k}={nmp} not found)")

    if port_covs:
        nodes = inv.get("entityNodes") or {}
        edges = inv.get("edges") or []
        out_impls: dict[str, list[str]] = collections.defaultdict(list)
        for e in edges:
            if e.get("relation") == "IMPLEMENTS":
                out_impls[str(e.get("source") or "")].append(str(e.get("target") or ""))
        impls_of_iface: dict[str, set[str]] = collections.defaultdict(set)
        for nid, src_meta in nodes.items():
            if not nid.startswith("be:class:") or src_meta.get("isAbstract") or not src_meta.get("file"):
                continue
            sfile = _normalize_member_path(str(src_meta["file"]))
            # Walk up to 3 hops of IMPLEMENTS so `Impl extends AbstractPortBase implements TargetPort` is tracked
            seen_s: set[str] = set()
            q = [(nid, 0)]
            while q:
                cur, d = q.pop(0)
                if d >= 3:
                    continue
                for sup in out_impls.get(cur, ()):
                    if sup in seen_s:
                        continue
                    seen_s.add(sup)
                    impls_of_iface[_short_name(sup)].add(sfile)
                    q.append((sup, d + 1))
        for pc in port_covs:
            if not isinstance(pc, dict):
                continue
            iface = str(pc.get("interface") or "").strip()
            mrole = str(pc.get("memberRole") or "counter").strip()
            sev = str(pc.get("severity") or "ERROR").upper()
            if not iface:
                continue
            registered = files_by_role.get(mrole, set())
            for impl_file in sorted(impls_of_iface.get(iface, ())):
                if not (_canonical_member_variants(impl_file, prof, sibs) & registered):
                    msg = f"UNCOVERED_TRIPLET_PORT_IMPL: {iface} impl `{impl_file}` missing from coupledTriplets.{mrole}"
                    if sev == "WARN":
                        warnings.append(msg)
                    else:
                        errors.append(msg)
    return errors, warnings


# ----------------------------------------------------------------------------- Rule D: Sequential Write Version Drift


def _endpoint_version_guards(
    api_nid: str,
    nodes: dict[str, Any],
    in_by: dict[str, list[dict[str, Any]]],
    out_by: dict[str, list[dict[str, Any]]],
    prof: dict[str, Any] | None = None,
) -> list[tuple[str, bool]]:
    """Return `[(guard_annotation_name, advances_version), ...]` for an `api:*` write endpoint."""
    api_meta = nodes.get(api_nid) or {}
    if str(api_meta.get("method") or "ANY").upper() not in ("POST", "PUT", "PATCH", "DELETE"):
        return []
    policies = (prof or {}).get("auditPolicies") or {}
    cfg_guards: dict[str, set[str]] = {}
    for g in (policies.get("versionGuardAnnotations") or ()):
        if isinstance(g, dict) and g.get("annotation"):
            anm = str(g["annotation"]).lstrip("@")
            no_adv = {str(x).replace(" ", "") for x in (g.get("noAdvanceArgs") or ())}
            cfg_guards[anm] = no_adv

    # Also collect AOP annotations advising this endpoint's controller
    advised_annots: set[str] = set()
    for oe in out_by.get(api_nid, ()):
        if oe.get("relation") == "HANDLED_BY":
            ctrl_nid = oe["target"]
            for ie in in_by.get(ctrl_nid, ()):
                if ie.get("relation") == "ADVISES":
                    for sym in (ie.get("symbols") or ()):
                        if isinstance(sym, str) and sym.startswith("@"):
                            advised_annots.add(sym[1:])

    out: list[tuple[str, bool]] = []
    for ga in (api_meta.get("guardAnnotations") or ()):
        if not isinstance(ga, dict) or not ga.get("name"):
            continue
        anm = str(ga["name"])
        norm_anm = re.sub(r"[^a-z0-9]", "", anm.rsplit(".", 1)[-1].strip().lower())
        if norm_anm in _AUTH_EXEMPT_ANNOT_NAMES:
            continue
        if anm not in cfg_guards and _NON_VERSION_GUARD_RE.search(anm):
            continue
        is_ver_guard = (anm in cfg_guards) or (anm in advised_annots and bool(_VERSION_GUARD_HINT_RE.search(anm))) or bool(
            re.search(r"(?:WriteGuard|OptimisticLock|VersionCheck|WriteContext|ProjectAccess|DocAccess)", anm)
        )
        if not is_ver_guard:
            continue
        args = ga.get("args") or {}
        advances = True
        no_adv_cfg = cfg_guards.get(anm, set())
        for k, v in args.items():
            kv_norm = f"{k}={v}".replace(" ", "")
            if kv_norm in no_adv_cfg:
                advances = False
                break
            if k in _DEFAULT_NO_ADVANCE_ARGS and str(v).strip().lower() == _DEFAULT_NO_ADVANCE_ARGS[k]:
                advances = False
                break
        out.append((anm, advances))
    return out


def detect_sequential_write_version_drift(
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
    prof: dict[str, Any] | None = None,
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule D: One UI handler sequentially invokes two write endpoints sharing a version-advancing guard without refresh."""
    fq = (filter_query or "").strip().lower()
    ep_guards_cache: dict[str, dict[str, bool]] = {}
    for nid in nodes:
        if nid.startswith("api:"):
            gs = _endpoint_version_guards(nid, nodes, in_by, out_by, prof=prof)
            if gs:
                ep_guards_cache[nid] = {anm: adv for anm, adv in gs}
    if not ep_guards_cache:
        return []

    def _sym_matches_http_edge(sym: str, he: dict[str, Any], total_all_http_on_node: int) -> bool:
        tail = sym.rsplit(".", 1)[-1]
        h_syms = he.get("symbols") or ()
        if h_syms:
            return sym in h_syms or tail in h_syms
        if _READ_CALL_PREFIX_RE.match(tail):
            return False
        if total_all_http_on_node == 1:
            return True
        sym_toks = _ident_tokens(tail) - {"api", "get", "post", "put", "delete", "req", "request", "call", "fetch", "route"}
        if not sym_toks:
            return False
        raw_p = str(he.get("target") or "")[4:].split(" ", 1)[-1]
        segs = [sg for sg in raw_p.split("/") if sg and not sg.startswith(("{", ":"))]
        if not segs:
            return False
        # Require overlapping token with the endpoint's terminal action segment (prevents `/mid-review/*` leaking across cancel/skip/withdraw)
        action_toks = {t.lower() for t in re.findall(r"[A-Za-z0-9]+", segs[-1]) if len(t) >= 3}
        return bool(sym_toks & action_toks)

    def _resolve_sym_to_apis(start_nid: str, sym: str) -> list[str]:
        found: list[str] = []
        sym_head = sym.split(".", 1)[0]
        all_direct_http = [oe for oe in out_by.get(start_nid, ()) if oe.get("relation") == "CALLS_HTTP"]
        for oe in all_direct_http:
            if oe["target"] in ep_guards_cache and _sym_matches_http_edge(sym, oe, len(all_direct_http)):
                found.append(oe["target"])
        if found:
            return found
        # 1-2 hop FE_IMPORTS / DEPENDS_ON
        q = [(start_nid, 0)]
        visited = {start_nid}
        while q:
            cur, d = q.pop(0)
            if d >= 2:
                continue
            for oe in out_by.get(cur, ()):
                if oe.get("relation") not in ("FE_IMPORTS", "DEPENDS_ON"):
                    continue
                tgt = oe["target"]
                e_syms = set(oe.get("symbols") or ())
                if d == 0 and e_syms and sym not in e_syms and sym_head not in e_syms:
                    continue
                all_tgt_http = [he for he in out_by.get(tgt, ()) if he.get("relation") == "CALLS_HTTP"]
                for he in all_tgt_http:
                    if he["target"] in ep_guards_cache and _sym_matches_http_edge(sym, he, len(all_tgt_http)):
                        if he["target"] not in found:
                            found.append(he["target"])
                if tgt not in visited:
                    visited.add(tgt)
                    q.append((tgt, d + 1))
        return found

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for fe_nid, meta in sorted(nodes.items()):
        chains = meta.get("sequentialWriteChains")
        if not chains:
            continue
        ffile = str(meta.get("file") or "")
        if in_scope_fn is not None and ffile and not in_scope_fn(ffile):
            continue
        for ch in chains:
            if ch.get("hasIntermediateRefresh"):
                continue
            eps_a = _resolve_sym_to_apis(fe_nid, str(ch.get("firstCall") or ""))
            eps_b = _resolve_sym_to_apis(fe_nid, str(ch.get("secondCall") or ""))
            if not eps_a or not eps_b or len(eps_a) > 2 or len(eps_b) > 2:
                continue
            if len(eps_a) > 1 and set(eps_a) == set(eps_b):
                continue
            for ep_a in eps_a:
                ga_map = ep_guards_cache.get(ep_a) or {}
                for ep_b in eps_b:
                    if ep_a == ep_b:
                        continue
                    gb_map = ep_guards_cache.get(ep_b) or {}
                    shared_advancing = sorted(
                        anm for anm in (set(ga_map) & set(gb_map))
                        if ga_map[anm] and gb_map[anm]
                    )
                    if not shared_advancing:
                        continue
                    ep_a_file = str((nodes.get(ep_a) or {}).get("file") or "")
                    ep_b_file = str((nodes.get(ep_b) or {}).get("file") or "")
                    if focus_files is not None and not ({ffile, ep_a_file, ep_b_file} & focus_files):
                        continue
                    lbl_a = ep_a[4:]
                    lbl_b = ep_b[4:]
                    if fq and fq not in f"{ffile} {lbl_a} {lbl_b}".lower():
                        continue
                    k = (ffile, ep_a, ep_b)
                    if k in seen:
                        continue
                    seen.add(k)
                    ann_s = ", ".join(f"@{a}" for a in shared_advancing[:2])
                    findings.append({
                        "severity": "MEDIUM",
                        "code": "SEQUENTIAL_WRITE_VERSION_DRIFT",
                        "frontendFile": ffile,
                        "line": int(ch.get("line") or 0),
                        "enclosingFn": str(ch.get("enclosingFn") or ""),
                        "firstEndpoint": lbl_a,
                        "secondEndpoint": lbl_b,
                        "firstBackendFile": ep_a_file,
                        "secondBackendFile": ep_b_file,
                        "guardAnnotations": shared_advancing,
                        "sharesWriteContext": bool(ch.get("sharesWriteContext")),
                        "reason": (
                            f"`{ffile}:{ch.get('line', 0)}` (`{ch.get('enclosingFn', '')}`) calls `{lbl_a}` then `{lbl_b}` "
                            f"without refreshing write context; both endpoints advance version under {ann_s}."
                        ),
                    })
    findings.sort(key=lambda x: (x["frontendFile"], x["line"], x["firstEndpoint"]))
    return findings


# ----------------------------------------------------------------------------- Rule E: Narrow Call-Guard Subset


def detect_narrow_call_guards(
    nodes: dict[str, Any],
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule E: Predicate guard checks map-key set `S'` that is a strict proper subset of target function's key set `S`."""
    fq = (filter_query or "").strip().lower()
    method_keys: dict[tuple[str, str], set[str]] = {}
    by_simple_cls: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        if not nid.startswith("be:class:"):
            continue
        by_simple_cls[_short_name(nid)].append(nid)
        for m in (meta.get("methodSpans") or ()):
            if isinstance(m, dict) and m.get("name") and m.get("mapKeys"):
                ks = {str(x) for x in m["mapKeys"] if str(x)}
                if len(ks) >= 2:
                    method_keys.setdefault((nid, str(m["name"])), set()).update(ks)

    if not method_keys:
        return []

    def _resolve_keys(owner_nid: str, cls_name: str, mname: str) -> tuple[str, set[str]]:
        if not cls_name:
            ks = method_keys.get((owner_nid, mname))
            if ks:
                return f"{_short_name(owner_nid)}#{mname}", ks
            return "", set()
        for cnid in by_simple_cls.get(cls_name, ()):
            ks = method_keys.get((cnid, mname))
            if ks:
                return f"{cls_name}#{mname}", ks
        return "", set()

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()
    for nid, meta in sorted(nodes.items()):
        pairs = meta.get("guardCallPairs")
        if not pairs:
            continue
        cfile = str(meta.get("file") or "")
        if in_scope_fn is not None and cfile and not in_scope_fn(cfile):
            continue
        for gp in pairs:
            g_sym, g_keys = _resolve_keys(nid, str(gp.get("guardClass") or ""), str(gp.get("guardMethod") or ""))
            t_sym, t_keys = _resolve_keys(nid, str(gp.get("targetClass") or ""), str(gp.get("targetMethod") or ""))
            if len(g_keys) < 2 or len(t_keys) < 3:
                continue
            if not (g_keys < t_keys):
                continue
            uncovered = sorted(t_keys - g_keys)
            # Filter if focus_files specified (allow hitting when caller, guard class, or target class changed)
            if focus_files is not None:
                rel_files = {cfile}
                for cn in (gp.get("guardClass"), gp.get("targetClass")):
                    if cn:
                        for cnid in by_simple_cls.get(str(cn), ()):
                            rf = str((nodes.get(cnid) or {}).get("file") or "")
                            if rf:
                                rel_files.add(rf)
                if not (rel_files & focus_files):
                    continue
            ln = int(gp.get("line") or 0)
            if fq and fq not in f"{cfile} {g_sym} {t_sym}".lower():
                continue
            k = (cfile, ln, g_sym, t_sym)
            if k in seen:
                continue
            seen.add(k)
            findings.append({
                "severity": "MEDIUM",
                "code": "NARROW_CALL_GUARD_SUBSET",
                "file": cfile,
                "line": ln,
                "enclosingMethod": str(gp.get("enclosingMethod") or ""),
                "guardSymbol": g_sym,
                "targetSymbol": t_sym,
                "guardKeys": sorted(g_keys),
                "uncoveredKeys": uncovered[:12],
                "reason": (
                    f"`{cfile}:{ln}` guards `{t_sym}` behind `{g_sym}` whose checked key set ({len(g_keys)} keys) "
                    f"is a strict subset of `{t_sym}` ({len(t_keys)} keys); uncovered key(s): "
                    f"{', '.join(f'`{u}`' for u in uncovered[:6])}."
                ),
            })
    findings.sort(key=lambda x: (x["file"], x["line"], x["targetSymbol"]))
    return findings


# ----------------------------------------------------------------------------- Rule F: Overlay Z-Index, Endpoint Replacements & Multi-Read Projections


def detect_teleport_static_zindex(
    nodes: dict[str, Any],
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule F1: Vue `<Teleport to="body">` overlay uses hardcoded CSS `z-index` without dynamic `useZIndex`."""
    fq = (filter_query or "").strip().lower()
    findings: list[dict[str, Any]] = []
    for nid, meta in sorted(nodes.items()):
        hits = meta.get("teleportStaticZIndex")
        if not hits:
            continue
        ffile = str(meta.get("file") or "")
        if in_scope_fn is not None and ffile and not in_scope_fn(ffile):
            continue
        if focus_files is not None and ffile not in focus_files:
            continue
        if fq and fq not in ffile.lower():
            continue
        for h in hits:
            findings.append({
                "severity": "MEDIUM",
                "code": "TELEPORT_STATIC_ZINDEX",
                "frontendFile": ffile,
                "line": int(h.get("line") or 0),
                "teleportLine": int(h.get("teleportLine") or 0),
                "zIndex": int(h.get("zIndex") or 0),
                "reason": (
                    f"`{ffile}:{h.get('line', 0)}` uses `<Teleport to=\"body\">` (L{h.get('teleportLine', 0)}) "
                    f"with hardcoded `z-index: {h.get('zIndex', 0)}` and no dynamic `useZIndex`/`nextZIndex`, "
                    "which can be occluded behind stacked modal overlays."
                ),
            })
    findings.sort(key=lambda x: (x["frontendFile"], x["line"]))
    return findings


def detect_endpoint_replacements(
    nodes: dict[str, Any],
    api_to_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]],
    prof: dict[str, Any] | None = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule F2: Profile-declared deprecated endpoints (e.g. `route/steps` -> `route/projection`) called in specified UI contexts."""
    policies = (prof or {}).get("auditPolicies") or {}
    rules = policies.get("endpointReplacements") or []
    if not rules:
        return []
    fq = (filter_query or "").strip().lower()
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for api_nid, cons_list in sorted(api_to_consumers.items()):
        api_meta = nodes.get(api_nid) or {}
        ep_m = str(api_meta.get("method") or "ANY")
        ep_p = str(api_meta.get("path") or api_nid[4:].split(" ", 1)[-1])
        ep_lbl = f"{ep_m} {ep_p}"
        for rule in rules:
            if not isinstance(rule, dict) or not rule.get("from"):
                continue
            if not _endpoint_matches_pattern(ep_m, ep_p, str(rule["from"])):
                continue
            ctx_globs = [str(g) for g in (rule.get("contextGlobs") or ()) if str(g).strip()]
            to_lbl = str(rule.get("to") or "")
            for client_nid, _, cons in cons_list:
                cand_files = list(dict.fromkeys(list(cons.get("uiFiles") or ()) + [str((nodes.get(client_nid) or {}).get("file") or "")]))
                for cf in cand_files:
                    if not cf:
                        continue
                    if ctx_globs and not (glob_match(cf, ctx_globs) or glob_match(cf.split(":", 1)[-1], ctx_globs)):
                        continue
                    if focus_files is not None and cf not in focus_files:
                        continue
                    if fq and fq not in f"{ep_lbl} {cf}".lower():
                        continue
                    k = (api_nid, cf, to_lbl)
                    if k in seen:
                        continue
                    seen.add(k)
                    findings.append({
                        "severity": "MEDIUM",
                        "code": "DEPRECATED_ENDPOINT_PROJECTION_HINT",
                        "endpoint": ep_lbl,
                        "recommendedEndpoint": to_lbl,
                        "frontendFile": cf,
                        "reason": f"`{cf}` calls `{ep_lbl}` in a context configured to prefer `{to_lbl}`.",
                    })
    return findings


def collect_multi_read_projections(
    nodes: dict[str, Any],
    edges: list[dict[str, Any]],
    written_tables: set[str],
    seed_files: set[str],
) -> list[dict[str, Any]]:
    """Rule F3: Surface independent read-model / snapshot projection readers when a seed writes to a shared table."""
    if not written_tables:
        return []
    # Map mappers/entities -> tables so 1-hop `CALLS_REPO` -> Mapper -> `READS_TABLE`/`MAPS_TABLE` resolves too;
    # exclude direct writers of the table so write Repositories aren't surfaced as independent read projections.
    mapper_to_tables: dict[str, set[str]] = collections.defaultdict(set)
    writers_by_table: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        rel_e = e.get("relation")
        src = str(e.get("source") or "")
        tgt = str(e.get("target") or "")
        if tgt.startswith("db:table:"):
            tbl = tgt[len("db:table:") :]
            if tbl not in written_tables:
                continue
            if rel_e in ("READS_TABLE", "MAPS_TABLE"):
                mapper_to_tables[src].add(tbl)
            elif rel_e == "WRITES_TABLE":
                writers_by_table[tbl].add(src)
    for e in edges:
        if e.get("relation") == "CALLS_REPO_WRITE":
            src = str(e.get("source") or "")
            tgt = str(e.get("target") or "")
            for tbl in mapper_to_tables.get(tgt, ()):
                writers_by_table[tbl].add(src)

    readers_by_table: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
    seen_rt: set[tuple[str, str]] = set()

    def _maybe_add_reader(src: str, tbl: str) -> None:
        smeta = nodes.get(src) or {}
        if smeta.get("role") == "mapper" or src in writers_by_table.get(tbl, ()):
            return
        sfile = str(smeta.get("file") or "")
        if not sfile or sfile in seed_files:
            return
        sname = _short_name(src)
        if _READ_MODEL_NAME_RE.search(sname) or _READ_MODEL_NAME_RE.search(sfile):
            if (tbl, sfile) not in seen_rt:
                seen_rt.add((tbl, sfile))
                readers_by_table[tbl].append({"entity": src, "name": sname, "file": sfile})

    for e in edges:
        rel_e = e.get("relation")
        src = str(e.get("source") or "")
        tgt = str(e.get("target") or "")
        if rel_e == "READS_TABLE" and tgt.startswith("db:table:"):
            tbl = tgt[len("db:table:") :]
            if tbl in written_tables:
                _maybe_add_reader(src, tbl)
        elif rel_e in ("CALLS_REPO", "DEPENDS_ON") and tgt in mapper_to_tables:
            for tbl in mapper_to_tables[tgt]:
                _maybe_add_reader(src, tbl)
    out: list[dict[str, Any]] = []
    for tbl, rlist in sorted(readers_by_table.items()):
        if len(rlist) >= 2:
            out.append({"table": tbl, "readers": sorted(rlist, key=lambda r: r["file"])[:8]})
    return out[:5]


# ----------------------------------------------------------------------------- Optional `e2e_harness` YAML Validator


_E2E_HARNESS_BLOCK_RE = re.compile(r"```ya?ml\s+e2e_harness\s*\r?\n([\s\S]*?)```", re.I)


def _strip_yaml_inline_comment(raw_ln: str) -> str:
    in_sq = False
    in_dq = False
    esc = False
    for idx, ch in enumerate(raw_ln):
        if esc:
            esc = False
            continue
        if in_dq and ch == "\\":
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if idx == 0 or raw_ln[idx - 1].isspace():
                return raw_ln[:idx].rstrip()
    return raw_ln.rstrip()


def parse_e2e_harness_yaml(block: str) -> dict[str, Any]:
    """Zero-dependency parser for structured `e2e_harness` YAML blocks inside `flows/*.md`."""
    flow_id = ""
    gates: list[dict[str, str]] = []
    cur_gate: dict[str, str] | None = None
    in_gates = False
    gates_indent = 0
    item_indent: int | None = None
    for raw_ln in block.splitlines():
        ln = _strip_yaml_inline_comment(raw_ln)
        if not ln.strip():
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        stripped = ln.strip()
        if in_gates and indent <= gates_indent and not stripped.startswith("- "):
            in_gates = False
        if not in_gates and stripped.startswith("flow_id:"):
            flow_id = stripped.split(":", 1)[1].strip().strip("'\"")
            continue
        if stripped.startswith("mandatory_gates:"):
            in_gates = True
            gates_indent = indent
            item_indent = None
            continue
        if in_gates:
            if stripped.startswith("- "):
                if item_indent is None:
                    item_indent = indent
                if indent > item_indent:
                    # Nested sub-list inside current gate (e.g. `roles: \n  - A`); ignore rather than starting a bogus gate
                    continue
                if cur_gate is not None:
                    gates.append(cur_gate)
                cur_gate = {}
                rest = stripped[2:].strip()
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    cur_gate[k.strip()] = v.strip().strip("'\"")
            elif cur_gate is not None and ":" in stripped:
                base_ind = item_indent if item_indent is not None else gates_indent
                if indent > base_ind:
                    k, v = stripped.split(":", 1)
                    k = k.strip()
                    if indent <= base_ind + 2 or k not in cur_gate:
                        cur_gate[k] = v.strip().strip("'\"")
    if cur_gate is not None:
        gates.append(cur_gate)
    return {"flow_id": flow_id, "mandatory_gates": gates}


def verify_e2e_harnesses(
    flow_docs: list[tuple[str, str]],
    prof: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Validate any `e2e_harness` YAML blocks in `flows/*.md` (and require them when opted-in via `auditPolicies`)."""
    errors: list[str] = []
    warnings: list[str] = []
    policies = (prof or {}).get("auditPolicies") or {}
    require_on_flows = bool(policies.get("requireE2eHarnessOnFlows", False))
    for rel, text in sorted(flow_docs):
        blocks = _E2E_HARNESS_BLOCK_RE.findall(text)
        if not blocks:
            if require_on_flows:
                errors.append(f"MISSING_E2E_HARNESS: {rel} (no ```yaml e2e_harness block)")
            continue
        for idx, blk in enumerate(blocks, start=1):
            parsed = parse_e2e_harness_yaml(blk)
            if not parsed["flow_id"]:
                errors.append(f"INVALID_E2E_HARNESS: {rel} (block #{idx} missing flow_id)")
            if not parsed["mandatory_gates"]:
                errors.append(f"INVALID_E2E_HARNESS: {rel} (block #{idx} has empty mandatory_gates)")
                continue
            seen_ids: set[str] = set()
            for gi, gate in enumerate(parsed["mandatory_gates"], start=1):
                gid = gate.get("id", "")
                tkey = gate.get("required_trace_key", "")
                if not gid or not tkey:
                    errors.append(
                        f"INVALID_E2E_HARNESS: {rel} (gate #{gi} must define both `id` and `required_trace_key`)"
                    )
                elif gid in seen_ids:
                    errors.append(f"INVALID_E2E_HARNESS: {rel} (duplicate gate id `{gid}`)")
                else:
                    seen_ids.add(gid)
    return errors, warnings


# ----------------------------------------------------------------------------- Rule B4: Cross-Language Enum Consumers & Frontend Dispatch Gaps


_GENERIC_ENUM_STOPWORDS: frozenset[str] = frozenset({
    "INIT", "NONE", "NULL", "EMPTY", "DEFAULT", "OTHER", "UNKNOWN", "CUSTOM", "NORMAL", "GENERAL",
    "ALL", "ANY", "YES", "NO", "TRUE", "FALSE", "OK", "ON", "OFF", "OPEN", "CLOSE", "CLOSED",
    "NEW", "DRAFT", "PENDING", "WAIT", "WAITING", "RUNNING", "ACTIVE", "INACTIVE", "ENABLED", "DISABLED",
    "ENABLE", "DISABLE", "PASS", "PASSED", "FAIL", "FAILED", "ERROR", "SUCCESS", "DONE", "FINISHED",
    "COMPLETED", "COMPLETE", "APPROVED", "APPROVE", "REJECTED", "REJECT", "CANCELLED", "CANCELED", "CANCEL",
    "DELETED", "DELETE", "REMOVED", "CREATED", "UPDATED", "SUBMITTED", "SUBMIT", "RETURNED", "REVOKED",
    "IN_PROGRESS", "NOT_STARTED", "TO_DO", "TODO", "READ_ONLY", "READONLY", "NOT_FOUND", "FORBIDDEN",
    "GET", "POST", "PUT", "PATCH", "HEAD", "OPTIONS",
    "ASC", "DESC", "INFO", "WARN", "DEBUG", "TRACE", "FATAL",
    "ADMIN", "USER", "GUEST", "SYSTEM", "PUBLIC", "PRIVATE", "INTERNAL", "EXTERNAL",
    "START", "END", "BEGIN", "STOP", "PAUSE", "RESUME", "RETRY", "TIMEOUT",
    "FIRST", "LAST", "NEXT", "PREV", "LEFT", "RIGHT", "TOP", "BOTTOM",
    "PRIMARY", "SECONDARY", "WARNING", "DANGER", "LIGHT", "DARK",
})

_FE_ENUM_EXTS = (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue")


def _build_enum_const_df(nodes: dict[str, Any]) -> collections.Counter[str]:
    df: collections.Counter[str] = collections.Counter()
    for nid, meta in nodes.items():
        if nid.startswith("be:class:") and meta.get("enumConstants"):
            for c in set(meta["enumConstants"]):
                df[str(c)] += 1
    return df


def _is_distinctive_enum_const(
    const: str,
    enum_df: collections.Counter[str],
    *,
    current_consts: set[str] | frozenset[str] | None = None,
) -> bool:
    """True for repo-unique compound enum constants (e.g. `ARCHIVE_MANAGER`, `OFFICE_DIRECTOR`).

    When `current_consts` is provided (post-edit enum set), computes `other_df` excluding this enum so a constant
    deleted from EnumA while still owned by EnumB (`other_df >= 1`) is NOT falsely flagged as dead across EnumB.
    """
    if const in _GENERIC_ENUM_STOPWORDS or "_" not in const or len(const) < 8:
        return False
    if current_consts is not None:
        other_df = max(0, enum_df.get(const, 0) - (1 if const in current_consts else 0))
        return other_df == 0
    return enum_df.get(const, 0) <= 1


def _is_semi_distinctive_enum_const(const: str, enum_df: collections.Counter[str]) -> bool:
    return (
        const not in _GENERIC_ENUM_STOPWORDS
        and enum_df.get(const, 0) <= 2
        and len(const) >= 4
    )


def detect_cross_lang_enum_consumers(
    nodes: dict[str, Any],
    enum_nid: str,
    *,
    added_consts: set[str] | list[str] | tuple[str, ...] = (),
    removed_consts: set[str] | list[str] | tuple[str, ...] = (),
    changed_files: set[str] | None = None,
    in_scope_fn: Any = None,
    mode: str = "diff",
    limit: int = 8,
    enum_df: collections.Counter[str] | None = None,
) -> dict[str, Any]:
    """Rule B4: Detect TS/Vue hardcoded literal gates (`Set`/`Record`/`switch`/`array`) coupled to a backend Enum.

    Dual-track precision:
      - Track A (multi-constant gate): container matches >=2 prior constants (>=1 semi-distinctive).
      - Track B (single-element whitelist gate): `set`/`array`/`switch` matches >=1 repo-unique compound constant
        (df <= 1, contains `_`, len >= 8), catching `new Set(['ARCHIVE_MANAGER'])` when `OFFICE_DIRECTOR` is added.
      - Track C (dead deleted constant): any gate or file literal still referencing a deleted distinctive constant.
    """
    enum_meta = nodes.get(enum_nid) or {}
    enum_name = _short_name(enum_nid)
    enum_file = str(enum_meta.get("file") or "")
    current_consts = {str(c) for c in (enum_meta.get("enumConstants") or ()) if str(c)}
    added_set = {str(c) for c in added_consts if str(c)}
    removed_set = {str(c) for c in removed_consts if str(c)}
    if mode == "diff" and not added_set and not removed_set:
        return {"findings": [], "totalMatched": 0}
    prior_consts = (current_consts - added_set) | removed_set if mode == "diff" else current_consts
    if not prior_consts and not removed_set:
        return {"findings": [], "totalMatched": 0}
    df = enum_df if enum_df is not None else _build_enum_const_df(nodes)

    candidates: list[tuple[tuple[int, int, int, str, int], dict[str, Any]]] = []
    seen_gate: set[tuple[str, int, str]] = set()
    matched_files_with_gate: set[str] = set()

    for nid, meta in sorted(nodes.items()):
        if not nid.startswith(("fe:", "be:ts:")):
            continue
        ffile = str(meta.get("file") or "")
        if not ffile or not ffile.lower().endswith(_FE_ENUM_EXTS) or ffile.lower().endswith(".d.ts"):
            continue
        raw_sub = ffile.split(":", 1)[-1]
        if not is_production_source(raw_sub) or is_test_source(raw_sub):
            continue
        if in_scope_fn is not None and not in_scope_fn(ffile):
            continue
        if mode == "diff" and changed_files and ffile in changed_files:
            continue

        gates = meta.get("enumLiteralGates") or ()
        for g in gates:
            g_lits = {str(x) for x in (g.get("literals") or ()) if str(x)}
            if not g_lits:
                continue
            gkind = str(g.get("kind") or "gate")
            gname = str(g.get("name") or "")
            gline = int(g.get("line") or 0)
            matched_prior = sorted(g_lits & prior_consts)
            still_removed = sorted(g_lits & removed_set) if mode == "diff" else []
            missing_added = sorted(added_set - g_lits) if mode == "diff" else []
            if mode == "diff" and not still_removed and not missing_added:
                continue

            distinctive_hits = [
                c for c in matched_prior
                if _is_distinctive_enum_const(c, df, current_consts=current_consts)
            ]
            semi_hits = [c for c in matched_prior if _is_semi_distinctive_enum_const(c, df)]
            track_a = len(matched_prior) >= 2 and bool(semi_hits)
            track_b = gkind in ("set", "array", "switch") and len(matched_prior) >= 1 and bool(distinctive_hits)
            track_c = bool(still_removed) and any(
                _is_distinctive_enum_const(c, df, current_consts=current_consts) for c in still_removed
            )
            if not (track_a or track_b or track_c):
                continue

            gk = (ffile, gline, gkind)
            if gk in seen_gate:
                continue
            seen_gate.add(gk)
            matched_files_with_gate.add(ffile)
            track_tag = "removed_ref" if track_c else ("multi_const_gate" if track_a else "distinctive_whitelist_gate")
            gate_lbl = f"`{gname}` ({gkind})" if gname and gname != gkind else f"`{gkind}`"
            rec: dict[str, Any] = {
                "severity": "MEDIUM",
                "code": "ENUM_FRONTEND_GATE_UNTOUCHED",
                "enum": enum_name,
                "enumEntity": enum_nid,
                "enumFile": enum_file,
                "frontendEntity": nid,
                "frontendFile": ffile,
                "gateKind": gkind,
                "gateName": gname,
                "line": gline,
                "matchedConstants": matched_prior[:10],
                "track": track_tag,
            }
            if mode == "diff":
                rec["addedConstants"] = sorted(added_set)
                rec["removedConstants"] = sorted(removed_set)
                rec["missingAddedConstants"] = missing_added
                rec["stillReferencedRemoved"] = still_removed
                if still_removed:
                    rec["reason"] = (
                        f"Enum `{enum_name}` removed constant(s) {', '.join(f'`{c}`' for c in still_removed[:4])}, "
                        f"which are still hardcoded in frontend {gate_lbl} at `{ffile}:{gline}`."
                    )
                else:
                    rec["reason"] = (
                        f"Enum `{enum_name}` added constant(s) {', '.join(f'`{c}`' for c in missing_added[:4])}; "
                        f"frontend {gate_lbl} at `{ffile}:{gline}` hardcodes {', '.join(f'`{c}`' for c in matched_prior[:4])} "
                        f"and was not updated."
                    )
            else:
                rec["reason"] = (
                    f"Frontend {gate_lbl} at `{ffile}:{gline}` hardcodes `{enum_name}` constant(s) "
                    f"{', '.join(f'`{c}`' for c in matched_prior[:4])}."
                )
            sort_k = (
                0 if still_removed else 1,
                -len(distinctive_hits),
                -len(matched_prior),
                ffile,
                gline,
            )
            candidates.append((sort_k, rec))

        # Track C fallback: deleted distinctive constant referenced directly in TS/Vue outside structured containers
        if mode == "diff" and removed_set and ffile not in matched_files_with_gate:
            file_lits = {str(x) for x in (meta.get("enumStringLiterals") or ()) if str(x)}
            dead_lits = sorted(
                c for c in (file_lits & removed_set)
                if _is_distinctive_enum_const(c, df, current_consts=current_consts)
            )
            if dead_lits:
                rec_dead: dict[str, Any] = {
                    "severity": "MEDIUM",
                    "code": "ENUM_FRONTEND_GATE_UNTOUCHED",
                    "enum": enum_name,
                    "enumEntity": enum_nid,
                    "enumFile": enum_file,
                    "frontendEntity": nid,
                    "frontendFile": ffile,
                    "gateKind": "literal",
                    "gateName": "",
                    "line": 0,
                    "matchedConstants": dead_lits[:8],
                    "removedConstants": sorted(removed_set),
                    "stillReferencedRemoved": dead_lits[:8],
                    "track": "removed_ref",
                    "reason": (
                        f"Enum `{enum_name}` removed constant(s) {', '.join(f'`{c}`' for c in dead_lits[:4])}, "
                        f"which still appear as string literal(s) in `{ffile}`."
                    ),
                }
                candidates.append(((0, -len(dead_lits), -len(dead_lits), ffile, 0), rec_dead))

    candidates.sort(key=lambda pair: pair[0])
    total = len(candidates)
    top_findings = [r for _, r in candidates[: max(1, limit)]]
    return {"findings": top_findings, "totalMatched": total}


def detect_frontend_enum_dispatch_gaps(
    nodes: dict[str, Any],
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Rule B4-audit: Whole-repo frontend `Record`/`switch` dispatch maps covering >=65% of a backend Enum but missing 1-2 constants."""
    fq = (filter_query or "").strip().lower()
    df = _build_enum_const_df(nodes)
    enums: list[tuple[str, str, str, list[str]]] = []
    for nid, meta in sorted(nodes.items()):
        if nid.startswith("be:class:") and meta.get("enumConstants"):
            ec = [str(c) for c in meta["enumConstants"] if str(c)]
            if len(ec) >= 4:
                enums.append((nid, _short_name(nid), str(meta.get("file") or ""), ec))
    if not enums:
        return []

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for fe_nid, meta in sorted(nodes.items()):
        if not fe_nid.startswith(("fe:", "be:ts:")):
            continue
        ffile = str(meta.get("file") or "")
        if not ffile or not ffile.lower().endswith(_FE_ENUM_EXTS) or ffile.lower().endswith(".d.ts"):
            continue
        raw_fe_sub = ffile.split(":", 1)[-1]
        if not is_production_source(raw_fe_sub) or is_test_source(raw_fe_sub):
            continue
        if in_scope_fn is not None and not in_scope_fn(ffile):
            continue
        gates = meta.get("enumLiteralGates") or ()
        if not gates:
            continue
        for g in gates:
            # Never flag whitelist `set`/`array` in whole-repo audit — only exhaustive `record`/`switch` maps!
            gkind = str(g.get("kind") or "")
            if gkind not in ("record", "switch"):
                continue
            g_lits = {str(x) for x in (g.get("literals") or ()) if str(x)}
            if len(g_lits) < 3:
                continue
            gline = int(g.get("line") or 0)
            gname = str(g.get("name") or gkind)
            # Evaluate ALL enums (including 0-missing exact matches!) before checking missing/focus_files,
            # so a 100%-complete Record for BaseEnum never falsely matches a superset ExtEnum.
            best_match: tuple[tuple[float, int, int], tuple[str, str, str, list[str]], set[str], list[str]] | None = None
            for enid, ename, efile, all_c in enums:
                used = g_lits & set(all_c)
                if len(used) < 3:
                    continue
                if not any(_is_semi_distinctive_enum_const(c, df) for c in used):
                    continue
                ratio = len(used) / len(all_c)
                if ratio < 0.65:
                    continue
                missing = [c for c in all_c if c not in used]
                score_k = (ratio, len(used), 1 if not missing else 0)
                if best_match is None or score_k > best_match[0]:
                    best_match = (score_k, (enid, ename, efile, all_c), used, missing)
            if best_match is None:
                continue
            _, (enid, ename, efile, all_c), used, missing = best_match
            if not missing or len(missing) > 2:
                continue
            if focus_files is not None and ffile not in focus_files and (not efile or efile not in focus_files):
                continue
            if fq and fq not in f"{ffile} {ename} {gname}".lower():
                continue
            k = (ffile, gline, enid)
            if k in seen:
                continue
            seen.add(k)
            findings.append({
                "severity": "MEDIUM",
                "code": "ENUM_FRONTEND_DISPATCH_GAP",
                "frontendFile": ffile,
                "file": ffile,
                "line": gline,
                "gateKind": gkind,
                "gateName": gname,
                "enum": ename,
                "enumEntity": enid,
                "enumFile": efile,
                "coveredCount": len(used),
                "totalCount": len(all_c),
                "missingConstants": missing,
                "reason": (
                    f"`{ffile}:{gline}` (`{gname}` {gkind}) covers {len(used)}/{len(all_c)} constants of `{ename}`; "
                    f"verify missing constant(s): {', '.join(f'`{c}`' for c in missing)}."
                ),
            })
    findings.sort(key=lambda x: (x["frontendFile"], x["line"], x["enum"]))
    return findings


# ----------------------------------------------------------------------------- Rule G: Jackson @JsonFormat vs Non-Contextual Codec Conflict


_BUILTIN_CONTEXTUAL_JACKSON_CODECS: frozenset[str] = frozenset({
    "LocalDateTimeDeserializer", "LocalDateDeserializer", "LocalTimeDeserializer",
    "InstantDeserializer", "OffsetDateTimeDeserializer", "ZonedDateTimeDeserializer",
    "DateDeserializer", "TimestampDeserializer",
    "LocalDateTimeSerializer", "LocalDateSerializer", "LocalTimeSerializer",
    "InstantSerializer", "OffsetDateTimeSerializer", "ZonedDateTimeSerializer",
    "DateSerializer", "CalendarSerializer",
})

_JACKSON_CONTEXTUAL_ANCESTORS: frozenset[str] = frozenset({
    "ContextualDeserializer", "ContextualSerializer",
    "JSR310DateTimeDeserializerBase", "LocalDateTimeDeserializer", "LocalDateDeserializer",
    "LocalTimeDeserializer", "InstantDeserializer", "YearDeserializer", "YearMonthDeserializer",
    "DateDeserializers", "DateBasedDeserializer", "NumberDeserializers",
    "JSR310FormattedSerializerBase", "LocalDateTimeSerializer", "LocalDateSerializer",
    "LocalTimeSerializer", "DateTimeSerializerBase", "DateSerializer", "CalendarSerializer",
    "NumberSerializers",
})

_RESP_ONLY_DTO_SUFFIXES = ("RespVO", "ResponseVO", "RespDTO", "ResponseDTO", "Resp", "ResultVO")


def detect_jackson_format_conflicts(
    nodes: dict[str, Any],
    edges: list[dict[str, Any]],
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
    mode: str = "audit",
) -> list[dict[str, Any]]:
    """Rule G: Global Jackson `addDeserializer`/`addSerializer` without `Contextual*` silently overrides DTO `@JsonFormat`."""
    fq = (filter_query or "").strip().lower()
    by_simple: dict[str, list[str]] = collections.defaultdict(list)
    out_impls: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        if nid.startswith("be:class:"):
            by_simple[_short_name(nid)].append(nid)
    for e in edges:
        if e.get("relation") == "IMPLEMENTS":
            out_impls[str(e.get("source") or "")].append(str(e.get("target") or ""))

    def _is_codec_contextual(handler_nid: str) -> bool:
        seen_s = {handler_nid}
        q = [(handler_nid, 0)]
        while q:
            cur, d = q.pop(0)
            cmeta = nodes.get(cur) or {}
            cinfo = cmeta.get("jacksonCodecInfo") or {}
            if cinfo.get("isContextual"):
                return True
            if "createContextual" in set(cmeta.get("functions") or ()):
                return True
            sups = set(cmeta.get("implementsTypes") or ()) | set(cmeta.get("extendsTypes") or ())
            if sups & _JACKSON_CONTEXTUAL_ANCESTORS:
                return True
            if d >= 3:
                continue
            for nxt in out_impls.get(cur, ()):
                if nxt not in seen_s:
                    seen_s.add(nxt)
                    q.append((nxt, d + 1))
        return False

    # Step 1: Collect in-repo global/MVC non-contextual codec registrations
    # Key: (kind, targetType) -> list of registration descriptors
    bad_regs: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    seen_reg_k: set[tuple[str, str, str, str]] = set()
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:"):
            continue
        rlist = meta.get("jacksonRegistrations") or ()
        if not rlist:
            continue
        reg_file = str(meta.get("file") or "")
        for reg in rlist:
            if reg.get("scopeHint") == "scoped_non_mvc":
                continue
            rkind = str(reg.get("kind") or "")
            ttype = str(reg.get("targetType") or "")
            hcls = str(reg.get("handlerClass") or "")
            if not rkind or not ttype or not hcls or hcls in _BUILTIN_CONTEXTUAL_JACKSON_CODECS:
                continue
            cand_hnids = by_simple.get(hcls) or []
            if not cand_hnids:
                # Unknown external jar codec — never guess (0% false-positive invariant)
                continue
            # Require at least one resolved in-repo handler class that is confirmed non-contextual
            resolved_bad: list[tuple[str, dict[str, Any]]] = []
            for hnid in cand_hnids:
                hmeta = nodes.get(hnid) or {}
                hinfo = hmeta.get("jacksonCodecInfo")
                if not hinfo or hinfo.get("kind") != rkind:
                    continue
                if not _is_codec_contextual(hnid):
                    resolved_bad.append((hnid, hmeta))
            if not resolved_bad:
                continue
            hnid0, hmeta0 = resolved_bad[0]
            hinfo0 = hmeta0.get("jacksonCodecInfo") or {}
            rk = (rkind, ttype, hcls, reg_file)
            if rk in seen_reg_k:
                continue
            seen_reg_k.add(rk)
            bad_regs[(rkind, ttype)].append({
                "kind": rkind,
                "targetType": ttype,
                "handlerClass": hcls,
                "handlerEntity": hnid0,
                "handlerFile": str(hmeta0.get("file") or ""),
                "hasZeroFallbackRisk": bool(hinfo0.get("hasZeroFallbackRisk")),
                "registrationClass": _short_name(nid),
                "registrationFile": reg_file,
                "registrationLine": int(reg.get("line") or 0),
            })
    if not bad_regs:
        return []

    # Step 2: Classify DTO direction (ACCEPTS_DTO / RETURNS_DTO + 4-hop nested refTypes closure)
    accepts_dtos: set[str] = set()
    returns_dtos: set[str] = set()
    for e in edges:
        rel_e = e.get("relation")
        tgt = str(e.get("target") or "")
        if rel_e == "ACCEPTS_DTO":
            accepts_dtos.add(tgt)
        elif rel_e == "RETURNS_DTO":
            returns_dtos.add(tgt)

    def _expand_nested_dtos(seed_set: set[str]) -> set[str]:
        out = set(seed_set)
        frontier = list(seed_set)
        for _ in range(4):
            nxt_f: list[str] = []
            for dn in frontier:
                dmeta = nodes.get(dn) or {}
                for fobj in (dmeta.get("fields") or ()):
                    for rt in (fobj.get("refTypes") or ()):
                        for cnid in by_simple.get(str(rt), ()):
                            if cnid not in out:
                                out.add(cnid)
                                nxt_f.append(cnid)
            if not nxt_f:
                break
            frontier = nxt_f
        return out

    accepts_dtos = _expand_nested_dtos(accepts_dtos)
    returns_dtos = _expand_nested_dtos(returns_dtos)

    # Build lookup of confirmed in-repo non-contextual codec short names so explicit field-level
    # `@JsonDeserialize(using = NonContextualDeser.class)` + `@JsonFormat` is still flagged!
    non_contextual_codecs: set[str] = {
        reg["handlerClass"]
        for entries in bad_regs.values()
        for reg in entries
    }
    for cnid, cmeta in nodes.items():
        if cnid.startswith("be:class:") and cmeta.get("jacksonCodecInfo"):
            if not _is_codec_contextual(cnid):
                non_contextual_codecs.add(_short_name(cnid))

    # Step 3: Match DTO fields annotated with @JsonFormat against non-contextual global registrations
    grouped: dict[tuple[str, str, str, str], tuple[dict[str, Any], list[dict[str, Any]], list[str]]] = {}
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:") or not meta.get("fields"):
            continue
        dto_file = str(meta.get("file") or "")
        if not dto_file:
            continue
        if in_scope_fn is not None and not in_scope_fn(dto_file):
            continue
        cls_name = _short_name(nid)
        is_acc = nid in accepts_dtos
        is_ret = nid in returns_dtos
        is_resp_only_name = cls_name.endswith(_RESP_ONLY_DTO_SUFFIXES)

        for fobj in meta["fields"]:
            jfmt = fobj.get("jsonFormat")
            if not isinstance(jfmt, dict) or not jfmt:
                continue
            raw_ft = str(fobj.get("type") or "").strip()
            base_ft = raw_ft.split("<", 1)[0].split("[", 1)[0].rsplit(".", 1)[-1].strip()
            if not base_ft:
                continue
            for rkind in ("deserializer", "serializer"):
                reg_entries = bad_regs.get((rkind, base_ft))
                if not reg_entries:
                    continue
                if rkind == "deserializer":
                    if fobj.get("hasFieldDeserializer"):
                        f_dcls = str(fobj.get("fieldDeserializerClass") or "")
                        if not f_dcls or f_dcls not in non_contextual_codecs:
                            continue
                    if meta.get("role") == "entity" and not is_acc:
                        continue
                    if is_ret and not is_acc:
                        continue
                    if not is_acc and not is_ret and is_resp_only_name:
                        continue
                else:
                    if fobj.get("hasFieldSerializer"):
                        f_scls = str(fobj.get("fieldSerializerClass") or "")
                        if not f_scls or f_scls not in non_contextual_codecs:
                            continue
                    if not is_ret and not (not is_acc and is_resp_only_name):
                        continue
                for reg in reg_entries:
                    if focus_files is not None:
                        rel_fs = {dto_file, reg["registrationFile"], reg["handlerFile"]} - {""}
                        if not (rel_fs & focus_files):
                            continue
                    if fq and fq not in f"{dto_file} {cls_name} {fobj['name']} {reg['handlerClass']} {base_ft}".lower():
                        continue
                    # Consolidate duplicate registrations of the same handlerClass in whole-repo audit mode
                    reg_key = reg["registrationFile"] if (mode == "diff" and focus_files is not None) else ""
                    gk = (rkind, base_ft, reg["handlerClass"], reg_key)
                    loc_str = f"{reg['registrationFile']}:{reg['registrationLine']}"
                    if gk not in grouped:
                        grouped[gk] = (reg, [], [loc_str])
                    else:
                        if loc_str not in grouped[gk][2]:
                            grouped[gk][2].append(loc_str)
                    hit_item = {
                        "dtoClass": cls_name,
                        "dtoFile": dto_file,
                        "field": str(fobj["name"]),
                        "type": base_ft,
                        "jsonFormat": jfmt,
                    }
                    if hit_item not in grouped[gk][1]:
                        grouped[gk][1].append(hit_item)

    findings: list[dict[str, Any]] = []
    for (rkind, ttype, hcls, _reg_key), (reg, hits, all_locs) in sorted(grouped.items()):
        reg_file = reg["registrationFile"]
        code = (
            "JACKSON_FORMAT_DESERIALIZER_CONFLICT"
            if rkind == "deserializer"
            else "JACKSON_FORMAT_SERIALIZER_CONFLICT"
        )
        ctx_iface = "ContextualDeserializer" if rkind == "deserializer" else "ContextualSerializer"
        zero_sfx = (
            " (uses `getValueAsLong`/`getValueAsInt`, risking silent `0` / `1970-01-01` corruption on date strings)"
            if reg["hasZeroFallbackRisk"]
            else ""
        )
        if mode == "diff" and focus_files is not None:
            touched_dtos = [h for h in hits if h["dtoFile"] in focus_files]
            if touched_dtos:
                for h in touched_dtos[:6]:
                    fmt_s = h["jsonFormat"].get("pattern") or h["jsonFormat"].get("shape") or ""
                    findings.append({
                        "severity": "MEDIUM",
                        "code": code,
                        "dtoFile": h["dtoFile"],
                        "dtoClass": h["dtoClass"],
                        "field": h["field"],
                        "targetType": ttype,
                        "jsonFormat": h["jsonFormat"],
                        "handlerClass": hcls,
                        "handlerFile": reg["handlerFile"],
                        "registrationFile": reg_file,
                        "registrationLine": reg["registrationLine"],
                        "hasZeroFallbackRisk": reg["hasZeroFallbackRisk"],
                        "editedFile": h["dtoFile"],
                        "missingFile": reg["handlerFile"] or reg_file,
                        "reason": (
                            f"`{h['dtoClass']}.{h['field']}` (`{h['dtoFile']}`) declares `@JsonFormat({fmt_s})` on `{ttype}`, "
                            f"but global `{hcls}` (registered at `{reg_file}:{reg['registrationLine']}`) does not implement "
                            f"`{ctx_iface}` and ignores field-level `@JsonFormat`{zero_sfx}."
                        ),
                    })
                continue
        # Aggregated root-cause finding (audit mode, or diff touching config/codec directly)
        sample_chips = [
            f"`{h['dtoClass']}.{h['field']}` ({h['jsonFormat'].get('pattern') or h['jsonFormat'].get('shape') or ''})"
            for h in hits[:5]
        ]
        more_s = f" (+{len(hits) - 5} more)" if len(hits) > 5 else ""
        extra_locs = f" (also at {', '.join(all_locs[1:])})" if len(all_locs) > 1 else ""
        findings.append({
            "severity": "MEDIUM",
            "code": code,
            "targetType": ttype,
            "handlerClass": hcls,
            "handlerFile": reg["handlerFile"],
            "registrationFile": reg_file,
            "registrationLine": reg["registrationLine"],
            "allRegistrations": all_locs,
            "hasZeroFallbackRisk": reg["hasZeroFallbackRisk"],
            "affectedCount": len(hits),
            "affectedFields": hits[:12],
            "editedFile": reg["handlerFile"] if (focus_files and reg["handlerFile"] in focus_files) else reg_file,
            "missingFile": hits[0]["dtoFile"],
            "reason": (
                f"Global Jackson {rkind} `{hcls}` for `{ttype}` (registered at `{reg_file}:{reg['registrationLine']}`{extra_locs}) "
                f"does not implement `{ctx_iface}`{zero_sfx}, silently overriding `@JsonFormat` on {len(hits)} DTO field(s): "
                f"{', '.join(sample_chips)}{more_s}."
            ),
        })
    return findings


# ----------------------------------------------------------------------------- Sibling Watermark Lag Collector (Read-Only Safe)


def matches_monitored_prefixes(
    rel_path: str,
    src_base: str,
    prefixes: list[str] | tuple[str, ...],
) -> bool:
    """Boundary-safe prefix match shared by `audit.py` and `guards.py` across both raw and `srcBase`-stripped paths."""
    mp = [str(p).replace("\\", "/").strip("/") for p in (prefixes or ()) if str(p).strip("/")]
    if not mp:
        return True
    raw_n = rel_path.replace("\\", "/").lstrip("/")
    sb = str(src_base or "").replace("\\", "/").strip("/")
    cands = [raw_n]
    if sb:
        if raw_n.startswith(sb + "/"):
            cands.append(raw_n[len(sb) + 1 :])
        else:
            cands.append(f"{sb}/{raw_n}")
    return any(
        cand == p_clean or cand.startswith(p_clean + "/")
        for p_clean in mp
        for cand in cands
    )


def collect_sibling_lag_state(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path | None,
    sib: dict[str, dict[str, Any]],
    *,
    respect_monitored_prefixes: bool = True,
    only_read_only: bool = False,
    include_unset_blindspot: bool = False,
) -> dict[str, Any]:
    """Compute per-sibling `lastSyncedSha..HEAD` file lag strictly read-only without touching watermark fingerprints."""
    empty: dict[str, Any] = {
        "hasState": False,
        "siblings": {},
        "lagFiles": set(),
        "lagFilesByAlias": {},
        "blindSpots": [],
        "totalLagCommits": 0,
        "totalLagFiles": 0,
    }
    if not graph_dir:
        if include_unset_blindspot:
            empty["blindSpots"].append({
                "kind": "WATERMARK_STATE_MISSING",
                "hint": "No graphDir / graph-state.json configured; run full `cotouch shape-check` instead of `--since-watermark`.",
            })
        return empty
    state: dict[str, Any] | None = None
    state_fp = graph_dir / "_meta/graph-state.json"
    if state_fp.is_file():
        try:
            loaded = json.loads(state_fp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, json.JSONDecodeError):
            state = None
    if not isinstance(state, dict):
        if include_unset_blindspot:
            empty["blindSpots"].append({
                "kind": "WATERMARK_STATE_MISSING",
                "hint": f"No graph-state.json found under `{graph_dir.as_posix()}`; run full `cotouch shape-check` or initialize watermark first.",
            })
        return empty
    if not sib:
        if include_unset_blindspot:
            empty["blindSpots"].append({
                "kind": "NO_SIBLING_REPOS_CONFIGURED",
                "hint": "No sibling repos configured or selected in scope; run full `cotouch shape-check` or pass `--peer`.",
            })
        return empty
    repos_state = state.get("repos") or {}
    if not isinstance(repos_state, dict):
        return empty

    sib_out: dict[str, dict[str, Any]] = {}
    lag_files: set[str] = set()
    lag_by_alias: dict[str, list[str]] = {}
    blind_spots: list[dict[str, Any]] = []
    total_commits = 0
    total_files = 0

    for alias, s in sorted(sib.items()):
        if not s.get("available"):
            continue
        is_ro = bool(s.get("readOnly", False))
        if only_read_only and not is_ro:
            continue
        sib_abs = s.get("abs")
        if not sib_abs or not is_git_repo(Path(sib_abs)):
            continue
        sib_path = Path(sib_abs)
        saved = str((repos_state.get(alias) or {}).get("lastSyncedSha") or "").strip()
        s_head, _ = git_head(sib_path)
        if not s_head:
            continue
        if not saved:
            sib_out[alias] = {
                "readOnly": is_ro,
                "aligned": False,
                "savedSha": "",
                "headSha": s_head,
                "commitLag": 0,
                "changedFiles": [],
                "deletedFiles": [],
                "note": "watermark_unset",
            }
            if include_unset_blindspot:
                blind_spots.append({
                    "kind": "SIBLING_WATERMARK_UNSET",
                    "alias": alias,
                    "headSha": s_head,
                    "hint": f"Sibling `{alias}` has no `lastSyncedSha` in graph-state.json; run full `cotouch shape-check --only-repo {alias}` and advance watermark.",
                })
            continue
        if saved == s_head:
            sib_out[alias] = {
                "readOnly": is_ro,
                "aligned": True,
                "savedSha": saved,
                "headSha": s_head,
                "commitLag": 0,
                "changedFiles": [],
                "deletedFiles": [],
            }
            continue
        # Verify `saved` is a true ancestor of HEAD (catches branch switches, rollbacks & force-push/rebase divergence)
        is_anc = False
        try:
            anc_p = subprocess.run(
                ["git", "-C", str(sib_path), "merge-base", "--is-ancestor", saved, "HEAD"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            is_anc = anc_p.returncode == 0
        except (OSError, subprocess.SubprocessError):
            is_anc = False
        raw_diff = git_changed(sib_path, saved, "HEAD") if is_anc else None
        if raw_diff is None:
            sib_out[alias] = {
                "readOnly": is_ro,
                "aligned": False,
                "unreachable": True,
                "diverged": not is_anc,
                "savedSha": saved,
                "headSha": s_head,
                "commitLag": 0,
                "changedFiles": [],
                "deletedFiles": [],
            }
            blind_spots.append({
                "kind": "SIBLING_WATERMARK_UNREACHABLE",
                "alias": alias,
                "savedSha": saved,
                "headSha": s_head,
                "hint": f"Sibling `{alias}` saved watermark `{saved[:12]}` is unreachable or diverged from HEAD `{s_head[:12]}` (rebase/branch switch); run full `cotouch shape-check --only-repo {alias}` and refresh watermark.",
            })
            continue
        commit_lag = 0
        try:
            cnt_p = subprocess.run(
                ["git", "-C", str(sib_path), "rev-list", "--count", f"{saved}..HEAD"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if cnt_p.returncode == 0 and cnt_p.stdout.strip().isdigit():
                commit_lag = int(cnt_p.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            commit_lag = 0
        src_base = str(s.get("srcBase") or "").strip("/")
        prefixes = list(s.get("monitoredPrefixes") or ()) if respect_monitored_prefixes else []
        rel_diff = [d for d in raw_diff if matches_monitored_prefixes(d, src_base, prefixes)]
        pfx_strip = (src_base + "/") if src_base else ""
        existing_norm: list[str] = []
        deleted_norm: list[str] = []
        for raw_f in rel_diff:
            norm_sub = raw_f[len(pfx_strip):] if (pfx_strip and raw_f.startswith(pfx_strip)) else raw_f
            qual = f"{alias}:{norm_sub}"
            lag_files.add(qual)
            if raw_f != norm_sub:
                lag_files.add(f"{alias}:{raw_f}")
            if (sib_path / raw_f).is_file():
                existing_norm.append(qual)
            else:
                deleted_norm.append(qual)
        lag_by_alias[alias] = existing_norm + deleted_norm
        total_commits += commit_lag
        total_files += len(existing_norm) + len(deleted_norm)
        sib_out[alias] = {
            "readOnly": is_ro,
            "aligned": not rel_diff,
            "savedSha": saved,
            "headSha": s_head,
            "commitLag": commit_lag,
            "changedFiles": existing_norm,
            "deletedFiles": deleted_norm,
            "ignoredOutsideMonitoredPrefixes": len(raw_diff) - len(rel_diff),
        }

    return {
        "hasState": True,
        "siblings": sib_out,
        "lagFiles": lag_files,
        "lagFilesByAlias": lag_by_alias,
        "blindSpots": blind_spots,
        "totalLagCommits": total_commits,
        "totalLagFiles": total_files,
    }


# ----------------------------------------------------------------------------- P4: Cross-Stack Predicate Filter Mismatch (MEDIUM / HEURISTIC)


_PRED_PAGINATION_PARAMS: frozenset[str] = frozenset({
    "page", "pagenum", "pageno", "pagesize", "current", "size", "limit", "offset", "sort", "order",
})


def _norm_pred_field(name: str) -> str:
    return re.sub(r"_+", "", str(name or "").strip()).lower()


def _is_sentinel_neg_one(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and val == -1


def _pred_val_in(fe_val: Any, be_vals: list[Any]) -> bool:
    for bv in be_vals:
        if isinstance(fe_val, bool) or isinstance(bv, bool):
            if isinstance(fe_val, bool) and isinstance(bv, bool) and fe_val is bv:
                return True
            continue
        if isinstance(fe_val, (int, float)) and isinstance(bv, (int, float)):
            if float(fe_val) == float(bv):
                return True
            continue
        if isinstance(fe_val, (int, float)) and isinstance(bv, str):
            try:
                if float(fe_val) == float(bv.strip()):
                    return True
            except ValueError:
                pass
            continue
        if isinstance(fe_val, str) and isinstance(bv, (int, float)):
            try:
                if float(fe_val.strip()) == float(bv):
                    return True
            except ValueError:
                pass
            continue
        if str(fe_val) == str(bv):
            return True
    return False


def _pred_contradicts(fe_val: Any, op: str, be_vals: list[Any]) -> bool:
    if not be_vals:
        return False
    in_vals = _pred_val_in(fe_val, be_vals)
    if op in ("eq", "override_eq", "in", "guard_eq"):
        return not in_vals
    if op in ("ne", "guard_ne", "not_in"):
        return in_vals
    return False


def detect_predicate_filter_mismatches(
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
    prof: dict[str, Any] | None = None,
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """P4: Detect FE constant/literal argument bindings contradicting unconditional BE SQL/ORM/setter predicates.

    Strictly emits `severity="MEDIUM"` and `confidence="HEURISTIC"` (0.0% `--strict` false-block invariant).
    """
    fq = (filter_query or "").strip().lower()
    # Pre-index table -> entity stems for collision-safe setter alignment
    table_to_entity_stems: dict[str, set[str]] = collections.defaultdict(set)
    for nid, meta in nodes.items():
        if not isinstance(meta, dict):
            continue
        tbl = str(meta.get("table") or "").strip().lower()
        if tbl:
            table_to_entity_stems[tbl].add(_short_name(nid))
            for cls_n in (meta.get("classes") or ()):
                table_to_entity_stems[tbl].add(str(cls_n))

    def _collect_accepts_dto_fields_and_stems(api_nid: str) -> tuple[set[str], set[str]]:
        norm_fields: set[str] = set()
        dto_stems: set[str] = set()
        api_meta = nodes.get(api_nid) or {}
        for qp in (api_meta.get("queryParams") or ()):
            nf = _norm_pred_field(qp)
            if nf:
                norm_fields.add(nf)
        for rt in (api_meta.get("requestTypes") or ()):
            if rt:
                dto_stems.add(str(rt))
        visited_d: set[str] = set()
        queue_d: list[tuple[str, int]] = []
        for oe in out_by.get(api_nid, ()):
            if oe.get("relation") == "ACCEPTS_DTO":
                tgt = str(oe.get("target") or "")
                if tgt and tgt not in visited_d:
                    visited_d.add(tgt)
                    queue_d.append((tgt, 0))
                    dto_stems.add(_short_name(tgt))
        while queue_d:
            dnid, ddepth = queue_d.pop(0)
            dmeta = nodes.get(dnid) or {}
            for f in (dmeta.get("fields") or ()):
                if isinstance(f, dict):
                    for fk in ("name", "jsonName", "alias", "column"):
                        fv = str(f.get(fk) or "").strip()
                        if fv:
                            norm_fields.add(_norm_pred_field(fv))
                elif isinstance(f, str) and f.strip():
                    norm_fields.add(_norm_pred_field(f))
            if ddepth < 1:
                for oe in out_by.get(dnid, ()):
                    if oe.get("relation") in ("DEPENDS_ON", "EXTENDS", "IMPLEMENTS"):
                        ntgt = str(oe.get("target") or "")
                        t_role = str((nodes.get(ntgt) or {}).get("role") or "")
                        if ntgt and ntgt not in visited_d and t_role in ("vo", "dto", "entity", "model", "do", ""):
                            visited_d.add(ntgt)
                            queue_d.append((ntgt, ddepth + 1))
        return norm_fields, dto_stems

    def _trace_endpoint_predicates(api_nid: str) -> tuple[list[tuple[str, dict[str, Any]]], set[str], set[str]]:
        """Walk HANDLED_BY -> Controller -> Service -> Mapper/XML (1-4 hops) directly over out_by/in_by."""
        api_meta = nodes.get(api_nid) or {}
        handler_fn = str(api_meta.get("handler") or "")
        init_scope: frozenset[str] | None = frozenset({handler_fn}) if handler_fn else None
        q: collections.deque[tuple[str, int, frozenset[str] | None]] = collections.deque()
        seen_states: set[tuple[str, frozenset[str] | None]] = set()
        chain_files: set[str] = set()
        ep_file = str(api_meta.get("file") or "")
        if ep_file:
            chain_files.add(ep_file)
        for oe_d in out_by.get(api_nid, ()):
            if oe_d.get("relation") == "ACCEPTS_DTO":
                df = str((nodes.get(str(oe_d.get("target") or "")) or {}).get("file") or "")
                if df:
                    chain_files.add(df)
        for oe in out_by.get(api_nid, ()):
            if oe.get("relation") == "HANDLED_BY":
                tgt = str(oe.get("target") or "")
                if tgt and (tgt, init_scope) not in seen_states:
                    seen_states.add((tgt, init_scope))
                    q.append((tgt, 0, init_scope))

        collected: list[tuple[str, dict[str, Any]]] = []
        read_entity_stems: set[str] = set()

        while q:
            cur, depth, scoped_ms = q.popleft()
            cmeta = nodes.get(cur) or {}
            cfile = str(cmeta.get("file") or "")
            if cfile:
                chain_files.add(cfile)

            allowed_syms: set[str] = set()
            collab_methods: dict[str, set[str]] = collections.defaultdict(set)
            is_scoped = False
            is_xml_scoped = False
            is_mapper_scoped = False

            if cur.startswith("be:xml:"):
                xml_preds = cmeta.get("xmlPredicates") or {}
                if scoped_ms:
                    is_scoped = True
                    is_xml_scoped = True
                    for sid in sorted(scoped_ms):
                        for pr in (xml_preds.get(sid) or ()):
                            collected.append((cfile, pr))
                elif len(xml_preds) == 1:
                    sole_preds = next(iter(xml_preds.values()))
                    for pr in sole_preds:
                        collected.append((cfile, pr))
            elif cur.startswith("be:class:") and cmeta.get("role") == "mapper":
                if scoped_ms:
                    is_scoped = True
                    is_mapper_scoped = True
                mpreds = cmeta.get("methodPredicates") or {}
                if mpreds:
                    if scoped_ms:
                        for mn in sorted(scoped_ms):
                            for pr in (mpreds.get(mn) or ()):
                                collected.append((cfile, pr))
                    elif len(mpreds) <= 2:
                        for plist in mpreds.values():
                            for pr in plist:
                                collected.append((cfile, pr))
            else:
                # Controller, Service, or Python module
                mpreds = cmeta.get("methodPredicates") or {}
                fn_calls = cmeta.get("functionCalls") or {}
                m_collabs = cmeta.get("methodCollabCalls") or {}
                m_mappers = cmeta.get("methodMapperCalls") or {}
                if scoped_ms:
                    known_fns = (
                        set(cmeta.get("functions") or ())
                        | set(fn_calls.keys())
                        | set(m_collabs.keys())
                        | set(m_mappers.keys())
                        | set(mpreds.keys())
                    )
                    matched_ms = {m for m in scoped_ms if m in known_fns}
                    if matched_ms:
                        is_scoped = True
                        expanded_ms = set(matched_ms)
                        for _ in range(4):
                            added_any = False
                            for mn in list(expanded_ms):
                                for sym in (fn_calls.get(mn) or ()):
                                    if sym in known_fns and sym not in expanded_ms:
                                        expanded_ms.add(sym)
                                        added_any = True
                            if not added_any:
                                break
                        for mn in sorted(expanded_ms):
                            for pr in (mpreds.get(mn) or ()):
                                collected.append((cfile, pr))
                            allowed_syms.update(fn_calls.get(mn) or ())
                            for ct, cms in (m_collabs.get(mn) or {}).items():
                                allowed_syms.add(ct)
                                collab_methods[ct].update(cms)
                            for mt, mms in (m_mappers.get(mn) or {}).items():
                                allowed_syms.add(mt)
                                collab_methods[mt].update(mms)
                elif mpreds:
                    for plist in mpreds.values():
                        for pr in plist:
                            collected.append((cfile, pr))

            if cmeta.get("mpServiceTable"):
                mp_tbl = str(cmeta["mpServiceTable"]).lower()
                read_entity_stems.update(table_to_entity_stems.get(mp_tbl, ()))

            for oe in out_by.get(cur, ()):
                rel = oe.get("relation")
                tgt = str(oe.get("target") or "")
                if rel == "READS_TABLE" and tgt.startswith("db:table:"):
                    tbl = tgt[9:].lower()
                    if is_xml_scoped and scoped_ms:
                        e_sids = {str(s) for s in (oe.get("symbols") or ()) if s}
                        if e_sids and not (e_sids & scoped_ms):
                            continue
                    read_entity_stems.update(table_to_entity_stems.get(tbl, ()))
                elif rel == "MANAGES_ENTITY" and tgt:
                    read_entity_stems.add(_short_name(tgt))
                elif depth < 6 and rel in (
                    "DEPENDS_ON", "CALLS", "CALLS_WRITE_SERVICE", "CALLS_REPO", "CALLS_REPO_WRITE",
                    "CALLS_REPO_READ", "IMPLEMENTS", "IMPL_OF", "BINDS_XML",
                ):
                    if tgt.startswith(("db:table:", "api:", "state:")):
                        continue
                    if is_xml_scoped and rel == "DEPENDS_ON" and tgt.startswith("be:xml:"):
                        continue
                    if is_mapper_scoped and rel == "BINDS_XML":
                        b_syms = {str(s) for s in (oe.get("symbols") or ()) if s}
                        if b_syms and scoped_ms and not (b_syms & scoped_ms):
                            continue
                    tgt_short = _short_name(tgt)
                    tgt_tail = tgt_short.rsplit(".", 1)[-1]
                    if is_scoped and rel in (
                        "DEPENDS_ON", "CALLS", "CALLS_WRITE_SERVICE", "CALLS_REPO", "CALLS_REPO_WRITE", "CALLS_REPO_READ"
                    ):
                        if cur.startswith("be:py:"):
                            # Python DEPENDS_ON carries imported symbols; check if any imported symbol is called by scoped method
                            e_syms = {str(s) for s in (oe.get("symbols") or ()) if s}
                            if e_syms and allowed_syms and not (e_syms & allowed_syms) and "*" not in e_syms:
                                continue
                        elif tgt_short not in allowed_syms and tgt_tail not in allowed_syms:
                            continue

                    next_scope: frozenset[str] | None = None
                    if is_mapper_scoped and rel == "BINDS_XML":
                        next_scope = scoped_ms
                    elif is_scoped and rel in ("IMPLEMENTS", "IMPL_OF"):
                        next_scope = scoped_ms
                    elif is_scoped:
                        ncms = collab_methods.get(tgt_short) or collab_methods.get(tgt_tail)
                        if ncms:
                            next_scope = frozenset(ncms)
                        elif cur.startswith("be:py:"):
                            e_syms = {str(s) for s in (oe.get("symbols") or ()) if s}
                            called_in_tgt = e_syms & allowed_syms
                            if called_in_tgt:
                                next_scope = frozenset(called_in_tgt)

                    st_k = (tgt, next_scope)
                    if st_k not in seen_states:
                        seen_states.add(st_k)
                        q.append((tgt, depth + 1, next_scope))

                    if tgt.startswith("be:class:") and rel not in ("IMPLEMENTS", "IMPL_OF"):
                        for ie in in_by.get(tgt, ()):
                            if ie.get("relation") in ("IMPLEMENTS", "IMPL_OF") and ie.get("source") != cur:
                                impl_src = str(ie.get("source") or "")
                                if impl_src and (impl_src, next_scope) not in seen_states:
                                    seen_states.add((impl_src, next_scope))
                                    q.append((impl_src, depth + 1, next_scope))

        return collected, chain_files, read_entity_stems

    findings: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str, str, str, str]] = set()
    ep_cache: dict[str, tuple[set[str], set[str], list[tuple[str, dict[str, Any]]], set[str], set[str]]] = {}

    for src_nid, edge_list in sorted(out_by.items()):
        for e in edge_list:
            if e.get("relation") != "CALLS_HTTP":
                continue
            bps = e.get("boundParams") or ()
            if not bps:
                continue
            api_nid = str(e.get("target") or "")
            if not api_nid.startswith("api:"):
                continue
            api_meta = nodes.get(api_nid) or {}
            if api_meta.get("role") == "external_api":
                continue
            fe_file = str((nodes.get(src_nid) or {}).get("file") or "")
            if not fe_file:
                continue
            if api_nid not in ep_cache:
                acc_fields, dto_stems = _collect_accepts_dto_fields_and_stems(api_nid)
                be_preds, chain_files, read_ent_stems = _trace_endpoint_predicates(api_nid)
                ep_cache[api_nid] = (acc_fields, dto_stems, be_preds, chain_files, read_ent_stems)
            acc_fields, dto_stems, be_preds, chain_files, read_ent_stems = ep_cache[api_nid]
            if not be_preds:
                continue
            if focus_files is not None:
                if fe_file not in focus_files and not (chain_files & focus_files):
                    continue

            api_path = str(api_meta.get("path") or api_nid[4:].split(" ", 1)[-1])
            api_label = f"{api_meta.get('method', 'ANY')} {api_path}"

            for bp in bps:
                if not isinstance(bp, dict):
                    continue
                field = str(bp.get("field") or "").strip()
                if not field:
                    continue
                fe_norm = _norm_pred_field(field)
                if not fe_norm or fe_norm in _PRED_PAGINATION_PARAMS:
                    continue
                if "value" not in bp:
                    continue
                fe_val = bp["value"]
                if fe_val is None or _is_sentinel_neg_one(fe_val):
                    continue
                fn_name = str(bp.get("fnName") or "")
                line = int(bp.get("line") or 0)

                for be_file, pred in be_preds:
                    if pred.get("conditional", False) is not False:
                        continue
                    be_field = str(pred.get("field") or "").strip()
                    if not be_field or _norm_pred_field(be_field) != fe_norm:
                        continue
                    # Confirm field is accepted by endpoint (ACCEPTS_DTO / queryParams) OR referenced in downstream predicate
                    if acc_fields and fe_norm not in acc_fields and _norm_pred_field(be_field) != fe_norm:
                        continue
                    src_kind = str(pred.get("source") or "")
                    if src_kind == "java_setter":
                        ttype = str(pred.get("targetType") or "")
                        is_pvar = bool(pred.get("isParamVar"))
                        if not (ttype in dto_stems or is_pvar or (ttype and ttype in read_ent_stems)):
                            continue
                    elif src_kind in ("java_wrapper", "py_orm"):
                        dyn_norms = {_norm_pred_field(d) for d in (pred.get("dynamicBindings") or ())}
                        if fe_norm in dyn_norms:
                            continue

                    op = str(pred.get("op") or "")
                    be_vals = list(pred.get("values") or ())
                    if not _pred_contradicts(fe_val, op, be_vals):
                        continue

                    eff_be_file = be_file or str(api_meta.get("file") or "")
                    if in_scope_fn is not None and not (in_scope_fn(fe_file) or (eff_be_file and in_scope_fn(eff_be_file))):
                        continue
                    if fq and fq not in f"{api_label} {fe_file} {eff_be_file} {field} {fn_name}".lower():
                        continue

                    if focus_files is not None:
                        if fe_file in focus_files:
                            edited_f, missing_f = fe_file, (eff_be_file or fe_file)
                        elif eff_be_file and eff_be_file in focus_files:
                            edited_f, missing_f = eff_be_file, fe_file
                        else:
                            touched_chain = sorted(chain_files & focus_files)
                            edited_f = touched_chain[0] if touched_chain else (eff_be_file or fe_file)
                            missing_f = fe_file
                    else:
                        edited_f, missing_f = fe_file, (eff_be_file or fe_file)

                    dedup_k = (
                        fe_file,
                        eff_be_file,
                        api_label,
                        fe_norm,
                        fn_name,
                        op,
                        ",".join(str(x) for x in be_vals),
                    )
                    if dedup_k in seen_keys:
                        continue
                    seen_keys.add(dedup_k)

                    fn_sfx = f"#{fn_name}" if fn_name else ""
                    line_sfx = f":{line}" if line else ""
                    vals_disp = be_vals[0] if len(be_vals) == 1 else be_vals
                    findings.append({
                        "severity": "MEDIUM",
                        "confidence": "HEURISTIC",
                        "code": "IMPLICIT_PREDICATE_FILTER_MISMATCH",
                        "endpoint": api_label,
                        "frontendFile": fe_file,
                        "backendFile": eff_be_file,
                        "editedFile": edited_f,
                        "missingFile": missing_f,
                        "field": field,
                        "fnName": fn_name,
                        "line": line,
                        "frontendValue": fe_val,
                        "backendOp": op,
                        "backendValues": be_vals,
                        "backendSource": src_kind,
                        "reason": (
                            f"`{fe_file}{line_sfx}`{fn_sfx} passes constant `{field}={fe_val!r}` to `{api_label}`, "
                            f"which contradicts unconditional backend predicate `{be_field} {op} {vals_disp!r}` "
                            f"({src_kind}) in `{eff_be_file}`."
                        ),
                    })

    findings.sort(key=lambda x: (x["frontendFile"], x["line"], x["endpoint"], x["field"]))
    return findings


# ----------------------------------------------------------------------------- M6.3: Lombok Wire, JS Precision & Spring Self-Invocation Guards (MEDIUM / HEURISTIC)


_PRECISION_SENSITIVE_JAVA_TYPES: frozenset[str] = frozenset({"Long", "long", "BigInteger", "BigDecimal"})
_PRECISION_EXCLUDE_EXACT: frozenset[str] = frozenset({
    "total", "count", "size", "sort", "duration", "page", "pagenum", "pageno", "pagesize",
    "current", "limit", "offset", "version", "revision", "seq", "index", "rank", "level",
    "depth", "ordernum", "rownum", "sortorder", "width", "height", "length", "bytes",
    "timeout", "ttl", "expire", "expiresin", "retries", "retrycount", "age",
})
_PRECISION_EXCLUDE_TRAIL_TOKENS: frozenset[str] = frozenset({
    "total", "count", "size", "sort", "duration", "page", "limit", "offset",
    "version", "seq", "index", "num", "length", "width", "height", "timeout", "ttl",
})
_PRECISION_INCLUDE_TOKENS: frozenset[str] = frozenset({
    "amount", "price", "balance", "fee", "money", "cost", "discount", "tax",
    "salary", "wage", "income", "profit", "revenue", "principal", "interest",
    "budget", "freight", "commission", "deposit", "withdraw", "snowflake",
})
_PRECISION_NO_PREFIXES: frozenset[str] = frozenset({
    "order", "trade", "pay", "bill", "serial", "batch", "flow", "biz",
    "trace", "account", "voucher", "invoice", "receipt", "waybill", "tracking",
})
_TS_NUMBER_TYPE_RE = re.compile(r"\bnumber\b")
_TS_STRING_OR_BIGINT_RE = re.compile(r"\b(?:string|bigint)\b")
_TS_REQ_NAME_RE = re.compile(r"(?:Req|Param|Query|Request|Form|Input|Filter)$", re.I)


def _is_precision_sensitive_field_name(fname: str) -> bool:
    low = str(fname or "").strip().lower()
    if not low or low in _PRECISION_EXCLUDE_EXACT:
        return False
    toks = [t.lower() for seg in str(fname).split("_") for t in _CAMEL_SPLIT_RE.findall(seg) if t]
    if not toks:
        return False
    last_tok = toks[-1]
    if last_tok in _PRECISION_EXCLUDE_TRAIL_TOKENS:
        return False
    if low == "id" or last_tok == "id" or low.endswith("_id"):
        return True
    if any(t in _PRECISION_INCLUDE_TOKENS for t in toks):
        return True
    if last_tok == "no" and len(toks) >= 2 and toks[-2] in _PRECISION_NO_PREFIXES:
        return True
    return False


def _collect_ts_owners_for_client(
    client_nid: str,
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Collect local + imported TS interface/type field descriptors grouped by `owner`."""
    by_owner: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    client_meta = nodes.get(client_nid) or {}
    for fobj in (client_meta.get("fields") or ()):
        if isinstance(fobj, dict) and fobj.get("name"):
            own = str(fobj.get("owner") or "TsResponse")
            by_owner[own].append(fobj)
    frontier: list[tuple[str, int]] = [(client_nid, 0)]
    visited: set[str] = {client_nid}
    while frontier:
        cur, d = frontier.pop(0)
        if d >= 5:
            continue
        for oe in out_by.get(cur, ()):
            if oe.get("relation") not in ("FE_IMPORTS", "DEPENDS_ON"):
                continue
            tgt = str(oe.get("target") or "")
            if not tgt or tgt in visited:
                continue
            visited.add(tgt)
            frontier.append((tgt, d + 1))
            imp_syms = set(oe.get("symbols") or ())
            tmeta = nodes.get(tgt) or {}
            per_file: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
            for fobj in (tmeta.get("fields") or ()):
                if isinstance(fobj, dict) and fobj.get("name") and fobj.get("owner"):
                    per_file[str(fobj["owner"])].append(fobj)
            for own_i, objs_i in sorted(per_file.items(), key=lambda kv: (0 if kv[0] in imp_syms else 1, kv[0])):
                if own_i not in by_owner:
                    by_owner[own_i] = objs_i
    return dict(by_owner)


def _fallback_endpoint_consumers(
    api_nid: str,
    nodes: dict[str, Any],
    in_by: dict[str, list[dict[str, Any]]],
    out_by: dict[str, list[dict[str, Any]]],
) -> list[tuple[str, list[str], dict[str, Any]]]:
    """L5-safe consumer collector when `api_to_consumers` is not pre-supplied by `audit.py`."""
    cons_list: list[tuple[str, list[str], dict[str, Any]]] = []
    for e in in_by.get(api_nid, ()):
        if e.get("relation") != "CALLS_HTTP":
            continue
        src = str(e.get("source") or "")
        if not src:
            continue
        fns = list(e.get("symbols") or ())
        ui_nodes: set[str] = set()
        hook_nodes: set[str] = set()
        s_file = str((nodes.get(src) or {}).get("file") or "")
        if s_file.endswith((".vue", ".tsx", ".jsx")):
            ui_nodes.add(src)
        frontier: list[tuple[str, int]] = [(src, 0)]
        vis: set[str] = {src}
        while frontier:
            cur, d = frontier.pop(0)
            if d >= 2:
                continue
            for ie in in_by.get(cur, ()):
                if ie.get("relation") not in ("FE_IMPORTS", "DEPENDS_ON"):
                    continue
                if d == 0 and fns and ie.get("symbols") and not (set(fns) & set(ie["symbols"])):
                    continue
                usrc = str(ie.get("source") or "")
                if not usrc or usrc in vis:
                    continue
                vis.add(usrc)
                umeta = nodes.get(usrc) or {}
                ufile = str(umeta.get("file") or "")
                urole = str(umeta.get("role") or "")
                if ufile.endswith((".vue", ".tsx", ".jsx")) or urole in ("fe_view", "fe_component", "page"):
                    ui_nodes.add(usrc)
                elif "hook" in ufile.lower() or "composable" in ufile.lower() or urole in ("fe_store", "store"):
                    hook_nodes.add(usrc)
                    frontier.append((usrc, d + 1))
                else:
                    frontier.append((usrc, d + 1))
        cons_list.append((src, fns, {
            "uiNodes": sorted(ui_nodes),
            "hookNodes": sorted(hook_nodes),
            "edgeDtoTypes": list(e.get("dtoTypes") or ()),
            "edgeResponseDtoTypes": list(e.get("responseDtoTypes") or ()),
            "boundParams": list(e.get("boundParams") or ()),
        }))
    return cons_list


def _collect_endpoint_dto_nodes(
    api_nid: str,
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    by_simple: dict[str, list[str]],
    relations: tuple[str, ...] = ("RETURNS_DTO", "ACCEPTS_DTO"),
) -> list[tuple[str, str]]:
    """Collect `(dto_nid, relation)` for an endpoint plus 2-hop nested `refTypes` DTOs."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    q: collections.deque[tuple[str, str, int]] = collections.deque()
    for oe in out_by.get(api_nid, ()):
        rel = str(oe.get("relation") or "")
        tgt = str(oe.get("target") or "")
        if rel in relations and tgt and tgt not in seen:
            seen.add(tgt)
            found.append((tgt, rel))
            q.append((tgt, rel, 0))
    while q:
        cur, rel, d = q.popleft()
        if d >= 2:
            continue
        cmeta = nodes.get(cur) or {}
        for fobj in (cmeta.get("fields") or ()):
            if not isinstance(fobj, dict):
                continue
            for rt in (fobj.get("refTypes") or ()):
                for cnid in by_simple.get(str(rt), ()):
                    if cnid not in seen:
                        seen.add(cnid)
                        found.append((cnid, rel))
                        q.append((cnid, rel, d + 1))
    return found


def detect_lombok_wire_risks(
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
    prof: dict[str, Any] | None = None,
    api_to_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] | None = None,
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """M6.3: Detect Lombok `boolean isXxx` wire-name drift vs TS/Vue consumers & `@Accessors(chain|fluent)` Jackson risks.

    Strictly emits `severity="MEDIUM"` and `confidence="HEURISTIC"` (`0.0%` `--strict` false-block invariant).
    """
    fq = (filter_query or "").strip().lower()
    by_simple: dict[str, list[str]] = collections.defaultdict(list)
    dto_linked_apis: dict[str, set[str]] = collections.defaultdict(set)
    for nid, meta in nodes.items():
        if nid.startswith("be:class:"):
            by_simple[_short_name(nid)].append(nid)
    for src_nid, edge_list in out_by.items():
        if not src_nid.startswith("api:"):
            continue
        for oe in edge_list:
            if oe.get("relation") in ("RETURNS_DTO", "ACCEPTS_DTO"):
                dto_linked_apis[str(oe.get("target") or "")].add(src_nid)

    findings: list[dict[str, Any]] = []
    seen_is: set[tuple[str, str, str, str]] = set()
    seen_acc: set[str] = set()

    # Part 1: Lombok `boolean isXxx` (Jackson strips `is` -> `xxx`) vs FE consumer referencing `isXxx`
    for api_nid, api_meta in sorted(nodes.items()):
        if not api_nid.startswith("api:") or not isinstance(api_meta, dict) or api_meta.get("role") == "external_api":
            continue
        ep_file = str(api_meta.get("file") or "")
        if ep_file and in_scope_fn is not None and not in_scope_fn(ep_file):
            continue
        dto_pairs = _collect_endpoint_dto_nodes(api_nid, nodes, out_by, by_simple)
        if not dto_pairs:
            continue
        is_fields: list[tuple[str, str, str, dict[str, Any]]] = []
        for dnid, _rel in dto_pairs:
            dmeta = nodes.get(dnid) or {}
            dfile = str(dmeta.get("file") or "")
            for fobj in (dmeta.get("fields") or ()):
                if isinstance(fobj, dict) and fobj.get("lombokJsonStripped") and fobj.get("jsonName"):
                    is_fields.append((dnid, dfile, _short_name(dnid), fobj))
        if not is_fields:
            continue

        cons_list = (
            api_to_consumers.get(api_nid, ())
            if api_to_consumers is not None
            else _fallback_endpoint_consumers(api_nid, nodes, in_by, out_by)
        )
        if not cons_list:
            continue
        api_label = f"{api_meta.get('method', 'ANY')} {api_meta.get('path', api_nid[4:].split(' ', 1)[-1])}"
        bound_params_by_src: dict[str, set[str]] = collections.defaultdict(set)
        for ce in in_by.get(api_nid, ()):
            if ce.get("relation") == "CALLS_HTTP":
                for bp in (ce.get("boundParams") or ()):
                    if isinstance(bp, dict) and bp.get("field"):
                        bound_params_by_src[str(ce.get("source") or "")].add(str(bp["field"]))

        for client_nid, _fns, cons in cons_list:
            client_file = str((nodes.get(client_nid) or {}).get("file") or "")
            if client_file and in_scope_fn is not None and not in_scope_fn(client_file):
                continue
            ts_owners = _collect_ts_owners_for_client(client_nid, nodes, out_by)
            # Collect FE field refs per file (TS interfaces + UI templates/destructured + boundParams)
            fe_refs_by_file: dict[str, set[str]] = collections.defaultdict(set)
            if client_file:
                fe_refs_by_file[client_file].update(bound_params_by_src.get(client_nid, ()))
                for fobj_t in ((nodes.get(client_nid) or {}).get("fields") or ()):
                    if isinstance(fobj_t, dict) and fobj_t.get("name"):
                        fe_refs_by_file[client_file].add(str(fobj_t["name"]))
                for own_nm, fobjs_o in ts_owners.items():
                    for fobj_t in fobjs_o:
                        if fobj_t.get("name"):
                            fe_refs_by_file[client_file].add(str(fobj_t["name"]))
            for node_k in ("uiNodes", "hookNodes"):
                for unid in (cons.get(node_k) or ()):
                    umeta = nodes.get(unid) or {}
                    ufile = str(umeta.get("file") or "")
                    if not ufile or (in_scope_fn is not None and not in_scope_fn(ufile)):
                        continue
                    fe_refs_by_file[ufile].update(str(x) for x in (umeta.get("uiFields") or ()) if x)
                    for gflds in (umeta.get("uiFieldGroups") or {}).values():
                        fe_refs_by_file[ufile].update(str(x) for x in (gflds or ()) if x)

            for dnid, dfile, dcls, fobj in is_fields:
                java_nm = str(fobj["name"])
                wire_nm = str(fobj["jsonName"])
                for fe_f, ref_names in sorted(fe_refs_by_file.items()):
                    if java_nm not in ref_names or wire_nm in ref_names:
                        continue
                    if focus_files is not None and not ({fe_f, dfile, ep_file} & focus_files):
                        continue
                    if fq and fq not in f"{api_label} {dcls} {java_nm} {wire_nm} {fe_f} {dfile}".lower():
                        continue
                    dk = (api_nid, dnid, fe_f, java_nm)
                    if dk in seen_is:
                        continue
                    seen_is.add(dk)
                    findings.append({
                        "severity": "MEDIUM",
                        "confidence": "HEURISTIC",
                        "code": "LOMBOK_BOOLEAN_IS_WIRE_DRIFT",
                        "endpoint": api_label,
                        "dtoClass": dcls,
                        "backendFile": dfile,
                        "frontendFile": fe_f,
                        "editedFile": fe_f if (focus_files and fe_f in focus_files) else dfile,
                        "missingFile": dfile if (focus_files and fe_f in focus_files) else fe_f,
                        "javaField": java_nm,
                        "wireField": wire_nm,
                        "reason": (
                            f"Lombok `@Data`/`@Getter` on primitive `boolean {java_nm}` in `{dcls}` (`{dfile}`) "
                            f"generates `{java_nm}()`, which Jackson serializes as `{wire_nm}` (stripping `is`), "
                            f"but `{fe_f}` references `{java_nm}` on `{api_label}` (add `@JsonProperty(\"{java_nm}\")` or align frontend to `{wire_nm}`)."
                        ),
                    })

    # Part 2: `@Accessors(chain=true|fluent=true)` altering Jackson bean conventions
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:") or not isinstance(meta, dict):
            continue
        acc = meta.get("lombokAccessors")
        field_acc_names: list[str] = []
        for fobj in (meta.get("fields") or ()):
            if isinstance(fobj, dict) and isinstance(fobj.get("accessors"), dict):
                if fobj["accessors"].get("chain") or fobj["accessors"].get("fluent"):
                    field_acc_names.append(str(fobj.get("name") or ""))
        has_chain = bool((acc or {}).get("chain")) or any(
            bool((f.get("accessors") or {}).get("chain")) for f in (meta.get("fields") or ()) if isinstance(f, dict)
        )
        has_fluent = bool((acc or {}).get("fluent")) or any(
            bool((f.get("accessors") or {}).get("fluent")) for f in (meta.get("fields") or ()) if isinstance(f, dict)
        )
        if not (has_chain or has_fluent):
            continue
        is_contract_dto = meta.get("role") in ("vo", "entity") or nid in dto_linked_apis
        if not is_contract_dto:
            continue
        dfile = str(meta.get("file") or "")
        if not dfile or (in_scope_fn is not None and not in_scope_fn(dfile)):
            continue
        if focus_files is not None:
            rel_fs = {dfile}
            for a_nid in dto_linked_apis.get(nid, ()):
                af = str((nodes.get(a_nid) or {}).get("file") or "")
                if af:
                    rel_fs.add(af)
            if not (rel_fs & focus_files):
                continue
        cls_nm = _short_name(nid)
        if fq and fq not in f"{cls_nm} {dfile} accessors chain fluent".lower():
            continue
        if nid in seen_acc:
            continue
        seen_acc.add(nid)
        flags_lbl = ", ".join(x for x in ("fluent=true" if has_fluent else "", "chain=true" if has_chain else "") if x)
        fld_sfx = f" (on fields: {', '.join(f'`{x}`' for x in field_acc_names[:4])})" if field_acc_names and not (acc or {}).get("classLevel") else ""
        findings.append({
            "severity": "MEDIUM",
            "confidence": "HEURISTIC",
            "code": "LOMBOK_ACCESSORS_JACKSON_RISK",
            "dtoClass": cls_nm,
            "backendFile": dfile,
            "editedFile": dfile,
            "missingFile": dfile,
            "chain": has_chain,
            "fluent": has_fluent,
            "reason": (
                f"`{cls_nm}` (`{dfile}`) uses Lombok `@Accessors({flags_lbl})`{fld_sfx}, "
                f"which breaks standard JavaBean `get`/`set`/`void` conventions expected by Jackson/BeanUtils/MapStruct unless explicitly configured."
            ),
        })

    findings.sort(key=lambda x: (x["code"], x.get("backendFile", ""), x.get("frontendFile", ""), x.get("javaField", "")))
    return findings


def detect_js_precision_loss_risks(
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
    inv: dict[str, Any] | None = None,
    prof: dict[str, Any] | None = None,
    api_to_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] | None = None,
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """M6.3: Detect precision-sensitive Java `Long`/`BigInteger`/`BigDecimal` fields mapped to TS `number` without string serialization.

    Strictly emits `severity="MEDIUM"` and `confidence="HEURISTIC"` (`0.0%` `--strict` false-block invariant).
    """
    fq = (filter_query or "").strip().lower()
    by_simple: dict[str, list[str]] = collections.defaultdict(list)
    for nid in nodes:
        if nid.startswith("be:class:"):
            by_simple[_short_name(nid)].append(nid)

    # Global Jackson ToStringSerializer / WRITE_NUMBERS_AS_STRINGS registrations (global/MVC only)
    global_string_types: set[str] = set()
    for nid, meta in nodes.items():
        if not nid.startswith("be:class:") or not isinstance(meta, dict):
            continue
        for reg in (meta.get("jacksonRegistrations") or ()):
            if reg.get("scopeHint") == "scoped_non_mvc":
                continue
            hcls = str(reg.get("handlerClass") or "")
            if hcls == "WRITE_NUMBERS_AS_STRINGS" or "ToString" in hcls or "StringSerializer" in hcls:
                tt = str(reg.get("targetType") or "")
                if tt in ("*", "Number"):
                    global_string_types.update(_PRECISION_SENSITIVE_JAVA_TYPES)
                elif tt:
                    global_string_types.add(tt)

    wns_scopes = (inv or {}).get("springJacksonWriteNumbersAsStrings") or {}

    def _has_global_wns_for_file(fpath: str) -> bool:
        if not wns_scopes:
            return False
        best_k = None
        best_v = False
        is_sib = ":" in fpath and not Path(fpath).drive
        sib_pfx = fpath.split(":", 1)[0] + ":" if is_sib else ""
        for sk, sv in wns_scopes.items():
            if is_sib:
                if sk.startswith(sib_pfx) and fpath.startswith(sk) and (best_k is None or len(sk) >= len(best_k)):
                    best_k, best_v = sk, bool(sv)
            else:
                if ":" not in sk and (sk == "" or fpath.startswith(sk)) and (best_k is None or len(sk) >= len(best_k)):
                    best_k, best_v = sk, bool(sv)
        return best_v

    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()

    for api_nid, api_meta in sorted(nodes.items()):
        if not api_nid.startswith("api:") or not isinstance(api_meta, dict) or api_meta.get("role") == "external_api":
            continue
        ep_file = str(api_meta.get("file") or "")
        if ep_file and in_scope_fn is not None and not in_scope_fn(ep_file):
            continue
        dto_pairs = _collect_endpoint_dto_nodes(api_nid, nodes, out_by, by_simple)
        if not dto_pairs:
            continue

        # Index precision-sensitive, unserialized numeric BE fields per direction
        be_candidates_by_dir: dict[str, list[tuple[str, str, str, dict[str, Any], str]]] = {
            "RETURNS_DTO": [],
            "ACCEPTS_DTO": [],
        }
        be_all_field_names_by_dir: dict[str, set[str]] = {
            "RETURNS_DTO": set(),
            "ACCEPTS_DTO": set(),
        }
        for dnid, drel in dto_pairs:
            dmeta = nodes.get(dnid) or {}
            dfile = str(dmeta.get("file") or "")
            dcls = _short_name(dnid)
            file_wns = _has_global_wns_for_file(dfile)
            for fobj in (dmeta.get("fields") or ()):
                if not isinstance(fobj, dict) or not fobj.get("name"):
                    continue
                fname = str(fobj["name"])
                wname = str(fobj.get("jsonName") or fname)
                be_all_field_names_by_dir[drel].add(wname.lower())
                be_all_field_names_by_dir[drel].add(fname.lower())
                raw_ft = str(fobj.get("type") or "").strip()
                base_ft = raw_ft.split("<", 1)[0].split("[", 1)[0].rsplit(".", 1)[-1].strip()
                if base_ft not in _PRECISION_SENSITIVE_JAVA_TYPES:
                    continue
                if not _is_precision_sensitive_field_name(fname):
                    continue
                jfmt = fobj.get("jsonFormat") or {}
                if str(jfmt.get("shape") or "").upper() == "STRING":
                    continue
                fser_cls = str(fobj.get("fieldSerializerClass") or "")
                if fobj.get("hasFieldSerializer") and ("ToString" in fser_cls or "StringSerializer" in fser_cls):
                    continue
                if base_ft in global_string_types or file_wns:
                    continue
                be_candidates_by_dir[drel].append((dnid, dfile, dcls, fobj, base_ft))

        if not be_candidates_by_dir["RETURNS_DTO"] and not be_candidates_by_dir["ACCEPTS_DTO"]:
            continue

        cons_list = (
            api_to_consumers.get(api_nid, ())
            if api_to_consumers is not None
            else _fallback_endpoint_consumers(api_nid, nodes, in_by, out_by)
        )
        if not cons_list:
            continue
        api_label = f"{api_meta.get('method', 'ANY')} {api_meta.get('path', api_nid[4:].split(' ', 1)[-1])}"

        for client_nid, _fns, cons in cons_list:
            client_file = str((nodes.get(client_nid) or {}).get("file") or "")
            if not client_file or (in_scope_fn is not None and not in_scope_fn(client_file)):
                continue
            ts_owners = _collect_ts_owners_for_client(client_nid, nodes, out_by)
            if not ts_owners:
                continue
            edge_resp_dtos = set(cons.get("edgeResponseDtoTypes") or ())
            edge_req_dtos = set(cons.get("edgeDtoTypes") or ()) - edge_resp_dtos

            for drel, cands in be_candidates_by_dir.items():
                if not cands:
                    continue
                be_lower_set = be_all_field_names_by_dir[drel]
                dto_stems = {re.sub(r"(?:resp|req|dto|vo|bo|entity|model)$", "", dcls.lower()) for _, _, dcls, _, _ in cands}
                # Select TS owners aligned with this endpoint direction
                matched_owners: list[str] = []
                explicit_set = edge_resp_dtos if drel == "RETURNS_DTO" else edge_req_dtos
                for own_nm in explicit_set:
                    if own_nm in ts_owners:
                        matched_owners.append(own_nm)
                if not matched_owners:
                    for own_nm, fobjs_o in ts_owners.items():
                        if drel == "RETURNS_DTO" and _TS_REQ_NAME_RE.search(own_nm) and own_nm not in edge_resp_dtos:
                            continue
                        ostem = re.sub(r"(?:resp|req|dto|vo|bo|entity|model)$", "", own_nm.lower())
                        f_lowers = {str(x.get("name") or "").lower() for x in fobjs_o if isinstance(x, dict)}
                        if (ostem and ostem in dto_stems and (f_lowers & be_lower_set)) or len(f_lowers & be_lower_set) >= 2:
                            matched_owners.append(own_nm)
                if not matched_owners:
                    continue

                for own_nm in matched_owners:
                    ts_by_name = {
                        str(tf["name"]).lower(): tf
                        for tf in ts_owners.get(own_nm, ())
                        if isinstance(tf, dict) and tf.get("name")
                    }
                    for dnid, dfile, dcls, be_fobj, base_ft in cands:
                        wname = str(be_fobj.get("jsonName") or be_fobj["name"])
                        tf = ts_by_name.get(wname.lower()) or ts_by_name.get(str(be_fobj["name"]).lower())
                        if not tf:
                            continue
                        ts_type = str(tf.get("type") or "").strip()
                        if not ts_type or not _TS_NUMBER_TYPE_RE.search(ts_type) or _TS_STRING_OR_BIGINT_RE.search(ts_type):
                            continue
                        if focus_files is not None and not ({client_file, dfile, ep_file} & focus_files):
                            continue
                        if fq and fq not in f"{api_label} {dcls} {wname} {client_file} {dfile}".lower():
                            continue
                        dk = (api_nid, client_file, dcls, wname)
                        if dk in seen:
                            continue
                        seen.add(dk)
                        findings.append({
                            "severity": "MEDIUM",
                            "confidence": "HEURISTIC",
                            "code": "JS_PRECISION_LOSS_RISK",
                            "endpoint": api_label,
                            "dtoClass": dcls,
                            "backendFile": dfile,
                            "frontendFile": client_file,
                            "editedFile": client_file if (focus_files and client_file in focus_files) else dfile,
                            "missingFile": dfile if (focus_files and client_file in focus_files) else client_file,
                            "consumerSymbol": own_nm,
                            "field": wname,
                            "backendType": base_ft,
                            "frontendType": ts_type,
                            "reason": (
                                f"`{dcls}.{be_fobj['name']}` (`{base_ft}` in `{dfile}`) maps to TS `{own_nm}.{tf['name']}: {ts_type}` "
                                f"in `{client_file}` on `{api_label}` without `@JsonFormat(shape = JsonFormat.Shape.STRING)` / "
                                f"`ToStringSerializer` / `write-numbers-as-strings`, risking IEEE-754 precision loss (>2^53-1 or decimals)."
                            ),
                        })

    findings.sort(key=lambda x: (x["frontendFile"], x["endpoint"], x["field"]))
    return findings


def detect_spring_self_invocation_bypasses(
    nodes: dict[str, Any],
    in_scope_fn: Any = None,
    filter_query: str = "",
    focus_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """M6.3: Detect Spring bean same-class `this.m(...)`/bare `m(...)` calls bypassing AOP proxy advice.

    Strictly emits `severity="MEDIUM"` and `confidence="HEURISTIC"` (`0.0%` `--strict` false-block invariant).
    """
    fq = (filter_query or "").strip().lower()
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, int]] = set()
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:") or not isinstance(meta, dict):
            continue
        sinvs = meta.get("springSelfInvocations") or ()
        if not sinvs:
            continue
        cfile = str(meta.get("file") or "")
        if cfile and in_scope_fn is not None and not in_scope_fn(cfile):
            continue
        if focus_files is not None and cfile not in focus_files:
            continue
        cls_nm = _short_name(nid)
        for inv_item in sinvs:
            caller_m = str(inv_item.get("callerMethod") or "")
            target_m = str(inv_item.get("targetMethod") or "")
            annots = list(inv_item.get("targetAnnotations") or ())
            line = int(inv_item.get("line") or 0)
            if not caller_m or not target_m or not annots:
                continue
            if fq and fq not in f"{cls_nm} {cfile} {caller_m} {target_m} {' '.join(annots)}".lower():
                continue
            dk = (cfile, caller_m, target_m, line)
            if dk in seen:
                continue
            seen.add(dk)
            ann_str = "/".join(f"@{a}" for a in annots)
            call_disp = f"this.{target_m}(...)" if inv_item.get("viaThis") else f"{target_m}(...)"
            findings.append({
                "severity": "MEDIUM",
                "confidence": "HEURISTIC",
                "code": "SPRING_PROXY_SELF_INVOCATION",
                "className": cls_nm,
                "entity": nid,
                "file": cfile,
                "editedFile": cfile,
                "missingFile": cfile,
                "callerMethod": caller_m,
                "targetMethod": target_m,
                "targetAnnotations": annots,
                "line": line,
                "reason": (
                    f"`{cfile}:{line}` in `{cls_nm}#{caller_m}` invokes same-class `{call_disp}` directly, "
                    f"bypassing Spring AOP proxy for {ann_str} on `{target_m}` (extract to another bean or invoke via injected self-proxy)."
                ),
            })
    findings.sort(key=lambda x: (x["file"], x["line"], x["callerMethod"], x["targetMethod"]))
    return findings
