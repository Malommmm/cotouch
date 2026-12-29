use std::fs;
use std::path::Path;
use std::sync::Arc;

use cotouch_core::extractors::{
    GatewayRewriteChain, LanguageExtractor, RepoContext, TsContractsExtractor, TsModuleResolver,
    VueTsxRegionExtractor,
};
use cotouch_core::schema::{EdgeRelation, NodeKind, NodeRole, Provenance};
use cotouch_core::{FileDigest, Store};
use serde_json::Value;

fn write_fixture(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create fixture parent dir");
    }
    fs::write(full, content).expect("write fixture file");
}

#[test]
fn test_gateway_3hop_vite_nginx_spring_gateway_rewrite_and_fe_rbac_store() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let web = tmp.path().join("web");
    let deploy = tmp.path().join("deploy");
    let gateway = tmp.path().join("gateway");
    let order_svc = tmp.path().join("order-svc");

    // 1. Vite proxy strips /dev-api
    write_fixture(
        &web,
        "vite.config.ts",
        r#"import { defineConfig } from 'vite';
export default defineConfig({
  server: {
    proxy: {
      '/dev-api': {
        target: 'http://nginx:80',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/dev-api/, ''),
      },
    },
  },
});
"#,
    );

    // 2. Nginx strips /mall/ via trailing-slash proxy_pass
    write_fixture(
        &deploy,
        "nginx.conf",
        r#"server {
  listen 80;
  location /mall/ {
    proxy_pass http://gw/;
  }
}
"#,
    );

    // 3. Spring Cloud Gateway strips /mall via StripPrefix=1
    write_fixture(
        &gateway,
        "src/main/resources/application.yml",
        r#"spring:
  cloud:
    gateway:
      routes:
        - id: mall-route
          uri: lb://order-svc
          predicates:
            - Path=/mall/**
          filters:
            - StripPrefix=1
"#,
    );

    // 4. Backend service context-path: /svc
    write_fixture(
        &order_svc,
        "src/main/resources/application.yml",
        r#"server:
  port: 8081
  servlet:
    context-path: /svc
"#,
    );

    let repos = vec![
        ("web".into(), web.clone()),
        ("deploy".into(), deploy.clone()),
        ("gateway".into(), gateway.clone()),
        ("order-svc".into(), order_svc.clone()),
    ];
    let (chain, units) = GatewayRewriteChain::discover(&repos).expect("discover gateway chain");

    assert_eq!(chain.context_path_for_repo("order-svc"), "/svc");
    assert_eq!(chain.context_path_for_repo("web"), "");

    let post_vite = chain.expand_fe_url_candidates("web", "/mall/svc/orders/refund");
    assert!(
        post_vite.contains(&"/svc/orders/refund".to_string()),
        "expected /svc/orders/refund in {post_vite:?}"
    );
    assert!(
        post_vite.contains(&"/orders/refund".to_string()),
        "expected /orders/refund in {post_vite:?}"
    );

    let full_3hop = chain.expand_fe_url_candidates("web", "/dev-api/mall/svc/orders/refund");
    assert!(
        full_3hop.contains(&"/dev-api/mall/svc/orders/refund".to_string()),
        "expected original path in {full_3hop:?}"
    );
    assert!(
        full_3hop.contains(&"/mall/svc/orders/refund".to_string()),
        "expected post-Vite path in {full_3hop:?}"
    );
    assert!(
        full_3hop.contains(&"/svc/orders/refund".to_string()),
        "expected post-Nginx/SCG path in {full_3hop:?}"
    );
    assert!(
        full_3hop.contains(&"/orders/refund".to_string()),
        "expected post-context-path in {full_3hop:?}"
    );

    let all_nodes: Vec<_> = units.iter().flat_map(|(_, u)| &u.nodes).collect();
    let all_edges: Vec<_> = units.iter().flat_map(|(_, u)| &u.edges).collect();
    assert!(
        all_nodes.iter().any(|n| {
            n.kind == NodeKind::GatewayConfig
                && n.role == NodeRole::Gateway
                && n.provenance == Provenance::GatewayCfg
        }),
        "expected GatewayConfig nodes, got {all_nodes:?}"
    );
    assert!(
        all_edges
            .iter()
            .any(|e| e.relation == EdgeRelation::RewritesRoute),
        "expected RewritesRoute edges, got {all_edges:?}"
    );

    // Ensure Vite rule from `web` does NOT leak to unrelated repo alias `admin`
    let admin_candidates = chain.expand_fe_url_candidates("admin", "/dev-api/orders/list");
    assert!(
        !admin_candidates.contains(&"/orders/list".to_string()),
        "Vite rule for `web` must not apply to `admin`: {admin_candidates:?}"
    );

    // Persist gateway units into Schema v5 SQLite store
    let mut store = Store::open_in_memory().expect("open store");
    let digest = FileDigest {
        mtime_ns: 1,
        size_bytes: 10,
        content_sha256: "aa".repeat(32),
    };
    let batch: Vec<_> = units
        .into_iter()
        .map(|(qf, u)| (qf, digest.clone(), u))
        .collect();
    store
        .sync_incremental(&batch, &[])
        .expect("gateway units must persist cleanly");

    // 5. Vue v-hasPermi + Pinia $patch member tracking
    write_fixture(
        &web,
        "src/stores/auth.ts",
        r#"import { defineStore } from 'pinia';
export const useAuthStore = defineStore('auth-session', {
  state: () => ({
    token: '',
    userName: '',
  }),
  getters: {
    isLoggedIn: (state) => Boolean(state.token),
  },
  actions: {
    logout() {
      this.token = '';
    },
  },
});
"#,
    );
    let vue_src = r#"<template>
  <button v-hasPermi="['trade:order:refund']">Refund</button>
</template>
<script setup lang="ts">
import { useAuthStore } from '../stores/auth';
const authStore = useAuthStore();
function doRefund() {
  const name = authStore.userName;
  authStore.$patch({ token: 'x' });
  return name;
}
</script>
"#;
    write_fixture(&web, "src/views/Refund.vue", vue_src);

    let resolver = Arc::new(TsModuleResolver::discover(&web).expect("discover web"));
    let ts_ext = Arc::new(TsContractsExtractor::new(resolver));
    let vue_ext = VueTsxRegionExtractor::new(Arc::clone(&ts_ext));
    let ctx = RepoContext::new("web", &web);

    let store_src = fs::read_to_string(web.join("src/stores/auth.ts")).unwrap();
    let store_unit = ts_ext
        .extract(&ctx, "src/stores/auth.ts", &store_src)
        .expect("extract auth store");
    let store_node = store_unit
        .nodes
        .iter()
        .find(|n| n.node_id == "store:auth-session")
        .expect("auth-session store node");
    let store_meta: Value = serde_json::from_str(&store_node.meta_json).unwrap();
    assert_eq!(store_meta["hook"], "useAuthStore");
    assert_eq!(
        store_meta["state"],
        serde_json::json!(["token", "userName"])
    );
    assert_eq!(store_meta["actions"], serde_json::json!(["logout"]));
    assert_eq!(
        store_meta["members"],
        serde_json::json!(["isLoggedIn", "logout", "token", "userName"])
    );

    let vue_unit = vue_ext
        .extract(&ctx, "src/views/Refund.vue", vue_src)
        .expect("extract Refund.vue");

    assert!(
        vue_unit.nodes.iter().any(|n| {
            n.node_id == "perm:trade:order:refund"
                && n.kind == NodeKind::PermCode
                && n.role == NodeRole::ChannelKey
                && n.provenance == Provenance::SfcSlicer
        }),
        "expected PermCode node perm:trade:order:refund, got {:?}",
        vue_unit.nodes
    );
    assert!(
        vue_unit.edges.iter().any(|e| {
            e.src_id == "file:web:src/views/Refund.vue"
                && e.dst_id == "perm:trade:order:refund"
                && e.relation == EdgeRelation::GuardsAuth
        }),
        "expected GuardsAuth edge, got {:?}",
        vue_unit.edges
    );

    let write_edge = vue_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:auth-session")
        .expect("WritesStore -> store:auth-session");
    let write_meta: Value = serde_json::from_str(&write_edge.meta_json).unwrap();
    assert_eq!(write_meta["patched_keys"], serde_json::json!(["token"]));
    assert_eq!(write_meta["used_members"], serde_json::json!(["token"]));
    assert_eq!(write_meta["is_bypass_mutator"], true);

    let read_edge = vue_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:auth-session")
        .expect("ReadsStore -> store:auth-session");
    let read_meta: Value = serde_json::from_str(&read_edge.meta_json).unwrap();
    assert_eq!(read_meta["used_members"], serde_json::json!(["userName"]));
}

#[test]
fn test_gateway_nginx_and_spring_rewrite_edge_cases() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let deploy = tmp.path().join("deploy");
    let gw = tmp.path().join("gw");
    let svc = tmp.path().join("svc");

    write_fixture(
        &deploy,
        "conf.d/api.conf",
        r#"server {
  # Replacement prefix in proxy_pass
  location /legacy/ {
    proxy_pass http://upstream_api/v2/;
  }
  # Regex rewrite with nested if block and trailing break
  location /shop/ {
    if ($request_method = OPTIONS) {
      return 204;
    }
    rewrite ^/shop/(.*)$ /store/$1 break;
    proxy_pass http://upstream_shop;
  }
}
"#,
    );

    // Ignored conf without location / proxy_pass / rewrite
    write_fixture(&deploy, "mime.conf", "types { text/html html; }\n");

    // Spring Cloud Gateway map-style + RewritePath with both $\{seg} and ${seg}
    write_fixture(
        &gw,
        "application-prod.yaml",
        r#"spring:
  cloud:
    gateway:
      routes:
        - id: rewrite-route
          uri: lb://catalog
          predicates:
            - name: Path
              args:
                pattern: /v1/cat/**
          filters:
            - name: RewritePath
              args:
                regexp: /v1/cat/(?<seg>.*)
                replacement: /catalog/$\{seg}
        - id: short-rewrite
          uri: lb://promo
          predicates:
            - Path=/promo/**
          filters:
            - RewritePath=/promo/(?<rest>.*), /mkt/${rest}
        - id: map-strip
          uri: lb://user
          predicates:
            - Path=/u/api/**
          filters:
            - name: StripPrefix
              args:
                parts: 2
"#,
    );

    write_fixture(
        &svc,
        "application-dev.properties",
        "# comment line\nserver.servlet.context-path=/catalog\n",
    );

    let (chain, units) = GatewayRewriteChain::discover(&[
        ("deploy".into(), deploy),
        ("gw".into(), gw),
        ("svc".into(), svc),
    ])
    .expect("discover edge cases");

    assert_eq!(chain.context_path_for_repo("svc"), "/catalog");
    assert!(
        units.iter().all(|(qf, _)| !qf.ends_with("mime.conf")),
        "unrelated .conf must be skipped"
    );

    let legacy = chain.expand_fe_url_candidates("fe", "/legacy/items/42");
    assert!(
        legacy.contains(&"/v2/items/42".to_string()),
        "proxy_pass replacement prefix failed: {legacy:?}"
    );

    let shop = chain.expand_fe_url_candidates("fe", "/shop/cart/add");
    assert!(
        shop.contains(&"/store/cart/add".to_string()),
        "nginx rewrite directive failed: {shop:?}"
    );

    let cat = chain.expand_fe_url_candidates("fe", "/v1/cat/books/7");
    assert!(
        cat.contains(&"/catalog/books/7".to_string()),
        "SCG RewritePath map failed: {cat:?}"
    );
    assert!(
        cat.contains(&"/books/7".to_string()),
        "context-path strip after RewritePath failed: {cat:?}"
    );

    let promo = chain.expand_fe_url_candidates("fe", "/promo/flash/1");
    assert!(
        promo.contains(&"/mkt/flash/1".to_string()),
        "SCG short RewritePath failed: {promo:?}"
    );

    let stripped = chain.expand_fe_url_candidates("fe", "/u/api/profile/me");
    assert!(
        stripped.contains(&"/profile/me".to_string()),
        "SCG map StripPrefix=2 failed: {stripped:?}"
    );
}

#[test]
fn test_gateway_fe_rbac_jsx_directives_and_store_member_merging() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let root = tmp.path();

    // Pinia setup store returning object + Zustand store
    write_fixture(
        root,
        "src/stores/session.ts",
        r#"import { defineStore } from 'pinia';
import { ref } from 'vue';
export const useSessionStore = defineStore('session', () => {
  const token = ref('');
  const role = ref('guest');
  function reset() { token.value = ''; }
  return { token, role, reset, extraGetter: () => role.value };
});
"#,
    );
    write_fixture(
        root,
        "src/stores/ui.ts",
        r#"import { create } from 'zustand';
export const useUiStore = create((set) => ({
  theme: 'light',
  sidebarOpen: false,
  toggle: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
}));
"#,
    );

    let vue_src = r#"<template>
  <div>
    <button v-hasRole="'admin'">Role</button>
    <button v-auth="'order:export'">Export</button>
    <button v-permission="['order:close', 'order:delete']">Close</button>
  </div>
</template>
<script setup lang="ts">
import { storeToRefs } from 'pinia';
import { useSessionStore } from '../stores/session';
const session = useSessionStore();
const { token, role } = storeToRefs(session);
function mutate() {
  session.token = 'abc';
  session.$patch({ role: 'admin' });
  session.reset();
  return token.value + role.value;
}
</script>
"#;
    let tsx_src = r#"import { useUiStore } from '../stores/ui';
export function Toolbar() {
  const theme = useUiStore((s) => s.theme);
  const canEdit = hasPermi('doc:write');
  const canView = checkPermi(['doc:read', 'doc:share']);
  const ok = hasPermission('doc:admin') && hasAuth('doc:audit');
  useUiStore.setState({ sidebarOpen: true });
  return (
    <div>
      {canEdit && canView && ok && <Access perm="page:settings" />}
      <button permission="btn:deploy" hasPermi={['ops:deploy']}>{theme}</button>
    </div>
  );
}
"#;
    write_fixture(root, "src/views/Panel.vue", vue_src);
    write_fixture(root, "src/views/Toolbar.tsx", tsx_src);

    let resolver = Arc::new(TsModuleResolver::discover(root).expect("discover"));
    let ts_ext = Arc::new(TsContractsExtractor::new(resolver));
    let vue_ext = VueTsxRegionExtractor::new(Arc::clone(&ts_ext));
    let ctx = RepoContext::new("web", root);

    // Check setup-store members include returned keys
    let sess_src = fs::read_to_string(root.join("src/stores/session.ts")).unwrap();
    let sess_unit = ts_ext
        .extract(&ctx, "src/stores/session.ts", &sess_src)
        .expect("extract session store");
    let sess_node = sess_unit
        .nodes
        .iter()
        .find(|n| n.node_id == "store:session")
        .expect("session store node");
    let sess_meta: Value = serde_json::from_str(&sess_node.meta_json).unwrap();
    assert_eq!(
        sess_meta["members"],
        serde_json::json!(["extraGetter", "reset", "role", "token"])
    );

    // Check Vue directives and merged store edges
    let vue_unit = vue_ext
        .extract(&ctx, "src/views/Panel.vue", vue_src)
        .expect("extract Panel.vue");
    for code in ["admin", "order:export", "order:close", "order:delete"] {
        let pid = format!("perm:{code}");
        assert!(
            vue_unit
                .edges
                .iter()
                .any(|e| { e.relation == EdgeRelation::GuardsAuth && e.dst_id == pid }),
            "missing GuardsAuth -> {pid} in {:?}",
            vue_unit.edges
        );
    }

    let read_sess = vue_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:session")
        .expect("ReadsStore -> store:session");
    let rs_meta: Value = serde_json::from_str(&read_sess.meta_json).unwrap();
    assert_eq!(
        rs_meta["used_members"],
        serde_json::json!(["role", "token"])
    );

    let write_sess = vue_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:session")
        .expect("WritesStore -> store:session");
    let ws_meta: Value = serde_json::from_str(&write_sess.meta_json).unwrap();
    assert_eq!(
        ws_meta["used_members"],
        serde_json::json!(["reset", "role", "token"])
    );
    assert_eq!(
        ws_meta["patched_keys"],
        serde_json::json!(["role", "token"])
    );
    assert_eq!(ws_meta["is_bypass_mutator"], true);

    // Check TS/JSX RBAC calls, JSX attributes, and Zustand selector/setState
    let tsx_unit = ts_ext
        .extract(&ctx, "src/views/Toolbar.tsx", tsx_src)
        .expect("extract Toolbar.tsx");
    for code in [
        "doc:write",
        "doc:read",
        "doc:share",
        "doc:admin",
        "doc:audit",
        "page:settings",
        "btn:deploy",
        "ops:deploy",
    ] {
        let pid = format!("perm:{code}");
        assert!(
            tsx_unit.nodes.iter().any(|n| {
                n.node_id == pid
                    && n.kind == NodeKind::PermCode
                    && n.role == NodeRole::ChannelKey
                    && n.provenance == Provenance::Oxc
            }),
            "missing PermCode {pid} in {:?}",
            tsx_unit.nodes
        );
        assert!(
            tsx_unit
                .edges
                .iter()
                .any(|e| e.relation == EdgeRelation::GuardsAuth && e.dst_id == pid),
            "missing GuardsAuth -> {pid} in {:?}",
            tsx_unit.edges
        );
    }

    let read_ui = tsx_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:useUiStore")
        .expect("ReadsStore -> store:useUiStore");
    let rui_meta: Value = serde_json::from_str(&read_ui.meta_json).unwrap();
    assert_eq!(rui_meta["used_members"], serde_json::json!(["theme"]));

    let write_ui = tsx_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:useUiStore")
        .expect("WritesStore -> store:useUiStore");
    let wui_meta: Value = serde_json::from_str(&write_ui.meta_json).unwrap();
    assert_eq!(wui_meta["patched_keys"], serde_json::json!(["sidebarOpen"]));
    assert_eq!(wui_meta["used_members"], serde_json::json!(["sidebarOpen"]));
    assert_eq!(wui_meta["is_bypass_mutator"], true);
}

#[test]
fn test_gateway_vue_module_exports_block_vite_base_profile_and_nginx_nested_quantifier() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let vue_app = tmp.path().join("vue-app");
    let vite_app = tmp.path().join("vite-app");
    let svc = tmp.path().join("svc");
    let nginx_dir = tmp.path().join("nginx");

    // 1. vue.config.js with module.exports and inner pathRewrite key more specific than outer proxy key
    write_fixture(
        &vue_app,
        "vue.config.js",
        r#"module.exports = {
  devServer: {
    proxy: {
      '/dev-api': {
        target: 'http://localhost:8080',
        pathRewrite: {
          '^/dev-api/v1': '/v2',
        },
      },
    },
  },
};
"#,
    );

    // 2. vite.config.ts with block-body arrow returning object + function expression variant
    write_fixture(
        &vite_app,
        "vite.config.ts",
        r#"import { defineConfig } from 'vite';
export default defineConfig(({ mode }) => {
  if (mode === 'dev') {
    return {
      server: {
        proxy: {
          '/edge-api': {
            target: 'http://localhost:9000',
            rewrite: (path) => path.replace(/^\/edge-api/, '/gw'),
          },
        },
      },
    };
  }
  return {};
});
"#,
    );
    write_fixture(
        &vite_app,
        "vite.config.mjs",
        r#"export default defineConfig(function () {
  return {
    server: {
      proxy: {
        '/fn-api': {
          target: 'http://localhost:9001',
          rewrite: (p) => p.replace(/^\/fn-api/, '/fn-gw'),
        },
      },
    },
  };
});
"#,
    );

    // 3. Base application.yml must win over profile-specific application-dev.yml despite '-' < '.' in ASCII
    write_fixture(
        &svc,
        "src/main/resources/application-dev.yml",
        "server:\n  servlet:\n    context-path: /dev-ctx\n",
    );
    write_fixture(
        &svc,
        "src/main/resources/application.yml",
        "server:\n  servlet:\n    context-path: /base-ctx\n",
    );

    // 4. Nested location blocks AND regex {1,2} quantifier in location header
    write_fixture(
        &nginx_dir,
        "nginx.conf",
        r#"server {
  location /outer/ {
    location /outer/inner/ {
      proxy_pass http://inner_svc/v3/;
    }
    proxy_pass http://outer_svc/;
  }
  location ~ ^/api/v[0-9]{1,2}/ {
    rewrite ^/api/v1/(.*)$ /ver1/$1 break;
  }
}
"#,
    );

    let (chain, _units) = GatewayRewriteChain::discover(&[
        ("vue-app".into(), vue_app),
        ("vite-app".into(), vite_app),
        ("svc".into(), svc),
        ("nginx".into(), nginx_dir),
    ])
    .expect("discover fix round 1 cases");

    // Verify inner pathRewrite key (`^/dev-api/v1` -> `/v2`) does not clobber `/dev-api/other`
    let vue_v1 = chain.expand_fe_url_candidates("vue-app", "/dev-api/v1/orders/1");
    assert!(
        vue_v1.contains(&"/v2/orders/1".to_string()),
        "vue.config.js module.exports + inner pathRewrite failed: {vue_v1:?}"
    );
    let vue_other = chain.expand_fe_url_candidates("vue-app", "/dev-api/other/1");
    assert!(
        !vue_other.contains(&"/v2/other/1".to_string()),
        "inner pathRewrite key leaked to outer prefix /dev-api: {vue_other:?}"
    );

    // Verify block-body arrow & function expression vite configs
    let vite_arrow = chain.expand_fe_url_candidates("vite-app", "/edge-api/items/2");
    assert!(
        vite_arrow.contains(&"/gw/items/2".to_string()),
        "block-body arrow defineConfig failed: {vite_arrow:?}"
    );
    let vite_fn = chain.expand_fe_url_candidates("vite-app", "/fn-api/items/3");
    assert!(
        vite_fn.contains(&"/fn-gw/items/3".to_string()),
        "function-expression defineConfig failed: {vite_fn:?}"
    );

    // Verify base application.yml beats application-dev.yml
    assert_eq!(chain.context_path_for_repo("svc"), "/base-ctx");

    // Verify nested location blocks both emit rules
    let outer = chain.expand_fe_url_candidates("fe", "/outer/health");
    assert!(
        outer.contains(&"/health".to_string()),
        "outer nginx location failed: {outer:?}"
    );
    let inner = chain.expand_fe_url_candidates("fe", "/outer/inner/orders");
    assert!(
        inner.contains(&"/v3/orders".to_string()),
        "nested inner nginx location failed: {inner:?}"
    );

    // Verify regex {1,2} quantifier in location header does not break block parsing
    let quant = chain.expand_fe_url_candidates("fe", "/api/v1/users/9");
    assert!(
        quant.contains(&"/ver1/users/9".to_string()),
        "regex quantifier location block failed: {quant:?}"
    );
}

#[test]
fn test_gateway_nginx_regex_utf8_backtrack_literal_dot_and_class_escape() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let deploy = tmp.path().join("deploy");

    write_fixture(
        &deploy,
        "nginx.conf",
        r#"server {
  location /i18n/ {
    rewrite ^/api/([^/]{1,2})/(.*)$ /u/$2 break;
    proxy_pass http://svc;
  }
  location /bt/ {
    rewrite ^/api/v[0-9]{1,2}0/(.*)$ /bt/$1 break;
    proxy_pass http://svc;
  }
  location /dot/ {
    rewrite ^/api/v1\.0/[0-9]+/(.*)$ /dot/$1 break;
    proxy_pass http://svc;
  }
  location /cls/ {
    rewrite ^/api/d[\d]{2}/(.*)$ /cls/$1 break;
    proxy_pass http://svc;
  }
  location /prefix_u/ {
    rewrite ^/u/[^/]{1,2}/(.*)$ /pref/$1 break;
    proxy_pass http://svc;
  }
}
"#,
    );

    let (chain, _units) =
        GatewayRewriteChain::discover(&[("deploy".into(), deploy)]).expect("discover regex edges");

    // 1. Non-ASCII UTF-8 char boundary safety (must NOT panic!)
    let utf8_ok = chain.expand_fe_url_candidates("fe", "/u/中文/ping");
    assert!(
        utf8_ok.contains(&"/pref/ping".to_string()),
        "UTF-8 2-char class match failed: {utf8_ok:?}"
    );
    let utf8_long = chain.expand_fe_url_candidates("fe", "/u/中文字/ping");
    assert!(
        !utf8_long.contains(&"/pref/ping".to_string()),
        "UTF-8 3-char path must not match {{1,2}}: {utf8_long:?}"
    );

    // 2. Bounded backtracking: `/api/v[0-9]{1,2}0/` must match `/api/v10/ping`
    let bt = chain.expand_fe_url_candidates("fe", "/api/v10/ping");
    assert!(
        bt.contains(&"/bt/ping".to_string()),
        "backtracking quantifier failed on /api/v10/ping: {bt:?}"
    );

    // 3. Literal `\.`: must accept `/api/v1.0/123/ok` and reject `/api/v1X0/123/ok`
    let dot_ok = chain.expand_fe_url_candidates("fe", "/api/v1.0/123/ok");
    assert!(
        dot_ok.contains(&"/dot/ok".to_string()),
        "literal escaped dot failed: {dot_ok:?}"
    );
    let dot_bad = chain.expand_fe_url_candidates("fe", "/api/v1X0/123/ok");
    assert!(
        !dot_bad.contains(&"/dot/ok".to_string()),
        "escaped dot must NOT act as wildcard on /api/v1X0/123/ok: {dot_bad:?}"
    );

    // 4. Escaped `[\d]` inside character class
    let cls_ok = chain.expand_fe_url_candidates("fe", "/api/d42/item");
    assert!(
        cls_ok.contains(&"/cls/item".to_string()),
        "escaped [\\d] class failed: {cls_ok:?}"
    );
    let cls_bad = chain.expand_fe_url_candidates("fe", "/api/dab/item");
    assert!(
        !cls_bad.contains(&"/cls/item".to_string()),
        "[\\d] must not match letters: {cls_bad:?}"
    );
}
