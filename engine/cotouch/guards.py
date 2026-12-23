"""Generic zero-LLM static contract & symmetry guards (Rules A-F + optional e2e_harness validation).

All heuristics are strictly MEDIUM (0.0% `--strict` false-block redline). Only explicitly declared
`coupledTriplets` with `strict: true` targeting writable peers may emit HIGH in `check-diff`.
"""
from __future__ import annotations

import collections
import fnmatch
import re
from pathlib import Path
from typing import Any

from .common import glob_match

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
    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("be:class:") or not meta.get("enumDispatches"):
            continue
        cfile = str(meta.get("file") or "")
        for disp in meta["enumDispatches"]:
            enm = str(disp.get("enum") or "")
            resolved_e = _resolve_enum_entry(nid, cfile, enm)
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
