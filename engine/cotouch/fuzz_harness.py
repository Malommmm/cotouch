"""Adversarial grammar mutator, synthetic ground-truth AST oracle & Zeller ddmin shrinker."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
from pathlib import Path
from typing import Any, Callable

from .contracts import (
    _extract_balanced_call_body,
    _extract_jvm_enum_constants,
    _extract_jvm_enum_dispatches,
    _extract_jvm_fields,
    _extract_jvm_jackson_info,
    _extract_ts_obj_prop_expr,
    analyze_jvm_file,
    extract_ts_enum_literal_gates,
    strip_comments_preserve_strings,
)
from .ts_ast import ast_backend_status, enrich_java_with_ast, enrich_ts_with_ast


def ts_available() -> bool:
    """Return True when an optional tree-sitter grammar backend is active."""
    return bool(ast_backend_status().get("available"))


def ddmin_shrink(
    items: list[Any],
    is_failure: Callable[[list[Any]], bool],
    max_checks: int = 400,
) -> list[Any]:
    """Zeller's Delta-Debugging (`ddmin`) 1-minimal counterexample shrinker."""
    cur = list(items)
    if not cur or max_checks <= 0:
        return cur
    checks = 1
    if not is_failure(cur):
        return cur
    if len(cur) == 1:
        return cur

    n = 2
    while len(cur) >= 2 and checks < max_checks:
        chunk_len = max(1, (len(cur) + n - 1) // n)
        chunks = [cur[i : i + chunk_len] for i in range(0, len(cur), chunk_len)]
        reduced = False

        # 1. Try subsets (each chunk alone)
        if len(chunks) > 1:
            for ch in chunks:
                if checks >= max_checks:
                    break
                checks += 1
                if is_failure(ch):
                    cur = ch
                    n = 2
                    reduced = True
                    break
            if reduced:
                continue

        # 2. Try complements (everything except one chunk)
        if len(chunks) > 1:
            for idx in range(len(chunks)):
                if checks >= max_checks:
                    break
                comp = [item for j, ch in enumerate(chunks) if j != idx for item in ch]
                if not comp:
                    continue
                checks += 1
                if is_failure(comp):
                    cur = comp
                    n = max(n - 1, 2)
                    reduced = True
                    break
            if reduced:
                continue

        if n >= len(cur):
            break
        n = min(len(cur), n * 2)

    return cur


def _pick_ident(rng: random.Random, prefix: str, idx: int, k: int) -> str:
    return f"{prefix}{idx}_{k}"


def _hostile_java_noise(rng: random.Random, idx: int, tag: str) -> str:
    """Emit syntax-hostile Java comments, URL strings, char literals, and text blocks."""
    choice = rng.randrange(5)
    if choice == 0:
        return f'// https://api.acme.demo//v1//orders?note={tag} /* not-a-comment */'
    if choice == 1:
        return (
            f'/* multiline // comment ({tag}) "fake" */\n'
            f'private static final String URL_{tag.upper()} = "https://cdn.acme.demo//assets//doc";'
        )
    if choice == 2:
        return f"private static final char DELIM_{tag.upper()} = ')'; private static final char SEMI_{tag.upper()} = ';';"
    if choice == 3:
        return (
            f'private static final String TPL_{tag.upper()} = """\n'
            f'    // fake inside text block\n'
            f'    private String fakeField_{tag};\n'
            f'    case FAKE_SWITCH_{tag.upper()}:\n'
            f'    """;'
        )
    return f'@SuppressWarnings("all") /* trailing {tag} */'


def _render_java_clauses(spec: dict[str, Any], clauses: list[dict[str, Any]]) -> str:
    unit_kind = spec["kind"]
    stem = spec["stem"]
    pkg = spec["pkg"]
    lines: list[str] = [
        f"package {pkg};",
        "",
        "import com.fasterxml.jackson.annotation.*;",
        "import com.fasterxml.jackson.databind.*;",
        "import com.fasterxml.jackson.databind.annotation.*;",
        "import com.fasterxml.jackson.databind.deser.*;",
        "import com.fasterxml.jackson.databind.module.SimpleModule;",
        "import jakarta.validation.constraints.*;",
        "import org.springframework.context.annotation.*;",
        "import java.util.*;",
        "",
    ]

    if unit_kind == "record":
        comp_clauses = [c for c in clauses if c["role"] == "record_comp"]
        noise_clauses = [c for c in clauses if c["role"] == "noise"]
        comp_srcs = [c["text"] for c in comp_clauses]
        imp_clause = f" implements {spec['implements']}" if spec.get("implements") else ""
        lines.append(f"public record {stem}(")
        for ci, c_txt in enumerate(comp_srcs):
            sep = "," if ci < len(comp_srcs) - 1 else ""
            lines.append(f"{c_txt}{sep}")
        lines.append(f"){imp_clause} {{")
        for nc in noise_clauses:
            lines.append(f"    {nc['text']}")
        for c in clauses:
            if c["role"] == "dispatch":
                lines.append(c["text"])
        lines.append("}")
        return "\n".join(lines) + "\n"

    if unit_kind == "enum":
        const_clauses = [c for c in clauses if c["role"] == "enum_const"]
        other_clauses = [c for c in clauses if c["role"] != "enum_const"]
        lines.append(f"public enum {stem} {{")
        if const_clauses:
            for ci, c in enumerate(const_clauses):
                sep = "," if ci < len(const_clauses) - 1 else ";"
                lines.append(f"    {c['text']}{sep}")
        else:
            lines.append("    ;")
        lines.append("    private final String code;")
        lines.append(f"    {stem}(String code) {{ this.code = code; }}")
        lines.append("    public String getCode() { return code; }")
        for oc in other_clauses:
            lines.append(oc["text"])
        lines.append("}")
        return "\n".join(lines) + "\n"

    if unit_kind == "jackson_config":
        lines.append("@Configuration")
        lines.append(f"public class {stem} {{")
        for c in clauses:
            lines.append(c["text"])
        lines.append("}")
        return "\n".join(lines) + "\n"

    # Default: class DTO/Entity/Service
    ext = f" extends {spec['extends']}" if spec.get("extends") else ""
    imp = f" implements {spec['implements']}" if spec.get("implements") else ""
    lines.append(f"public class {stem}{ext}{imp} {{")
    for c in clauses:
        lines.append(c["text"])
    lines.append("}")
    return "\n".join(lines) + "\n"


def _compute_java_expectations(spec: dict[str, Any], clauses: list[dict[str, Any]]) -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    enum_constants: list[str] = []
    switch_labels: list[dict[str, Any]] = []
    jackson_regs: list[dict[str, Any]] = []
    jackson_codec: dict[str, Any] | None = spec.get("baseCodec")

    for c in clauses:
        if c["role"] in ("field", "record_comp") and "field" in c:
            fields.append(dict(c["field"]))
        elif c["role"] == "enum_const" and "constName" in c:
            enum_constants.append(c["constName"])
        elif c["role"] == "dispatch" and "dispatch" in c:
            switch_labels.append(dict(c["dispatch"]))
        elif c["role"] == "jackson_reg" and "reg" in c:
            jackson_regs.append(dict(c["reg"]))

    return {
        "expectedFields": fields,
        "expectedEnumConstants": enum_constants,
        "expectedSwitchLabels": switch_labels,
        "expectedJackson": {
            "registrations": jackson_regs,
            "codec": jackson_codec,
        },
    }


def generate_hostile_java_unit(rng: random.Random, idx: int) -> dict[str, Any]:
    """Generate a hostile Java class/record/enum/@Configuration unit with exact oracle expectations."""
    mode_roll = idx % 4
    pkg = "com.acme.orders.model"
    clauses: list[dict[str, Any]] = []
    spec: dict[str, Any] = {"pkg": pkg, "extends": "", "implements": "", "baseCodec": None}

    if mode_roll == 0:
        unit_kind = "record"
        stem = f"OrderRecord{idx}VO"
        rel = f"src/main/java/com/acme/orders/vo/{stem}.java"
        spec["kind"] = "record"
        spec["stem"] = stem
        if idx % 8 == 0:
            spec["implements"] = "java.io.Serializable"

        field_specs = [
            ("orderNo", "String", True, "order_no", None, False, False),
            ("createdAt", "LocalDateTime", False, None, {"pattern": "DatePattern.NORM_DATETIME_PATTERN", "shape": "STRING", "timezone": "GMT+8"}, False, False),
            ("amountMap", "Map<String, List<OrderItemDTO>>", True, "amount_map", None, True, False),
            ("statusNote", "String", False, None, {"pattern": "yyyy-MM-dd HH:mm:ss"}, False, True),
        ]
        rng.shuffle(field_specs)
        for k, (fname, ftype, req, jname, jfmt, has_deser, has_ser) in enumerate(field_specs[: rng.randint(2, 4)]):
            annots: list[str] = [
                f'@Schema(description = "url https://acme.demo//v1//orders (v{k}) ; \')\'")',
            ]
            if req:
                annots.append("@NotNull")
            if jname:
                annots.append(f'@JsonProperty("{jname}")')
            if jfmt:
                parts = []
                if jfmt["pattern"].startswith("DatePattern"):
                    parts.append(f'pattern = {jfmt["pattern"]}')
                else:
                    parts.append(f'pattern = "{jfmt["pattern"]}"')
                if "shape" in jfmt:
                    parts.append(f'shape = JsonFormat.Shape.{jfmt["shape"]}')
                if "timezone" in jfmt:
                    parts.append(f'timezone = "{jfmt["timezone"]}"')
                annots.append("@JsonFormat(\n        " + ",\n        ".join(parts) + "\n    )")
            if has_deser:
                annots.append("@JsonDeserialize(using = OrderMapDeserializer.class)")
            if has_ser:
                annots.append("@JsonSerialize(using = OrderNoteSerializer.class)")
            comp_txt = "\n    ".join(annots) + f"\n    {ftype} {fname}"
            f_exp: dict[str, Any] = {"name": fname, "persisted": True}
            if jname:
                f_exp["jsonName"] = jname
            if req:
                f_exp["required"] = True
            if jfmt:
                f_exp["jsonFormat"] = {k2: v2 for k2, v2 in jfmt.items() if k2 in ("pattern", "shape", "timezone")}
            if has_deser:
                f_exp["hasFieldDeserializer"] = True
            if has_ser:
                f_exp["hasFieldSerializer"] = True
            clauses.append({"id": f"rec_{k}", "role": "record_comp", "text": comp_txt, "field": f_exp})

        clauses.append({"id": "noise_0", "role": "noise", "text": _hostile_java_noise(rng, idx, "rec0")})
        if rng.random() < 0.7:
            clauses.append({
                "id": "sw_0",
                "role": "dispatch",
                "text": (
                    "    public int mapState(OrderReviewEnum st, int inner) {\n"
                    "        boolean flag = Boolean.TRUE;\n"
                    "        switch (st) {\n"
                    "            case DRAFT_STATE: {\n"
                    "                if (Boolean.FALSE) { return -1; }\n"
                    "                switch (inner) {\n"
                    "                    case INNER_ONE: return 11;\n"
                    "                    case INNER_TWO: return 12;\n"
                    "                    case INNER_THREE: return 13;\n"
                    "                }\n"
                    "                return 1;\n"
                    "            }\n"
                    "            case REVIEW_STATE: return 2;\n"
                    "            case APPROVED_STATE: return 3;\n"
                    "            default: return 0;\n"
                    "        }\n"
                    "    }"
                ),
                "dispatch": {"enum": "", "constants": ["DRAFT_STATE", "REVIEW_STATE", "APPROVED_STATE"], "kind": "switch"},
            })

    elif mode_roll == 1:
        unit_kind = "enum"
        stem = f"EndorsementStatus{idx}Enum"
        rel = f"src/main/java/com/acme/orders/enums/{stem}.java"
        spec["kind"] = "enum"
        spec["stem"] = stem
        c_names = ["DRAFT_INIT", "PENDING_REVIEW", "APPROVED_ACTIVE", "REJECTED_CLOSED"]
        rng.shuffle(c_names)
        for k, cname in enumerate(c_names[: rng.randint(3, 4)]):
            extra_ann = '@Deprecated(since = "1.0 (a,b)") ' if k % 2 == 0 else ""
            # Include parens, strings, URLs, char-like content, and anonymous class bodies
            arg_str = f'"https://acme.demo//state//{cname};)"' if k == 0 else f'"{cname.lower()}"'
            anon_body = (
                " { @Override public String tag() { return \"a,b;}\"; } }"
                if (k == 1 and rng.random() < 0.5)
                else ""
            )
            clauses.append({
                "id": f"ec_{k}",
                "role": "enum_const",
                "text": f"{extra_ann}{cname}({arg_str}){anon_body}",
                "constName": cname,
            })
        clauses.append({"id": "noise_enum", "role": "noise", "text": f"    {_hostile_java_noise(rng, idx, 'enm')}"})
        clauses.append({
            "id": "disp_map",
            "role": "dispatch",
            "text": (
                f"    public static Map<{stem}, String> labels() {{\n"
                f"        boolean ok = Boolean.TRUE;\n"
                f"        return Map.of(\n"
                f"            {stem}.DRAFT_INIT, \"draft // keep\",\n"
                f"            {stem}.PENDING_REVIEW, \"review ) ;\",\n"
                f"            {stem}.APPROVED_ACTIVE, \"approved\"\n"
                f"        );\n"
                f"    }}"
            ),
            "dispatch": {"enum": stem, "constants": ["DRAFT_INIT", "PENDING_REVIEW", "APPROVED_ACTIVE"], "kind": "map"},
        })

    elif mode_roll == 2:
        unit_kind = "jackson_config"
        stem = f"AcmeJackson{idx}Configuration"
        rel = f"src/main/java/com/acme/orders/config/{stem}.java"
        spec["kind"] = "jackson_config"
        spec["stem"] = stem

        clauses.append({
            "id": "jreg_mvc",
            "role": "jackson_reg",
            "text": (
                "    @Bean\n"
                "    public ObjectMapper mvcObjectMapper() {\n"
                "        SimpleModule mod = new SimpleModule();\n"
                "        mod.addDeserializer(OrderDetailDTO.class, new OrderDetailDeserializer());\n"
                "        ObjectMapper om = new ObjectMapper();\n"
                "        om.registerModule(mod);\n"
                "        return om;\n"
                "    }"
            ),
            "reg": {
                "kind": "deserializer",
                "targetType": "OrderDetailDTO",
                "handlerClass": "OrderDetailDeserializer",
                "scopeHint": "global_or_mvc",
                "enclosingMethod": "mvcObjectMapper",
            },
        })
        clauses.append({
            "id": "jreg_redis",
            "role": "jackson_reg",
            "text": (
                "    @Bean\n"
                "    public ObjectMapper redisObjectMapper() {\n"
                "        SimpleModule cacheMod = new SimpleModule();\n"
                "        cacheMod.addSerializer(CachedOrderVO.class, CachedOrderSerializer.INSTANCE);\n"
                "        ObjectMapper om = new ObjectMapper();\n"
                "        om.registerModule(cacheMod);\n"
                "        return om;\n"
                "    }"
            ),
            "reg": {
                "kind": "serializer",
                "targetType": "CachedOrderVO",
                "handlerClass": "CachedOrderSerializer",
                "scopeHint": "scoped_non_mvc",
                "enclosingMethod": "redisObjectMapper",
            },
        })
        clauses.append({
            "id": "jreg_kafka_var",
            "role": "jackson_reg",
            "text": (
                "    @Bean\n"
                "    public ObjectMapper kafkaObjectMapper() {\n"
                "        SimpleModule mqMod = new SimpleModule();\n"
                "        OrderLocalDeserializer localDeser = new OrderLocalDeserializer();\n"
                "        mqMod.addDeserializer(OrderLocalVO.class, localDeser);\n"
                "        ObjectMapper om = new ObjectMapper();\n"
                "        om.registerModule(mqMod);\n"
                "        return om;\n"
                "    }"
            ),
            "reg": {
                "kind": "deserializer",
                "targetType": "OrderLocalVO",
                "handlerClass": "OrderLocalDeserializer",
                "scopeHint": "scoped_non_mvc",
                "enclosingMethod": "kafkaObjectMapper",
            },
        })
        clauses.append({"id": "noise_cfg", "role": "noise", "text": f"    {_hostile_java_noise(rng, idx, 'cfg')}"})

    else:
        unit_kind = "class"
        is_codec = (idx % 8 == 7)
        stem = f"OrderDetail{idx}Deserializer" if is_codec else f"OrderDetail{idx}DO"
        rel = (
            f"src/main/java/com/acme/orders/codec/{stem}.java"
            if is_codec
            else f"src/main/java/com/acme/orders/dal/dataobject/{stem}.java"
        )
        spec["kind"] = "class"
        spec["stem"] = stem
        if is_codec:
            spec["extends"] = "StdDeserializer<OrderAmountVO>"
            spec["implements"] = "ContextualDeserializer"
            spec["baseCodec"] = {
                "kind": "deserializer",
                "targetType": "OrderAmountVO",
                "isContextual": True,
                "hasZeroFallbackRisk": True,
                "callsFindFormatOverrides": True,
            }
            clauses.append({
                "id": "codec_body",
                "role": "noise",
                "text": (
                    f"    public {stem}() {{ super(OrderAmountVO.class); }}\n"
                    "    @Override\n"
                    "    public JsonDeserializer<?> createContextual(DeserializationContext ctxt, BeanProperty prop) {\n"
                    "        JsonFormat.Value fmt = findFormatOverrides(ctxt, prop, handledType());\n"
                    "        return this;\n"
                    "    }\n"
                    "    @Override\n"
                    "    public OrderAmountVO deserialize(JsonParser p, DeserializationContext ctxt) {\n"
                    "        long v = p.getValueAsLong(0L);\n"
                    "        return new OrderAmountVO(v);\n"
                    "    }"
                ),
            })
        else:
            clauses.append({"id": "noise_cls", "role": "noise", "text": f"    {_hostile_java_noise(rng, idx, 'cls')}"})
            cls_fields = [
                ("private", "Long", "orderId", True, "order_id", True, None, False),
                ("private", "String", "externalUrl", False, None, False, None, True),
                ("private", "LocalDateTime", "auditTime", False, "audit_time", False, {"pattern": "yyyy-MM-dd", "shape": "STRING"}, False),
                ("private", "List<Map<String, OrderLineVO>>", "lines", True, None, False, None, False),
            ]
            rng.shuffle(cls_fields)
            for k, (vis, ftype, fname, req, col_name, json_ign, jfmt, non_persisted) in enumerate(cls_fields[: rng.randint(2, 4)]):
                ann: list[str] = []
                if req:
                    ann.append("    @NotNull")
                if non_persisted:
                    ann.append("    @TableField(exist = false)")
                elif col_name:
                    ann.append(f'    @TableField("{col_name}")')
                if json_ign:
                    ann.append("    @JsonIgnore")
                if jfmt:
                    ann.append(f'    @JsonFormat(pattern = "{jfmt["pattern"]}", shape = JsonFormat.Shape.{jfmt["shape"]})')
                ann.append(f'    @Schema(description = "doc https://acme.demo//field//({k})")')
                decl = "\n".join(ann) + f"\n    {vis} {ftype} {fname};"
                f_exp2: dict[str, Any] = {"name": fname, "persisted": not non_persisted}
                if col_name and not non_persisted:
                    f_exp2["column"] = col_name
                if req:
                    f_exp2["required"] = True
                if json_ign:
                    f_exp2["jsonIgnore"] = True
                if jfmt:
                    f_exp2["jsonFormat"] = dict(jfmt)
                clauses.append({"id": f"cf_{k}", "role": "field", "text": decl, "field": f_exp2})

            if rng.random() < 0.7:
                clauses.append({
                    "id": "sw_cls",
                    "role": "dispatch",
                    "text": (
                        "    public String routeAction(ReviewActionEnum action) {\n"
                        "        Boolean ok = Boolean.TRUE;\n"
                        "        switch (action) {\n"
                        "            case ReviewActionEnum.SUBMIT_DOC, ReviewActionEnum.REOPEN_DOC -> {\n"
                        "                return \"submit // ok\";\n"
                        "            }\n"
                        "            case ReviewActionEnum.APPROVE_DOC -> {\n"
                        "                return \"approve ) ;\";\n"
                        "            }\n"
                        "            default -> { return \"none\"; }\n"
                        "        }\n"
                        "    }"
                    ),
                    "dispatch": {
                        "enum": "ReviewActionEnum",
                        "constants": ["SUBMIT_DOC", "REOPEN_DOC", "APPROVE_DOC"],
                        "kind": "switch",
                    },
                })

    source = _render_java_clauses(spec, clauses)
    exps = _compute_java_expectations(spec, clauses)
    return {
        "lang": "java",
        "rel": rel,
        "stem": stem,
        "kind": unit_kind,
        "spec": spec,
        "clauses": clauses,
        "source": source,
        "render": lambda sub: _render_java_clauses(spec, sub),
        "expectationsFor": lambda sub: _compute_java_expectations(spec, sub),
        **exps,
    }


def _render_ts_vue_clauses(spec: dict[str, Any], clauses: list[dict[str, Any]]) -> str:
    is_vue = spec["isVue"]
    lines: list[str] = []
    if is_vue:
        lines.append("<template>")
        lines.append('  <!-- Don\'t leak comment gate: case \'FAKE_TPL\': -->')
        lines.append("  <div class=\"order-panel\">")
        lines.append("    <span>Don't submit before user's review isn't complete</span>")
        lines.append("  </div>")
        lines.append("</template>")
        lines.append('<script setup lang="ts">')
    lines.append("const API_BASE = '/api/v1';")
    lines.append("// https://acme.demo//api // Don't treat URL slashes as comments")
    for c in clauses:
        lines.append(c["text"])
    if is_vue:
        lines.append("</script>")
    return "\n".join(lines) + "\n"


def _compute_ts_vue_expectations(clauses: list[dict[str, Any]]) -> dict[str, Any]:
    gates: list[dict[str, Any]] = []
    req_props: list[dict[str, str]] = []
    for c in clauses:
        if "gate" in c:
            gates.append(dict(c["gate"]))
        if "reqProps" in c:
            req_props.append(dict(c["reqProps"]))
    return {"expectedGates": gates, "expectedReqProps": req_props}


def generate_hostile_ts_vue_unit(rng: random.Random, idx: int) -> dict[str, Any]:
    """Generate a hostile `.ts` or `.vue` unit with exact gate & request-object expectations."""
    is_vue = (idx % 2 == 0)
    ext = ".vue" if is_vue else ".ts"
    rel = f"src/views/orders/OrderGate{idx}{ext}"
    spec = {"isVue": is_vue, "rel": rel}
    clauses: list[dict[str, Any]] = []

    rec_keys = ["DRAFT_ORDER", "PENDING_REVIEW", "APPROVED_ORDER"]
    if rng.random() < 0.5:
        rec_keys.append("CANCELLED_ORDER")
    rec_entries = ",\n".join(
        f"  {k}: {{ label: \"State ' {k} // Don't break\", meta: {{ url: '/fake/nested' }} }}"
        for k in rec_keys
    )
    clauses.append({
        "id": "gate_record",
        "text": (
            "const STATUS_META: Record<string, { label: string; meta?: { url: string } }> = {\n"
            f"{rec_entries}\n"
            "};"
        ),
        "gate": {"kind": "record", "name": "STATUS_META", "literals": rec_keys},
    })

    set_lits = ["SUBMIT_ACTION", "APPROVE_ACTION", "REJECT_ACTION"]
    clauses.append({
        "id": "gate_set",
        "text": (
            "const ALLOWED_ACTIONS: Set<string> = new Set<string>(["
            + ", ".join(f"'{s}'" for s in set_lits)
            + "]);"
        ),
        "gate": {"kind": "set", "name": "ALLOWED_ACTIONS", "literals": set_lits},
    })

    if rng.random() < 0.75:
        arr_lits = ["LOCKED_STATE", "ARCHIVED_STATE"]
        clauses.append({
            "id": "gate_includes",
            "text": (
                "const isTerminal = (st: string): boolean => "
                + "["
                + ", ".join(f"'{s}'" for s in arr_lits)
                + "].includes(st);"
            ),
            "gate": {"kind": "array", "name": "inline.includes", "literals": arr_lits},
        })

    if rng.random() < 0.75:
        sw_lits = ["STEP_CREATE", "STEP_ENDORSE", "STEP_COMPLETE"]
        clauses.append({
            "id": "gate_switch",
            "text": (
                "function resolveStep(step: string, sub: string): string {\n"
                "  const fakeStr = \"case 'FAKE_STR_CASE':\";\n"
                "  switch (step) {\n"
                "    case 'STEP_CREATE': {\n"
                "      switch (sub) {\n"
                "        case 'INNER_SUB_A': return 'a';\n"
                "        case 'INNER_SUB_B': return 'b';\n"
                "      }\n"
                "      return `STEP_CREATE // ${API_BASE}`;\n"
                "    }\n"
                "    case 'STEP_ENDORSE': return `STEP_ENDORSE // ${API_BASE}`;\n"
                "    case 'STEP_COMPLETE': return `STEP_COMPLETE // ${API_BASE}`;\n"
                "    default: return 'UNKNOWN';\n"
                "  }\n"
                "}"
            ),
            "gate": {"kind": "switch", "name": "switch", "literals": sw_lits},
        })

    url_expr = "`${API_BASE}/orders/${orderId}/endorse`" if idx % 3 != 0 else "'/orders/submit'"
    method_lit = rng.choice(["'POST'", "'PUT'", "'PATCH'"])
    clauses.append({
        "id": "req_obj",
        "text": (
            "export function submitOrder(orderId: string) {\n"
            "  return request({\n"
            f"    url: {url_expr},\n"
            f"    method: {method_lit},\n"
            "    data: {\n"
            "      url: '/nested/should-not-win',\n"
            "      method: 'DELETE',\n"
            "      note: \"Don't split inside { nested: 'a,b' }\"\n"
            "    }\n"
            "  });\n"
            "}"
        ),
        "objStr": (
            "{\n"
            f"    url: {url_expr},\n"
            f"    method: {method_lit},\n"
            "    data: {\n"
            "      url: '/nested/should-not-win',\n"
            "      method: 'DELETE',\n"
            "      note: \"Don't split inside { nested: 'a,b' }\"\n"
            "    }\n"
            "  }"
        ),
        "reqProps": {"url": url_expr, "method": method_lit},
    })

    source = _render_ts_vue_clauses(spec, clauses)
    exps = _compute_ts_vue_expectations(clauses)
    return {
        "lang": "vue" if is_vue else "ts",
        "rel": rel,
        "spec": spec,
        "clauses": clauses,
        "source": source,
        "render": lambda sub: _render_ts_vue_clauses(spec, sub),
        "expectationsFor": lambda sub: _compute_ts_vue_expectations(sub),
        **exps,
    }


def _check_java_unit(unit: dict[str, Any], clauses: list[dict[str, Any]]) -> list[str]:
    errs: list[str] = []
    source = unit["render"](clauses)
    exps = unit["expectationsFor"](clauses)
    clean = strip_comments_preserve_strings(source)
    stem = unit["stem"]
    rel = unit["rel"]
    kind = unit["kind"]

    record_params: str | None = None
    if kind == "record":
        rm = re.search(rf"\brecord\s+{re.escape(stem)}\s*\(", clean)
        if rm:
            record_params, _ = _extract_balanced_call_body(clean, rm.end() - 1)
        else:
            errs.append("record header not matched in clean source")

    # 1. Fields check
    if kind in ("record", "class"):
        got_fields = _extract_jvm_fields(clean, record_params)
        got_by_name = {f["name"]: f for f in got_fields}
        for ef in exps["expectedFields"]:
            fn = ef["name"]
            if fn not in got_by_name:
                errs.append(f"missing field {fn}")
                continue
            gf = got_by_name[fn]
            for k in ("persisted", "required", "jsonIgnore", "jsonName", "column", "hasFieldDeserializer", "hasFieldSerializer"):
                if k in ef and gf.get(k) != ef[k]:
                    errs.append(f"field {fn}.{k}: expected {ef[k]!r}, got {gf.get(k)!r}")
            if "jsonFormat" in ef:
                if gf.get("jsonFormat") != ef["jsonFormat"]:
                    errs.append(f"field {fn}.jsonFormat: expected {ef['jsonFormat']!r}, got {gf.get('jsonFormat')!r}")
        for gf in got_fields:
            if gf["name"].startswith("fakeField"):
                errs.append(f"leaked fake text-block field {gf['name']}")

    # 2. Enum constants check
    if kind == "enum":
        got_consts = _extract_jvm_enum_constants(clean, stem)
        if got_consts != exps["expectedEnumConstants"]:
            errs.append(f"enum constants mismatch: expected {exps['expectedEnumConstants']!r}, got {got_consts!r}")

    # 3. Enum dispatches / switch labels check
    got_dispatches = _extract_jvm_enum_dispatches(clean)
    for ed in exps["expectedSwitchLabels"]:
        matched = [
            gd for gd in got_dispatches
            if gd.get("kind") == ed["kind"]
            and set(ed["constants"]).issubset(set(gd.get("constants") or ()))
            and not any(c.startswith("INNER_") for c in (gd.get("constants") or ()))
        ]
        if not matched:
            errs.append(f"missing or contaminated enum dispatch {ed!r}, got {got_dispatches!r}")
    for gd in got_dispatches:
        if any(c.startswith("FAKE_") or c in ("TRUE", "FALSE") for c in (gd.get("constants") or ())):
            errs.append(f"leaked bogus dispatch constant in {gd!r}")

    # 4. Jackson info check
    parsed = analyze_jvm_file(source, rel, stem, is_controller=False)
    got_regs, got_codec = _extract_jvm_jackson_info(
        clean,
        stem,
        parsed["extendsTypes"],
        parsed["implementsTypes"],
        parsed["superGenerics"],
        parsed["methods"],
        parsed["functions"],
    )
    for er in exps["expectedJackson"]["registrations"]:
        matched_reg = [
            gr for gr in got_regs
            if gr.get("targetType") == er["targetType"]
            and gr.get("handlerClass") == er["handlerClass"]
            and gr.get("scopeHint") == er["scopeHint"]
            and gr.get("kind") == er["kind"]
        ]
        if not matched_reg:
            errs.append(f"missing jackson registration {er!r}, got {got_regs!r}")
    exp_codec = exps["expectedJackson"]["codec"]
    if exp_codec is not None:
        if got_codec != exp_codec:
            errs.append(f"jackson codec mismatch: expected {exp_codec!r}, got {got_codec!r}")

    # 5. Optional tree-sitter differential sanity check when available
    if ts_available():
        ast_res = enrich_java_with_ast(source, stem)
        if ast_res is not None:
            parsed_fns = set(parsed.get("functions") or ())
            for fn_nm in ast_res.get("functions") or ():
                if fn_nm != stem and fn_nm not in parsed_fns:
                    errs.append(f"tree-sitter differential: function {fn_nm} missing in analyze_jvm_file")

    return errs


def _check_ts_vue_unit(unit: dict[str, Any], clauses: list[dict[str, Any]]) -> list[str]:
    errs: list[str] = []
    source = unit["render"](clauses)
    exps = unit["expectationsFor"](clauses)
    rel = unit["rel"]

    got_gates, _ = extract_ts_enum_literal_gates(source, rel)
    for eg in exps["expectedGates"]:
        matched = [
            gg for gg in got_gates
            if gg.get("kind") == eg["kind"]
            and (not eg["name"] or gg.get("name") == eg["name"])
            and set(eg["literals"]).issubset(set(gg.get("literals") or ()))
            and not any(str(lit).startswith("INNER_") for lit in (gg.get("literals") or ()))
        ]
        if not matched:
            errs.append(f"missing or contaminated TS/Vue gate {eg!r}, got {got_gates!r}")
    for gg in got_gates:
        if any(str(lit).startswith("FAKE_") for lit in (gg.get("literals") or ())):
            errs.append(f"leaked fake gate literal in {gg!r}")

    for c in clauses:
        if "objStr" in c and "reqProps" in c:
            got_url = _extract_ts_obj_prop_expr(c["objStr"], "url")
            got_method = _extract_ts_obj_prop_expr(c["objStr"], "method")
            if got_url != c["reqProps"]["url"]:
                errs.append(f"_extract_ts_obj_prop_expr url mismatch: expected {c['reqProps']['url']!r}, got {got_url!r}")
            if got_method != c["reqProps"]["method"]:
                errs.append(f"_extract_ts_obj_prop_expr method mismatch: expected {c['reqProps']['method']!r}, got {got_method!r}")

    if ts_available():
        ext = ".vue" if rel.endswith(".vue") else ".ts"
        ast_res = enrich_ts_with_ast(source, ext)
        if ast_res is not None and any(c.get("id") == "req_obj" for c in clauses):
            if "submitOrder" not in (ast_res.get("functions") or ()):
                errs.append("tree-sitter differential: submitOrder missing from TS AST")

    return errs


def save_fuzz_failure_corpus(
    corpus_dir: Path,
    failures: list[dict[str, Any]],
) -> list[Path]:
    """Persist minimized ddmin parser failure reproducers into an OSS-Fuzz-style JSON regression corpus."""
    if not failures:
        return []
    corpus_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for f in failures:
        lang = str(f.get("lang") or "java")
        base_seed = int(f["baseSeed"]) if f.get("baseSeed") is not None else 20261227
        seed_idx = int(f["seedIdx"]) if f.get("seedIdx") is not None else 0
        clause_ids = [str(x) for x in (f.get("minimalClauseIds") or ())]
        sig = hashlib.sha256(f"{lang}:{base_seed}:{seed_idx}:{','.join(clause_ids)}".encode("utf-8")).hexdigest()[:10]
        out_p = corpus_dir / f"{lang}_seed{base_seed}_{seed_idx}_{sig}.json"
        payload = {
            "schemaVersion": 1,
            "lang": lang,
            "baseSeed": base_seed,
            "seedIdx": seed_idx,
            "rel": str(f.get("rel") or ""),
            "minimalClauseIds": clause_ids,
            "recordedErrors": list(f.get("errors") or []),
        }
        out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        written.append(out_p)
    return written


def replay_fuzz_corpus(corpus_dir: Path | None) -> dict[str, Any]:
    """Deterministically replay persisted minimized counterexamples before random mutation trials."""
    if corpus_dir is None or not corpus_dir.is_dir():
        return {"ok": True, "replayedCount": 0, "failures": []}
    replayed = 0
    failures: list[dict[str, Any]] = []
    for fp in sorted(corpus_dir.glob("*.json")):
        try:
            item = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(item, dict):
            continue
        lang = str(item.get("lang") or "java")
        base_seed = int(item["baseSeed"]) if item.get("baseSeed") is not None else 20261227
        seed_idx = int(item["seedIdx"]) if item.get("seedIdx") is not None else 0
        keep_ids = set(str(x) for x in (item.get("minimalClauseIds") or ()))
        rng = random.Random(base_seed)
        target_unit: dict[str, Any] | None = None
        for idx in range(seed_idx + 1):
            j_u = generate_hostile_java_unit(rng, idx)
            ts_u = generate_hostile_ts_vue_unit(rng, idx)
            if idx == seed_idx:
                target_unit = j_u if lang == "java" else ts_u
        if target_unit is None:
            continue
        sub_clauses = [c for c in target_unit["clauses"] if c["id"] in keep_ids] or list(target_unit["clauses"])
        errs = (
            _check_java_unit(target_unit, sub_clauses)
            if lang == "java"
            else _check_ts_vue_unit(target_unit, sub_clauses)
        )
        replayed += 1
        if errs:
            failures.append({
                "corpusFile": str(fp),
                "seedIdx": seed_idx,
                "baseSeed": base_seed,
                "lang": lang,
                "rel": target_unit["rel"],
                "errors": errs,
                "minimalClauseIds": [c["id"] for c in sub_clauses],
                "minimalSource": target_unit["render"](sub_clauses),
            })
    return {"ok": len(failures) == 0, "replayedCount": replayed, "failures": failures}


def run_parser_fuzz_campaign(
    seeds: int = 250,
    base_seed: int = 20261227,
    *,
    corpus_dir: Path | None = None,
    save_failures_to_dir: Path | None = None,
) -> dict[str, Any]:
    """Run seeded adversarial grammar fuzzing across Java and TS/Vue micro-parsers, shrinking any failure via ddmin."""
    default_corpus = corpus_dir
    if default_corpus is None:
        cand_dir = Path(__file__).resolve().parents[2] / "tests/fixtures/fuzz_corpus"
        if cand_dir.is_dir():
            default_corpus = cand_dir
    corpus_res = replay_fuzz_corpus(default_corpus)
    rng = random.Random(base_seed)
    failures: list[dict[str, Any]] = list(corpus_res["failures"])
    ts_active = ts_available()

    for idx in range(seeds):
        j_unit = generate_hostile_java_unit(rng, idx)
        j_errs = _check_java_unit(j_unit, j_unit["clauses"])
        if j_errs:
            min_clauses = ddmin_shrink(
                j_unit["clauses"],
                lambda sub: bool(_check_java_unit(j_unit, sub)),
            )
            failures.append({
                "seedIdx": idx,
                "baseSeed": base_seed,
                "lang": "java",
                "rel": j_unit["rel"],
                "errors": j_errs,
                "minimalClauseIds": [c["id"] for c in min_clauses],
                "minimalSource": j_unit["render"](min_clauses),
            })

        ts_unit = generate_hostile_ts_vue_unit(rng, idx)
        ts_errs = _check_ts_vue_unit(ts_unit, ts_unit["clauses"])
        if ts_errs:
            min_clauses = ddmin_shrink(
                ts_unit["clauses"],
                lambda sub: bool(_check_ts_vue_unit(ts_unit, sub)),
            )
            failures.append({
                "seedIdx": idx,
                "baseSeed": base_seed,
                "lang": ts_unit["lang"],
                "rel": ts_unit["rel"],
                "errors": ts_errs,
                "minimalClauseIds": [c["id"] for c in min_clauses],
                "minimalSource": ts_unit["render"](min_clauses),
            })

    out_corpus_dir = save_failures_to_dir
    if out_corpus_dir is None and os.environ.get("COTOUCH_FUZZ_SAVE_CORPUS", "").strip() == "1":
        out_corpus_dir = Path(__file__).resolve().parents[2] / "tests/fixtures/fuzz_corpus"
    if failures and out_corpus_dir is not None:
        save_fuzz_failure_corpus(out_corpus_dir, [f for f in failures if "corpusFile" not in f])

    return {
        "ok": len(failures) == 0,
        "seeds": seeds,
        "baseSeed": base_seed,
        "javaTrials": seeds,
        "tsVueTrials": seeds,
        "corpusReplayed": corpus_res["replayedCount"],
        "tsAstChecked": ts_active,
        "failures": failures,
    }
