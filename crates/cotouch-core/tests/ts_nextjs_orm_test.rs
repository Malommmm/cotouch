use std::fs;
use std::path::Path;
use std::process::Command;

use cotouch_core::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole};
use cotouch_core::{index_workspace, run_check, CheckOptions, Store};
use serde_json::Value;

fn write_file(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dir");
    }
    fs::write(full, content).expect("write file");
}

fn git(repo: &Path, args: &[&str]) {
    let status = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .status()
        .expect("run git");
    assert!(status.success(), "git {args:?} failed");
}

fn init_git_repo(repo: &Path) {
    git(repo, &["init", "-q"]);
    git(repo, &["config", "user.email", "test@example.com"]);
    git(repo, &["config", "user.name", "Test"]);
    git(repo, &["add", "-A"]);
    git(repo, &["commit", "-qm", "baseline"]);
}

fn node_exists(store: &Store, node_id: &str, kind: NodeKind) -> bool {
    store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = ?1 AND kind = ?2 AND file != ''",
            rusqlite::params![node_id, kind],
            |r| r.get::<_, i64>(0),
        )
        .expect("query node")
        > 0
}

fn node_meta(store: &Store, node_id: &str) -> Value {
    let raw: String = store
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = ?1",
            rusqlite::params![node_id],
            |r| r.get(0),
        )
        .unwrap_or_else(|e| panic!("missing node {node_id}: {e}"));
    serde_json::from_str(&raw).expect("valid meta json")
}

fn has_edge(store: &Store, dst_id: &str, rel: EdgeRelation, src_file: &str) -> bool {
    store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges e JOIN nodes n ON n.node_id = e.src_id
             WHERE e.dst_id = ?1 AND e.relation = ?2 AND n.file = ?3",
            rusqlite::params![dst_id, rel, src_file],
            |r| r.get::<_, i64>(0),
        )
        .expect("query edge")
        > 0
}

#[test]
fn test_nextjs_route_groups_server_actions_prisma_drizzle_zod_and_tanstack_query() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-shop","dependencies":{"next":"15.0.0","react":"19.0.0","@tanstack/react-query":"5.0.0","zod":"3.23.0","drizzle-orm":"0.36.0"}}"#,
    );
    write_file(
        repo,
        "app/(shop)/api/orders/[id]/route.ts",
        r#"export async function POST(req: Request) {
  return new Response(JSON.stringify({ ok: true }));
}
"#,
    );
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';

export async function submitOrder(orderId: string) {
  return { ok: true, orderId };
}
"#,
    );
    write_file(
        repo,
        "app/OrderForm.tsx",
        r#"'use client';
import { submitOrder } from './actions/order';

export function OrderForm() {
  async function handleSubmit() {
    await fetch('/api/orders/42', { method: 'POST' });
    await submitOrder('42');
  }
  return <form onSubmit={handleSubmit}><button type="submit">Pay</button></form>;
}
"#,
    );
    write_file(
        repo,
        "prisma/schema.prisma",
        r#"model TradeOrder {
  id          BigInt @id
  amountCents Int    @map("amount_cents")

  @@map("trade_order")
}
"#,
    );
    write_file(
        repo,
        "db/schema.ts",
        r#"import { pgTable, serial, integer } from 'drizzle-orm/pg-core';
import { z } from 'zod';

export const invoices = pgTable('invoices', {
  id: serial('id').primaryKey(),
  total: integer('total').notNull(),
});

export const InvoiceSchema = z.object({
  id: z.number(),
  total: z.number(),
});
"#,
    );
    write_file(
        repo,
        "hooks/useOrders.ts",
        r#"import { useQuery } from '@tanstack/react-query';

export function useOrders(id: string) {
  return useQuery({
    queryKey: ['orders', id],
    queryFn: () => fetch(`/api/orders/${id}`).then((r) => r.json()),
  });
}
"#,
    );
    write_file(
        repo,
        "hooks/useCancelOrder.ts",
        r#"import { useMutation, useQueryClient } from '@tanstack/react-query';

export function useCancelOrder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => fetch(`/api/orders/${id}`, { method: 'POST' }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['orders'] });
    },
  });
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("baseline index");

    // 1. Next.js route group & dynamic [id] segment normalized to api:POST:/api/orders/{}.
    assert!(
        node_exists(&store, "api:POST:/api/orders/{}", NodeKind::Endpoint),
        "expected api:POST:/api/orders/{{}} endpoint node"
    );
    let all_chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("baseline check --all");
    assert!(
        !all_chk
            .findings
            .iter()
            .any(|f| { f.code == "FE_ORPHAN_API" && f.target_file == "app/OrderForm.tsx" }),
        "fetch('/api/orders/42', POST) must match app/(shop)/api/orders/[id]/route.ts, got {:?}",
        all_chk.findings
    );

    // 2. Drizzle table & Zod DTO schema.
    assert!(
        node_exists(&store, "table:invoices", NodeKind::Table),
        "expected table:invoices from Drizzle pgTable"
    );
    let inv_meta = node_meta(&store, "table:invoices");
    assert_eq!(inv_meta["columns"], serde_json::json!(["id", "total"]));
    assert!(
        node_exists(&store, "type:fe:InvoiceSchema", NodeKind::TypeContract),
        "expected type:fe:InvoiceSchema from Zod z.object"
    );
    let zod_meta = node_meta(&store, "type:fe:InvoiceSchema");
    assert_eq!(zod_meta["fields"], serde_json::json!(["id", "total"]));

    // 3. Prisma model node metadata.
    assert!(
        node_exists(&store, "type:TradeOrder", NodeKind::TypeContract),
        "expected type:TradeOrder entity from schema.prisma"
    );
    let role: NodeRole = store
        .conn()
        .query_row(
            "SELECT role FROM nodes WHERE node_id = 'type:TradeOrder'",
            [],
            |r| r.get(0),
        )
        .expect("query role");
    assert_eq!(role, NodeRole::Entity);
    let p_meta = node_meta(&store, "type:TradeOrder");
    assert_eq!(
        p_meta["db_columns"],
        serde_json::json!(["id", "amount_cents"])
    );

    // 4. TanStack Query cache channel edges.
    assert!(
        has_edge(
            &store,
            "cache:orders",
            EdgeRelation::ReadsCache,
            "hooks/useOrders.ts"
        ),
        "useQuery should emit ReadsCache -> cache:orders"
    );
    assert!(
        has_edge(
            &store,
            "cache:orders",
            EdgeRelation::EvictsCache,
            "hooks/useCancelOrder.ts"
        ),
        "invalidateQueries should emit EvictsCache -> cache:orders"
    );

    // 5. Mutate: rename server action, add SQL migration column, edit cache writer body.
    write_file(
        repo,
        "app/actions/order.ts",
        r#"'use server';

export async function submitOrderV2(orderId: string) {
  return { ok: true, orderId };
}
"#,
    );
    write_file(
        repo,
        "db/migration/V2__add_risk_flag.sql",
        "ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16);\n",
    );
    write_file(
        repo,
        "hooks/useCancelOrder.ts",
        r#"import { useMutation, useQueryClient } from '@tanstack/react-query';

export function useCancelOrder() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      fetch(`/api/orders/${id}`, { method: 'POST', body: JSON.stringify({ cancel: true }) }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['orders'] });
    },
  });
}
"#,
    );

    let store2 = index_workspace(repo, &[]).expect("mutated index");
    let chk = run_check(repo, &store2, &CheckOptions::default()).expect("mutated check");

    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "SERVER_ACTION_BROKEN"
                && f.target_file == "app/OrderForm.tsx"
        }),
        "expected HIGH SERVER_ACTION_BROKEN on app/OrderForm.tsx, got {:?}",
        chk.findings
    );
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "DDL_COLUMN_UNSYNCED"
                && f.target_file == "prisma/schema.prisma"
        }),
        "expected HIGH DDL_COLUMN_UNSYNCED on prisma/schema.prisma, got {:?}",
        chk.findings
    );
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "CACHE_CHANNEL_UNTOUCHED"
                && f.target_file == "hooks/useOrders.ts"
        }),
        "expected MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useOrders.ts, got {:?}",
        chk.findings
    );
}

#[test]
fn test_nextjs_src_app_catch_all_inline_use_server_and_helpers() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-edge","dependencies":{"next":"15.0.0","react":"19.0.0"}}"#,
    );
    write_file(
        repo,
        "src/app/(marketing)/api/files/[...slug]/route.ts",
        r#"export const GET = async () => new Response('ok');
async function handleDelete() { return new Response('deleted'); }
export { handleDelete as DELETE };
"#,
    );
    write_file(
        repo,
        "app/api/docs/[[...slug]]/route.ts",
        "export async function PATCH() { return new Response('patched'); }\n",
    );
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderId(id: string) {
  return `ORD-${id}`;
}

export async function approveOrder(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrder, formatOrderId, type OrderInput } from './actions/mixed';

export function AdminPanel({ input }: { input: OrderInput }) {
  const label = formatOrderId(input.id);
  async function go() {
    await fetch('/api/files/2026/report.pdf', { method: 'GET' });
    await fetch('/api/files/2026/report.pdf', { method: 'DELETE' });
    await fetch('/api/docs', { method: 'PATCH' });
    await fetch('/api/docs/getting-started/intro', { method: 'PATCH' });
    await approveOrder(label);
  }
  return <button onClick={go}>{label}</button>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    assert!(node_exists(
        &store,
        "api:GET:/api/files/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:DELETE:/api/files/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "api:PATCH:/api/docs/{}",
        NodeKind::Endpoint
    ));
    assert!(node_exists(
        &store,
        "server_action:src/app/actions/mixed.ts:approveOrder",
        NodeKind::ServerAction
    ));
    assert!(
        !node_exists(
            &store,
            "server_action:src/app/actions/mixed.ts:formatOrderId",
            NodeKind::ServerAction
        ),
        "non-action exported helper must NOT emit ServerAction node"
    );

    let baseline_chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check all");
    assert!(
        !baseline_chk
            .findings
            .iter()
            .any(|f| f.code == "FE_ORPHAN_API"),
        "catch-all and optional catch-all routes should match: {:?}",
        baseline_chk.findings
    );
    assert!(
        !baseline_chk
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "no broken server action expected on clean baseline: {:?}",
        baseline_chk.findings
    );

    // Renaming non-action helper only must NOT trigger SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderLabel(id: string) {
  return `ORD-${id}`;
}

export async function approveOrder(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    let st_helper = index_workspace(repo, &[]).expect("reindex helper rename");
    let chk_helper = run_check(repo, &st_helper, &CheckOptions::default()).expect("check helper");
    assert!(
        !chk_helper
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "renaming non-action helper must NOT trigger SERVER_ACTION_BROKEN: {:?}",
        chk_helper.findings
    );

    // Renaming inline 'use server' action MUST trigger HIGH SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/actions/mixed.ts",
        r#"export type OrderInput = { id: string };

export function formatOrderId(id: string) {
  return `ORD-${id}`;
}

export async function approveOrderV2(id: string) {
  'use server';
  return { approved: true, id };
}
"#,
    );
    let st_act = index_workspace(repo, &[]).expect("reindex action rename");
    let chk_act = run_check(repo, &st_act, &CheckOptions::default()).expect("check action");
    assert!(
        chk_act
            .findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "expected HIGH SERVER_ACTION_BROKEN for renamed inline 'use server' action: {:?}",
        chk_act.findings
    );

    // Updating client component clears SERVER_ACTION_BROKEN.
    write_file(
        repo,
        "src/app/AdminPanel.tsx",
        r#"'use client';
import { approveOrderV2, formatOrderId, type OrderInput } from './actions/mixed';

export function AdminPanel({ input }: { input: OrderInput }) {
  return <button onClick={() => approveOrderV2(formatOrderId(input.id))}>OK</button>;
}
"#,
    );
    let st_fixed = index_workspace(repo, &[]).expect("reindex fixed");
    let chk_fixed = run_check(repo, &st_fixed, &CheckOptions::default()).expect("check fixed");
    assert!(
        !chk_fixed
            .findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "expected SERVER_ACTION_BROKEN cleared after updating client: {:?}",
        chk_fixed.findings
    );
}

#[test]
fn test_nextjs_barrel_reexport_and_type_import_no_false_positive() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "package.json",
        r#"{"name":"next-barrel","dependencies":{"next":"15.0.0","react":"19.0.0"}}"#,
    );
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInput { id: string; }
export async function payOrder(input: PayInput) { return { ok: true, id: input.id }; }
"#,
    );
    write_file(repo, "app/actions/index.ts", "export * from './pay';\n");
    write_file(
        repo,
        "app/PayButton.tsx",
        r#"'use client';
import { payOrder, PayInput } from './actions';

export function PayButton({ data }: { data: PayInput }) {
  return <form action={payOrder.bind(null, data)}><button>Pay</button></form>;
}
"#,
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        !chk.findings
            .iter()
            .any(|f| f.code == "SERVER_ACTION_BROKEN"),
        "barrel re-export & value-syntax interface import must not false-flag: {:?}",
        chk.findings
    );
    assert!(
        has_edge(
            &store,
            "server_action:app/actions/pay.ts:payOrder",
            EdgeRelation::CallsServerAction,
            "app/PayButton.tsx"
        ),
        "expected CallsServerAction through barrel re-export"
    );

    // Cold broken reference to a renamed action inside a file-level 'use server' module.
    write_file(
        repo,
        "app/actions/pay.ts",
        r#"'use server';
export interface PayInput { id: string; }
export async function payOrderV2(input: PayInput) { return { ok: true, id: input.id }; }
"#,
    );
    let st2 = index_workspace(repo, &[]).expect("reindex");
    let chk2 = run_check(repo, &st2, &CheckOptions::default()).expect("check2");
    assert!(
        chk2.findings
            .iter()
            .any(|f| { f.severity == ChecklistSeverity::High && f.code == "SERVER_ACTION_BROKEN" }),
        "expected HIGH SERVER_ACTION_BROKEN through barrel re-export: {:?}",
        chk2.findings
    );
}

#[test]
fn test_swr_cache_channels_prisma_relations_and_drizzle_sql_precedence() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "prisma/schema.prisma",
        r#"model User {
  id BigInt @id
  orders TradeOrder[]
}

model TradeOrder {
  id          BigInt @id
  amountCents Int    @map("amount_cents")
  buyer       User   @relation(fields: [buyerId], references: [id])
  buyerId     BigInt @map("buyer_id")

  @@map("trade_order")
}
"#,
    );
    write_file(
        repo,
        "db/migration/V1__invoices.sql",
        "CREATE TABLE invoices (id INT PRIMARY KEY, total INT NOT NULL, tax INT);\n",
    );
    write_file(
        repo,
        "db/drizzle.ts",
        r#"import { mysqlTable, sqliteTable, int, text } from 'drizzle-orm/mysql-core';
import { z } from 'zod';

export const invoices = mysqlTable('invoices', (t) => ({
  id: t.int('id').primaryKey(),
  total: t.int('total').notNull(),
}));

export const sessions = sqliteTable('sessions', {
  sid: text('sid').primaryKey(),
  userId: int('user_id').notNull(),
});

export const BaseItem = z.object({ id: z.string(), secret: z.string() });
export const PublicItem = BaseItem.omit({ secret: true }).extend({ title: z.string() });
"#,
    );
    write_file(
        repo,
        "hooks/useProfile.ts",
        r#"import useSWR from 'swr';

export function useProfile() {
  return useSWR('/api/profile', (url: string) => fetch(url).then((r) => r.json()));
}
"#,
    );
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    write_file(
        repo,
        "hooks/useUnrelated.ts",
        "export function helper(a: number) { return a * 2; }\n",
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");

    // Prisma relation fields excluded from db_columns.
    let p_meta = node_meta(&store, "type:TradeOrder");
    assert_eq!(
        p_meta["db_columns"],
        serde_json::json!(["id", "amount_cents", "buyer_id"])
    );

    // SQL DDL Exact table wins over Drizzle Inferred table.
    let inv_meta = node_meta(&store, "table:invoices");
    assert_eq!(
        inv_meta["columns"],
        serde_json::json!(["id", "tax", "total"]),
        "SQL DDL must remain authoritative over Drizzle table:invoices"
    );
    assert!(node_exists(&store, "table:sessions", NodeKind::Table));
    let ses_meta = node_meta(&store, "table:sessions");
    assert_eq!(ses_meta["columns"], serde_json::json!(["sid", "user_id"]));
    let pub_meta = node_meta(&store, "type:fe:PublicItem");
    assert_eq!(pub_meta["fields"], serde_json::json!(["id", "title"]));

    // SWR reads/evicts link via cache:/api/profile; TanStack mutation.mutate() does NOT emit cache edge.
    assert!(has_edge(
        &store,
        "cache:/api/profile",
        EdgeRelation::ReadsCache,
        "hooks/useProfile.ts"
    ));
    assert!(has_edge(
        &store,
        "cache:/api/profile",
        EdgeRelation::EvictsCache,
        "hooks/useUpdateProfile.ts"
    ));
    let bogus_cache: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges WHERE relation IN ('READS_CACHE', 'EVICTS_CACHE') AND dst_id != 'cache:/api/profile'",
            [],
            |r| r.get(0),
        )
        .expect("query bogus cache edges");
    assert_eq!(
        bogus_cache, 0,
        "mutation.mutate() must not emit cache edges"
    );

    // Editing comment only in writer file must stay silent.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  // benign comment edit
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_comment = index_workspace(repo, &[]).expect("reindex comment");
    let chk_comment =
        run_check(repo, &st_comment, &CheckOptions::default()).expect("check comment");
    assert!(
        !chk_comment
            .findings
            .iter()
            .any(|f| f.code == "CACHE_CHANNEL_UNTOUCHED"),
        "comment-only edit must not fire CACHE_CHANNEL_UNTOUCHED: {:?}",
        chk_comment.findings
    );

    // Editing unrelatedHelper() in the writer file must NOT fire CACHE_CHANNEL_UNTOUCHED.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 2;
  }
  async function save(name: string) {
    mutation.mutate(name);
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_unrel = index_workspace(repo, &[]).expect("reindex unrelated");
    let chk_unrel = run_check(repo, &st_unrel, &CheckOptions::default()).expect("check unrelated");
    assert!(
        !chk_unrel
            .findings
            .iter()
            .any(|f| f.code == "CACHE_CHANNEL_UNTOUCHED"),
        "editing unrelatedHelper must not fire CACHE_CHANNEL_UNTOUCHED: {:?}",
        chk_unrel.findings
    );

    // Editing body of save() emits MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useProfile.ts.
    write_file(
        repo,
        "hooks/useUpdateProfile.ts",
        r#"import { mutate } from 'swr';
import { useMutation } from '@tanstack/react-query';

export function useUpdateProfile() {
  const mutation = useMutation({ mutationFn: (x: string) => Promise.resolve(x) });
  function unrelatedHelper(x: number) {
    return x + 1;
  }
  async function save(name: string) {
    mutation.mutate(name.trim());
    await mutate('/api/profile');
  }
  return { save, unrelatedHelper };
}
"#,
    );
    let st_body = index_workspace(repo, &[]).expect("reindex body");
    let chk_body = run_check(repo, &st_body, &CheckOptions::default()).expect("check body");
    assert!(
        chk_body.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "CACHE_CHANNEL_UNTOUCHED"
                && f.target_file == "hooks/useProfile.ts"
        }),
        "expected MEDIUM CACHE_CHANNEL_UNTOUCHED on hooks/useProfile.ts: {:?}",
        chk_body.findings
    );

    // Editing Drizzle file must NOT overwrite SQL DDL's table:invoices.
    write_file(
        repo,
        "db/drizzle.ts",
        r#"import { mysqlTable, sqliteTable, int, text } from 'drizzle-orm/mysql-core';
import { z } from 'zod';

export const invoices = mysqlTable('invoices', (t) => ({
  id: t.int('id').primaryKey(),
  total: t.int('total').notNull(),
  note: t.text('note'),
}));

export const sessions = sqliteTable('sessions', {
  sid: text('sid').primaryKey(),
  userId: int('user_id').notNull(),
});

export const BaseItem = z.object({ id: z.string(), secret: z.string() });
export const PublicItem = BaseItem.omit({ secret: true }).extend({ title: z.string() });
"#,
    );
    let st_drz = index_workspace(repo, &[]).expect("reindex drizzle");
    let inv_after = node_meta(&st_drz, "table:invoices");
    assert_eq!(
        inv_after["columns"],
        serde_json::json!(["id", "tax", "total"]),
        "editing Drizzle must not overwrite SQL DDL Exact table:invoices"
    );
}
